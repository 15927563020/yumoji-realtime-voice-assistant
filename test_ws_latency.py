# -*- coding: utf-8 -*-
"""端到端时延探针：连 WS 发一条文字，逐条记录 reply/audio 到达时间。

用法：python test_ws_latency.py "今天好累"
输出：每条消息的到达时刻 + 汇总（首句文本耗时 / 首音频耗时 / 音频段数）。
"""
import asyncio
import json
import sys
import time

import websockets

URI = "ws://127.0.0.1:8780"


async def main(text: str):
    t0 = time.perf_counter()
    first_reply = None
    first_audio = None
    audios = 0
    last_msg = t0
    async with websockets.connect(URI, max_size=8 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"type": "text", "text": text}, ensure_ascii=False))
        while True:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=3.5)
            except asyncio.TimeoutError:
                if first_audio:
                    break
                print("!! 等首条消息超时")
                continue
            dt = time.perf_counter() - t0
            last_msg = time.perf_counter()
            m = json.loads(raw)
            t = m.get("type")
            if t == "reply":
                if first_reply is None:
                    first_reply = dt
                print(f"{dt:6.2f}s reply  : {m.get('text','')[:50]!r}")
            elif t == "audio":
                audios += 1
                if first_audio is None:
                    first_audio = dt
                print(f"{dt:6.2f}s audio#{audios} ({len(m.get('data',''))} b64)")
            elif t in ("thinking", "searching", "partial"):
                print(f"{dt:6.2f}s {t}")
            # 收尾：已收到音频且 3s 无新消息
            if first_audio and time.perf_counter() - last_msg > 3:
                break
    print("-" * 46)
    print(f"首句文本: {first_reply:.2f}s | 首段音频: {first_audio:.2f}s | "
          f"音频段数: {audios}" if first_audio else "未收到音频")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "今天好累"))
