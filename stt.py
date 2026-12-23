"""STT：双引擎——SenseVoice（默认，sherpa-onnx）/ faster-whisper（兜底）。

由 config.stt.engine 切换：
- sensevoice：SenseVoice-small（sherpa-onnx int8 ONNX，纯 CPU，中文准确率高、带 ITN），
  模型放 E:\\model\\sense-voice-zh-en-ja-ko-yue（纯 ASCII 路径），实测识别约 0.2~0.3s。
- faster-whisper：small CPU int8，约 2.6s/句，仅在 sensevoice 异常时自动回退。

pipeline.serve() 会在后台预热当前引擎，用户首句不会被卡。
"""
import os
import threading

# 必须在 import faster_whisper（其内部会 import huggingface_hub）之前设置才生效
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import config as C  # noqa: E402

_HERE = os.path.dirname(os.path.abspath(__file__))

# ── faster-whisper 引擎 ──
_model = None
_load_lock = threading.Lock()

# ── SenseVoice 引擎 ──
_sense_model = None
_sense_lock = threading.Lock()


def _resolve_model_path(path: str) -> str:
    """相对路径按项目根目录解析（存在即用），否则视为 HF 仓库名原样返回。"""
    if not path or os.path.isabs(path):
        return path
    local = os.path.join(_HERE, path)
    return local if os.path.exists(local) else path


def load(model_path: str = None, device: str = None, compute_type: str = None):
    """按 config.stt 加载 faster-whisper 模型（参数可显式覆盖）；失败回退 CPU int8。"""
    global _model
    if _model is not None:
        return _model
    with _load_lock:
        if _model is not None:
            return _model
        cfg = C.CONFIG.get("stt", {})
        model_path = _resolve_model_path(
            model_path or cfg.get("model", "Systran/faster-whisper-base")
        )
        device = device or cfg.get("device", "cpu")
        compute_type = compute_type or cfg.get("compute_type", "int8")
        try:
            from faster_whisper import WhisperModel
            _model = WhisperModel(
                model_path, device=device, compute_type=compute_type,
                cpu_threads=cfg.get("cpu_threads", 0) or 0,
                local_files_only=True)
        except Exception as e:
            # 常见于 CUDA/cuDNN DLL 缺失，回退 CPU 保证可用
            print(f"[STT] {device}/{compute_type} load failed: {e}")
            from faster_whisper import WhisperModel
            _model = WhisperModel(model_path, device="cpu", compute_type="int8",
                                  local_files_only=True)
        return _model


def _sense():
    """懒加载 SenseVoice-small（sherpa-onnx int8 ONNX，CPU 单例）。"""
    global _sense_model
    if _sense_model is not None:
        return _sense_model
    with _sense_lock:
        if _sense_model is not None:
            return _sense_model
        cfg = C.CONFIG.get("stt", {})
        model_dir = cfg.get("sensevoice_dir", r"E:\model\sense-voice-zh-en-ja-ko-yue")
        model = cfg.get("sensevoice_model") or os.path.join(model_dir, "model.int8.onnx")
        tokens = cfg.get("sensevoice_tokens") or os.path.join(model_dir, "tokens.txt")
        for p in (model, tokens):
            if not os.path.exists(p):
                raise FileNotFoundError(p)
        import sherpa_onnx
        _sense_model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=model,
            tokens=tokens,
            num_threads=int(cfg.get("sensevoice_threads", 4)),
            language=cfg.get("sensevoice_language", "zh"),
            use_itn=bool(cfg.get("sensevoice_itn", True)),
            provider="cpu",
        )
        return _sense_model


def transcribe_sensevoice(wav_path: str) -> str:
    """SenseVoice 转写（16k 单声道 wav，pipeline 已做 VAD 裁剪）。"""
    import soundfile as sf

    rec = _sense()
    data, sr = sf.read(wav_path, dtype="float32")
    if data.ndim > 1:
        data = data[:, 0]
    if sr != 16000:
        raise ValueError(f"SenseVoice 需要 16k 音频，实际 {sr}Hz")
    stream = rec.create_stream()
    stream.accept_waveform(16000, data)
    rec.decode_stream(stream)
    return stream.result.text.strip()


def preload():
    """预热当前引擎模型（服务启动时后台调用，避免用户首句卡顿）。"""
    try:
        engine = C.CONFIG.get("stt", {}).get("engine", "sensevoice")
        if engine == "sensevoice":
            _sense()
            print("[STT] SenseVoice 引擎就绪", flush=True)
        else:
            load()
    except Exception as e:
        print(f"[STT] 预热失败（不影响运行，首次调用会重试）: {e}", flush=True)


def transcribe(wav_path: str, language: str = "zh") -> str:
    """按 config.stt.engine 路由到对应引擎；sensevoice 失败自动回退 faster-whisper。"""
    cfg = C.CONFIG.get("stt", {})
    if cfg.get("engine", "sensevoice") == "sensevoice":
        try:
            return transcribe_sensevoice(wav_path)
        except Exception as e:
            print(f"[STT] sensevoice 后端失败，回退 faster-whisper: "
                  f"{type(e).__name__}: {e}", flush=True)

    model = load()
    segments, _info = model.transcribe(
        wav_path,
        language=language,
        beam_size=cfg.get("beam_size", 1),
        best_of=cfg.get("best_of", 1),
        # 关键：faster-whisper 默认 condition_on_previous_text=True，
        # 会把上一轮的文本当上下文。连续对话里一旦某轮识别错（如背景噪音
        # 被识别成"字幕by索兰娅"），错误会累积放大、越识别越离谱。
        condition_on_previous_text=False,
        # 音频在 pipeline 里已经过 VAD 裁剪，这里不再重复跑一遍 Silero VAD
        vad_filter=cfg.get("vad_filter", False),
        without_timestamps=True,
        initial_prompt=cfg.get("initial_prompt", "以下是普通话的日常对话。"),
        temperature=cfg.get("temperature", 0),
        no_speech_threshold=cfg.get("no_speech_threshold", 0.6),
    )
    return "".join(s.text for s in segments).strip()
