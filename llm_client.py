"""LLM 客户端：兼容 OpenAI 协议的 ollama 端点。

注意：ornith-1.5:9b 是推理(reasoning)模型，正式答案有时只出现在
choices[0].message.reasoning 字段、content 为空。此处做兼容：
content 优先；为空则回退到 reasoning 并提取最终的简短答案行。
"""
import json
import re
import time

import requests

MAX_RETRIES = 4


def _extract_final_answer(reasoning: str) -> str:
    """从推理链里粗略提取最终答案行。"""
    if not reasoning:
        return ""
    lines = [ln.strip() for ln in reasoning.splitlines() if ln.strip()]
    if not lines:
        return ""
    # 优先取出现在结论标记之后的行
    markers = ("因此", "所以", "综上", "结论", "答案", "总结", "一句话", "最终", "故")
    for i, ln in enumerate(lines):
        if any(m in ln for m in markers):
            tail = lines[i:] if i < len(lines) - 1 else [ln]
            # 取标记行之后（含）最后一条较短的答案候选
            cand = [l for l in tail if len(l) <= 60] or tail
            return cand[-1]
    # 没有标记就取最后一条较短行
    short = [l for l in lines if len(l) <= 60]
    return (short[-1] if short else lines[-1])


def chat(base_url: str, api_key: str, model: str, messages: list,
         temperature: float = 0.7, max_tokens: int = 600, timeout: int = 90) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last_exc = None
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
        except requests.RequestException as e:
            # 网络抖动 / DNS / 连接超时：云端 API 常见，同样值得重试
            wait = min(1.5 * (2 ** attempt), 12)
            print(f"[llm_client] 网络异常（{type(e).__name__}），"
                  f"第 {attempt + 1}/{MAX_RETRIES} 次重试，等待 {wait:.1f}s")
            last_exc = e
            if attempt < MAX_RETRIES - 1:
                time.sleep(wait)
                continue
            raise

        # 400/模板校验类错误重试也不会变好，直接抛出，别让用户干等 20 秒
        if resp.status_code >= 500 and "Jinja Exception" in resp.text:
            resp.raise_for_status()
        if resp.status_code == 429 or resp.status_code >= 500:
            # 429 = 免费额度速率限制；5xx = 服务端临时故障，两者都值得重试
            ra = resp.headers.get("Retry-After")
            try:
                wait = float(ra)
            except (TypeError, ValueError):
                wait = min(1.5 * (2 ** attempt), 12)
            print(f"[llm_client] HTTP {resp.status_code}，"
                  f"第 {attempt + 1}/{MAX_RETRIES} 次重试，等待 {wait:.1f}s")
            last_exc = requests.HTTPError(
                "HTTP %d after %d retries" % (resp.status_code, MAX_RETRIES))
            if attempt < MAX_RETRIES - 1:
                time.sleep(wait)
                continue
            resp.raise_for_status()
        resp.raise_for_status()
        resp.encoding = "utf-8"
        msg = resp.json()["choices"][0]["message"]
        content = (msg.get("content") or "").strip()
        if content:
            return content
        # 推理模型有时只把答案写在推理字段里：Ollama 用 reasoning，
        # 智谱 GLM 用 reasoning_content，两者都兼容
        reasoning = (msg.get("reasoning") or msg.get("reasoning_content") or "").strip()
        if reasoning:
            return _extract_final_answer(reasoning)
        return ""
    raise last_exc or RuntimeError("llm chat failed")


def chat_stream(base_url: str, api_key: str, model: str, messages: list,
                temperature: float = 0.7, max_tokens: int = 600,
                timeout: int = 90):
    """流式版 chat：yield 增量文本片段（OpenAI 兼容 SSE，智谱免费模型支持）。

    重试语义与 chat 一致，但仅覆盖「连接建立 / 首包 HTTP 状态」阶段；
    开始吐字后的中途异常直接抛给调用方（重放会导致前缀重复），
    由调用方决定用手头内容收尾还是回退整段路径。
    """
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last_exc = None
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.post(url, json=payload, headers=headers,
                                 timeout=timeout, stream=True)
        except requests.RequestException as e:
            wait = min(1.5 * (2 ** attempt), 12)
            print(f"[llm_client] 流式网络异常（{type(e).__name__}），"
                  f"第 {attempt + 1}/{MAX_RETRIES} 次重试，等待 {wait:.1f}s")
            last_exc = e
            if attempt < MAX_RETRIES - 1:
                time.sleep(wait)
                continue
            raise

        if resp.status_code >= 500 and "Jinja Exception" in resp.text:
            resp.raise_for_status()
        if resp.status_code == 429 or resp.status_code >= 500:
            ra = resp.headers.get("Retry-After")
            try:
                wait = float(ra)
            except (TypeError, ValueError):
                wait = min(1.5 * (2 ** attempt), 12)
            print(f"[llm_client] 流式 HTTP {resp.status_code}，"
                  f"第 {attempt + 1}/{MAX_RETRIES} 次重试，等待 {wait:.1f}s")
            last_exc = requests.HTTPError("HTTP %d" % resp.status_code)
            try:
                resp.close()
            except Exception:
                pass
            if attempt < MAX_RETRIES - 1:
                time.sleep(wait)
                continue
            raise last_exc
        resp.raise_for_status()

        # 进入数据流：此后不再重试
        # 注意：llama-server 的 SSE 响应头不带 charset，requests 会按 ISO-8859-1
        # 解码导致中文乱码，必须自己按 UTF-8 解码字节流
        for raw in resp.iter_lines(decode_unicode=False):
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace")
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            choices = obj.get("choices") or [{}]
            delta = choices[0].get("delta") or {}
            chunk = delta.get("content")
            if chunk:
                yield chunk
        return
    raise last_exc or RuntimeError("llm chat_stream failed")
