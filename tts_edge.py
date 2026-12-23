# -*- coding: utf-8 -*-
"""Edge TTS：微软晓晓原声（zh-CN-XiaoxiaoNeural），与 AI女友.wav 同源（ECAPA 0.963）。

只使用这一个云端音色，不混用其它引擎；网络异常时并行竞速重试，全部失败则返回空字节
（文字仍会下发，不再切换本地音色）。
"""
import asyncio
import io
import os

import edge_tts

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"


async def _attempt(text: str, voice: str, rate: str, volume: str, pitch: str,
                   save_path: str = None, connect_timeout: int = 4) -> bytes:
    comm = edge_tts.Communicate(
        text, voice, rate=rate, volume=volume, pitch=pitch,
        connect_timeout=connect_timeout, max_retries=0,
    )
    buf = io.BytesIO()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf.write(chunk["data"])
    mp3 = buf.getvalue()
    if mp3 and save_path:
        try:
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            with open(save_path, "wb") as f:
                f.write(mp3)
        except Exception:
            pass
    return mp3


async def synth_mp3_race(text: str, voice: str = DEFAULT_VOICE, rate: str = "+0%",
                         volume: str = "+0%", pitch: str = "+0Hz",
                         save_path: str = None, n: int = 3,
                         timeout: float = 5.5) -> bytes:
    """并行 n 条连接抢第一条成功的音频；全部失败/超时返回 b""。"""
    loop = asyncio.get_running_loop()
    tasks = [
        asyncio.create_task(_attempt(text, voice, rate, volume, pitch, save_path))
        for _ in range(n)
    ]
    pending = set(tasks)
    try:
        deadline = loop.time() + timeout
        while pending:
            rem = deadline - loop.time()
            if rem <= 0:
                return b""
            done, pending = await asyncio.wait(
                pending, timeout=rem, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                return b""
            for t in done:
                if t.cancelled():
                    continue
                try:
                    b = t.result()
                    if b:
                        return b
                except Exception:
                    pass
        return b""
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
