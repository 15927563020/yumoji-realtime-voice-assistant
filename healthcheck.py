"""健康检查：校验项目内参考音频素材(AI女友.wav) 与本地端口状态。

注意：TTS 主引擎为本地 Kokoro（zf_xiaoxiao 晓晓音色），不需要参考音频参与合成；
本文件只做素材存在性与单端口 8780 的状态校验。

这里的 AI女友.wav 只是「素材是否就位」的静态校验，与 TTS 的存档路径
(tts.output_wav，写到 output/last_reply.wav) 区分开，避免每次合成
把参考素材覆盖掉。服务只监听一个端口（server.http_port，默认 8780），
HTTP 静态页/API 与 WebSocket 共用该端口。
"""
import os
import socket

import config as C

# 项目根目录下的参考素材（仅作存在性校验，不被动写）
WAV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "AI女友.wav")


def _port_state(port: int, host: str = "127.0.0.1") -> str:
    s = socket.socket()
    s.settimeout(0.3)
    try:
        return "listening" if s.connect_ex((host, port)) == 0 else "free"
    finally:
        s.close()


def _audio_state(path: str):
    """存在 + 能被解码才算正常。

    只做 os.path.exists 是不够的：文件可能是坏的、或像本项目的 AI女友.wav
    一样其实是 MP3（扩展名写成 .wav）。用 soundfile 探测才反映真实可用性。
    """
    if not os.path.exists(path):
        return False, "missing"
    try:
        import soundfile as sf
        info = sf.info(path)
        return True, f"{info.samplerate}Hz / {info.duration:.1f}s"
    except Exception as e:
        return False, f"undecodable ({type(e).__name__})"


def run_healthcheck() -> dict:
    http_port = C.CONFIG["server"]["http_port"]
    wav_ok, wav_detail = _audio_state(WAV_PATH)
    return {
        "ok": wav_ok,
        "ai_girlfriend_wav": wav_ok,
        "wav_detail": wav_detail,
        "wav_path": WAV_PATH,
        f"port_{http_port}": _port_state(http_port),
    }
