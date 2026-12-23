# -*- coding: utf-8 -*-
"""本地 TTS：Kokoro-82M 多语言模型（sherpa-onnx 推理），固定使用中文音色
zf_xiaoxiao（sid=47，与 AI女友.wav 同一晓晓音色系，温柔预设沿用 rate -6% -> speed 0.94）。

语音链路只使用这一个音色，不再混用 Piper / edge-tts / 其它说话人；纯本机 CPU 推理，无需联网。
"""
import io
import os
import threading
import time

import numpy as np

# 注意：sherpa-onnx 在 Windows 下要求 espeak-ng-data 所在路径为纯 ASCII，
# 放在含中文的「模型」目录会导致 espeak 回退到 /usr/share 报错，故模型放 E:\model。
MODEL_DIR = r"E:\model\kokoro-multi-lang-v1_0"
MODEL_PATH = os.path.join(MODEL_DIR, "model.onnx")
VOICES_PATH = os.path.join(MODEL_DIR, "voices.bin")
TOKENS_PATH = os.path.join(MODEL_DIR, "tokens.txt")
DATA_DIR = os.path.join(MODEL_DIR, "espeak-ng-data")
LEXICON = ",".join([
    os.path.join(MODEL_DIR, "lexicon-us-en.txt"),
    os.path.join(MODEL_DIR, "lexicon-zh.txt"),
])
SID_XIAOXIAO = 47  # v1_0 说话人表：47 -> zf_xiaoxiao

_TTS = None
_LOCK = threading.Lock()
_GEN_LOCK = threading.Lock()


def _rate_to_speed(rate: str) -> float:
    try:
        pct = float(str(rate).strip().rstrip("%"))
        return max(0.5, min(2.0, 1.0 + pct / 100.0))
    except (TypeError, ValueError):
        return 1.0


def get_engine():
    global _TTS
    if _TTS is not None:
        return _TTS
    with _LOCK:
        if _TTS is not None:
            return _TTS
        import sherpa_onnx
        for p in (MODEL_PATH, VOICES_PATH, TOKENS_PATH):
            if not os.path.exists(p):
                raise FileNotFoundError(p)
        cfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=MODEL_PATH,
                    voices=VOICES_PATH,
                    tokens=TOKENS_PATH,
                    data_dir=DATA_DIR,
                    lexicon=LEXICON,
                ),
                num_threads=4,
                provider="cpu",
            ),
            max_num_sentences=1,
        )
        if hasattr(cfg, "validate") and not cfg.validate():
            raise ValueError("invalid kokoro tts config")
        _TTS = sherpa_onnx.OfflineTts(cfg)
        _TTS.generate("你好。", sid=SID_XIAOXIAO, speed=1.0)
        return _TTS


def preload() -> bool:
    try:
        t0 = time.perf_counter()
        get_engine()
        print(f"[tts-kokoro] 晓晓音色引擎就绪（加载 {time.perf_counter()-t0:.1f}s）",
              flush=True)
        return True
    except Exception as e:
        print(f"[tts-kokoro] 预热失败: {type(e).__name__}: {e}", flush=True)
        return False


def synth_mp3(text: str, rate: str = "+0%", save_path: str = None,
              collect: list = None) -> bytes:
    """合成 mp3（固定 sid=47 / zf_xiaoxiao）；collect 非空时收集每段 (wav, sr) 供整轮存档。"""
    import lameenc
    import soundfile as sf

    tts = get_engine()
    clean = "".join(text.split())
    if not clean:
        return b""
    with _GEN_LOCK:
        audio = tts.generate(clean, sid=SID_XIAOXIAO, speed=_rate_to_speed(rate))
    wav = np.array(audio.samples, dtype=np.float32)
    sr = audio.sample_rate

    if collect is not None:
        collect.append((wav, sr))
    if save_path:
        try:
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            sf.write(save_path, wav, sr)
        except Exception:
            pass

    pcm = (np.clip(wav, -1, 1) * 32767).astype(np.int16).tobytes()
    enc = lameenc.Encoder()
    enc.set_bit_rate(96)
    enc.set_in_sample_rate(sr)
    enc.set_channels(1)
    enc.set_quality(2)
    buf = io.BytesIO()
    buf.write(enc.encode(pcm))
    buf.write(enc.flush())
    return buf.getvalue()


def save_wav(save_path: str, parts: list) -> None:
    """把一轮回复收集到的多段 wav 合并写入存档（失败静默，不影响对话）。"""
    if not save_path or not parts:
        return
    try:
        import soundfile as sf

        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        wav = np.concatenate([w for w, _ in parts])
        sf.write(save_path, wav, parts[0][1])
    except Exception:
        pass
