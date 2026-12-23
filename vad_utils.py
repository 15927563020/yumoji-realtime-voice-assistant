"""VAD：silero-vad v5 ONNX 模型直接跑 onnxruntime，裁剪静音返回拼接语音段。

2026-09-26 迁移：torch + silero-vad pip 包 -> onnxruntime（requirements 已有，
零新增依赖）。不走 sherpa_onnx.VoiceActivityDetector——实测 1.13.7 的封装
输出退化解（段起止错乱、samples 为空），且其 silero 封装只认 v4 模型 I/O。

实现 = silero v5 OnnxWrapper（512 窗 + 64 上下文 + [2,1,128] 状态）逐窗推理，
段切分逻辑复刻 silero get_speech_timestamps（迟滞阈值 + min_speech/min_silence/
speech_pad），与 torch 版行为一致（test_vad_migration.py 对照验证）。
差异点：纯静音/纯噪音 fail-closed 判空（torch 版原样返回整段，新版判空，
调用方可跳过 STT）。
"""
import os
import threading

import numpy as np
import onnxruntime as ort
import soundfile as sf

_HERE = os.path.dirname(os.path.abspath(__file__))
ONNX_PATH = os.path.join(_HERE, "models", "vad", "silero_vad_v5.onnx")

SR = 16000
WINDOW = 512    # silero v5 @16k 推理窗
CONTEXT = 64    # 帧间上下文样本数（v5 OnnxWrapper 规范）

_session = None
_load_lock = threading.Lock()


def _get_session() -> ort.InferenceSession:
    """ONNX session 懒加载单例（run() 线程安全，无需串行化）。"""
    global _session
    if _session is None:
        with _load_lock:
            if _session is None:
                _session = ort.InferenceSession(
                    ONNX_PATH, providers=["CPUExecutionProvider"])
    return _session


def _speech_probs(data: np.ndarray) -> np.ndarray:
    """逐窗（512 样本）跑 silero v5，返回每窗语音概率。尾部不足一窗忽略。"""
    sess = _get_session()
    state = np.zeros((2, 1, 128), dtype=np.float32)
    context = np.zeros((1, CONTEXT), dtype=np.float32)
    probs = []
    for i in range(0, len(data) - WINDOW + 1, WINDOW):
        x = np.concatenate([context, data[i:i + WINDOW][None]], axis=1)
        p, state = sess.run(
            None,
            {"input": x, "state": state, "sr": np.array([SR], dtype=np.int64)},
        )
        context = x[:, -CONTEXT:]
        probs.append(float(p[0, 0]))
    return np.asarray(probs, dtype=np.float32)


def _speech_timestamps(probs: np.ndarray, n_samples: int, cfg: dict):
    """复刻 silero get_speech_timestamps：迟滞阈值切分语音段。

    返回 [(start, end)] 样本下标。speech_pad 30ms 与 pip 版默认一致。
    """
    thresh = float(cfg.get("thresh", 0.6))
    neg_thresh = thresh - 0.15          # 迟滞下沿，防止概率抖动来回切
    min_speech = int(float(cfg.get("min_speech_ms", 512)) / 1000.0 * SR)
    min_silence = int(float(cfg.get("min_silence_ms", 128)) / 1000.0 * SR)
    pad = int(0.030 * SR)

    speech = False
    start = 0
    temp_end = 0
    ts = []
    for i, p in enumerate(probs):
        w_start = i * WINDOW
        w_end = min(w_start + WINDOW, n_samples)
        if p >= thresh and temp_end:      # 静音未达判定长度又回到语音
            temp_end = 0
        if p >= thresh and not speech:
            speech = True
            start = w_start
            continue
        if p < neg_thresh and speech:
            if not temp_end:
                temp_end = w_end
            elif w_end - temp_end >= min_silence:
                # 静音足够长：结一段（不足 min_speech 的丢弃）
                if temp_end - start >= min_speech:
                    ts.append((max(0, start - pad), min(n_samples, temp_end + pad)))
                speech = False
                temp_end = 0
    if speech and n_samples - start >= min_speech:
        ts.append((max(0, start - pad), n_samples))
    return ts


def trim(wav_path: str, vad_cfg: dict):
    """读取 wav，返回裁剪静音后的 float32 numpy 数组（16kHz 单声道）。

    与 torch 版差异：未检出任何语音时返回空数组（fail-closed 判空），
    调用方应跳过 STT；torch 版此时原样返回整段音频。
    """
    data, sr = sf.read(wav_path, dtype="float32")
    if data.ndim > 1:
        data = data[:, 0]
    if sr != SR or len(data) == 0:
        # pipeline 上游固定 16k 写 wav，这里兜底：采样率不符时不裁剪
        return data
    probs = _speech_probs(data)
    if not len(probs):
        return np.zeros(0, dtype=np.float32)
    ts = _speech_timestamps(probs, len(data), vad_cfg)
    if not ts:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate([data[s:e] for s, e in ts])
