# -*- coding: utf-8 -*-
"""VAD 迁移对照测试：torch-silero 基线 vs sherpa-onnx ONNX 版。

同一组测试音频分别跑 vad_utils.trim，输出各段时长/总时长，供人工对比。
用例：
  A. 真人语音拼接（AI女友.wav 取 2 段，中间/首尾留静音）→ 应保留语音、裁掉静音
  B. 纯静音 3s        → 新版应判空（fail-closed）
  C. 低幅白噪 3s      → 应回落为无语音（判空或保留由基线口径决定）
"""
import os
import sys
import time

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import vad_utils  # noqa: E402

VAD_CFG = {"thresh": 0.6, "min_speech_ms": 512, "min_silence_ms": 128}
SR = 16000


def load_speech_16k(path, start_s, dur_s):
    """读原始素材，线性插值重采样到 16k 单声道（仅测试用）。"""
    data, sr = sf.read(path, dtype="float32")
    if data.ndim > 1:
        data = data[:, 0]
    n_out = int(len(data) * SR / sr)
    idx = np.linspace(0, len(data) - 1, n_out)
    data = np.interp(idx, np.arange(len(data)), data).astype(np.float32)
    s0 = int(start_s * SR)
    return data[s0 : s0 + int(dur_s * SR)]


def build_case(parts, name):
    """parts: [(label, array_or_None(silence_seconds))] -> wav"""
    chunks = []
    for label, v in parts:
        if v is None:
            chunks.append(np.zeros(int(label * SR), dtype=np.float32))
        else:
            chunks.append(np.asarray(v, dtype=np.float32))
    wav = np.concatenate(chunks)
    path = os.path.join(HERE, "output", f"_vadtest_{name}.wav")
    sf.write(path, wav, SR)
    return path, wav


def run_case(path, name, expect_note):
    src_dur = len(sf.read(path, dtype="float32")[0]) / SR
    t0 = time.perf_counter()
    out = vad_utils.trim(path, VAD_CFG)
    dt = (time.perf_counter() - t0) * 1000
    out_dur = len(out) / SR
    print(f"[{name}] 源 {src_dur:.2f}s -> 裁剪后 {out_dur:.2f}s "
          f"({len(out)} 样本) 耗时 {dt:.0f}ms  | {expect_note}")
    return out_dur


def main():
    src = os.path.join(HERE, "AI女友.wav")
    sp1 = load_speech_16k(src, 0.2, 2.5)
    sp2 = load_speech_16k(src, 2.8, 2.4)
    print(f"语音素材: 段1 {len(sp1)/SR:.2f}s, 段2 {len(sp2)/SR:.2f}s "
          f"(峰值 {float(np.max(np.abs(sp1))):.3f})")

    pa, _ = build_case([(0.4, None), (3.0, sp1), (0.6, None),
                        (2.5, sp2), (0.5, None)], "speech")
    pb, _ = build_case([(3.0, None)], "silence")
    rng = np.random.default_rng(7)
    pc, _ = build_case([(3.0, (rng.standard_normal(SR * 3) * 0.001)
                         .astype(np.float32))], "noise")

    run_case(pa, "A 语音拼接", "预期≈5.5s 语音全保留，静音全裁")
    run_case(pb, "B 纯静音", "基线保留原样，新版判空")
    run_case(pc, "C 低幅白噪", "预期无语音")


if __name__ == "__main__":
    main()
