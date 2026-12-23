"""启动器：健康检查后启动语音管道（单端口 8780，同时托管页面/API/WebSocket）。"""
import asyncio
import sys
import threading

# Windows 控制台/重定向默认 GBK，打印个别 Unicode 字符会抛 UnicodeEncodeError，
# 直接把整轮对话打断；这里统一改成替换模式，编码异常不再影响主流程。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass

import healthcheck
import pipeline


def main():
    print("羽墨季语音 启动中...")
    hc = healthcheck.run_healthcheck()
    print("健康检查:", hc)
    asyncio.run(pipeline.serve())


if __name__ == "__main__":
    main()
