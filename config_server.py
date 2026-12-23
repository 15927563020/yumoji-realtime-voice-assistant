# -*- coding: utf-8 -*-
"""HTTP 接口与静态资源：与 WebSocket 共用 8780 端口（由 pipeline 的
websockets.serve(process_request=...) 调用，不再单独开 HTTP 端口）。"""
import json
import os
from urllib.parse import unquote, urlparse

from websockets.datastructures import Headers
from websockets.http11 import Response

import config as C
from healthcheck import run_healthcheck

ROOT = os.path.dirname(os.path.abspath(__file__))

EXTENSIONS_MAP = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".ico": "image/x-icon",
}

# 静态文件白名单：只放行页面真正需要的资源，避免 config.json / 源码 / 日志被下载
ALLOWED_EXT = set(EXTENSIONS_MAP.keys())
DENIED_NAMES = {"config.json", "launcher.stderr.log", "launcher.stdout.log"}


def _json_response(status: int, reason: str, obj: dict) -> Response:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return Response(status, reason, Headers({
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
    }), data)


def _api_response(path: str, host: str = None) -> Response:
    if path == "/api/health":
        return _json_response(200, "OK", run_healthcheck())
    if path == "/api/public-config":
        # ws_url 按请求的 Host 头生成：本机访问是 127.0.0.1，手机/局域网访问是服务器局域网 IP
        ws_host = host or ("127.0.0.1:%d" % C.CONFIG["server"]["http_port"])
        body = {
            "model": C.CONFIG["llm"]["model"],
            "config_version": C.CONFIG.get("config_version", 1),
            "llm_base": C.CONFIG["llm"]["base_url"],
            "ws_url": "ws://%s" % ws_host,
            "role_name": C.CONFIG["role"]["name"],
            "tts_speaker": C.CONFIG["tts"]["speaker"],
            "tts_style": C.CONFIG["tts"].get("style", ""),
            "tts_styles": list(C.CONFIG["tts"].get("styles", {}).keys()),
        }
        return _json_response(200, "OK", body)
    return _json_response(404, "Not Found", {"error": "not found"})


def build_http_response(raw_path: str, host: str = None) -> Response:
    """把普通 HTTP 请求转成静态文件或 JSON API 响应。"""
    parsed = urlparse(raw_path)
    path = unquote(parsed.path)
    if path.startswith("/api/"):
        return _api_response(path, host)

    # 根路径直接返回语音页面，用户输入 http://127.0.0.1:8780 也能打开
    if path in ("", "/", "/index.html"):
        name = "Live-vocies.html"
    else:
        name = os.path.basename(path.rstrip("/"))
    ext = os.path.splitext(name)[1].lower()
    if name in DENIED_NAMES or (ext and ext not in ALLOWED_EXT):
        return _json_response(403, "Forbidden", {"error": "forbidden"})
    fp = os.path.join(ROOT, name)
    if not os.path.isfile(fp):
        return _json_response(404, "Not Found", {"error": "not found"})
    with open(fp, "rb") as f:
        data = f.read()
    ctype = EXTENSIONS_MAP.get(ext, "application/octet-stream")
    return Response(200, "OK", Headers({
        "Content-Type": ctype,
        "Content-Length": str(len(data)),
        "Cache-Control": "no-cache",
    }), data)


def http_process_request(connection, request):
    """websockets 的 process_request 钩子：WebSocket 升级交给 ws 处理，
    其余普通 HTTP 请求按静态资源/API 返回。"""
    upgrade = (request.headers.get("Upgrade", "") or "").lower()
    if upgrade == "websocket":
        return None
    return build_http_response(request.path, request.headers.get("Host"))
