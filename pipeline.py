"""语音对话管道（WebSocket）：VAD -> STT -> LLM -> TTS。浏览器按 16k 单声道 int16 PCM 分片上传，说完发 {type:end}；
后端裁剪静音、识别、调用 LLM（命中文化关键词则注入知识）、TTS，依次回传 partial(识别文本) / reply(回复文本) / audio(mp3)。
"""
import asyncio
import base64
import io
import json
import logging
import os
import queue as _queue
import tempfile
import threading
import wave

import re
from collections import Counter

import soundfile as sf
import websockets

import config as C
import config_server
import inject_knowledge
import llm_client
import stt
from stt import transcribe
import tts_edge
import tts_kokoro
from vad_utils import trim
from websearch import (exchange_rate, extract_city, format_for_llm,
                       needs_search, search, weather)

_TMP = os.path.join(tempfile.gettempdir(), "vocies_live")
os.makedirs(_TMP, exist_ok=True)

SAMPLE_RATE = 16000
FALLBACK_REPLY = "（我没听清，能再说一遍吗？）"

# ── STT 语义过滤器：丢弃明显不是人说话的噪音识别结果 ──
_NOISE_PATTERNS = re.compile(
    r"^("
    r"字幕\s*by|by\s*字幕"                     # 字幕水印
    r"|广告|通知|推送|提醒|系统消息"            # 系统提示音
    r"|^\s*[\d\W]+$"                            # 纯数字/符号/标点
    r"|^.?$"                                     # 空或单字（太短不可能是正常说话）
    r")",
    re.IGNORECASE,
)
_REPEAT_PATTERN = re.compile(r"(.{2,})\s+\1$")    # "进来当吧 进来当吧"
# 视频/直播口播套话（用户后台看视频/直播时声音被麦克风录进来）：
# ── L1：多字强广告词（命中即拦截）
# ── L2：软广告词（短文本里堆叠 ≥2 个才拦截，避免误伤「主播/微信」等口语单字）
# 经典口播套路 + 直播打赏套路全覆盖，并把日志口径由通用「media」细化为具体类别
_AD_L1 = [
    "谢谢观看", "感谢观看", "感谢支持", "感谢您的", "感谢大家", "感谢聆听",
    "欢迎订阅", "欢迎来到", "欢迎收看", "欢迎来到直播间",
    "一键三连", "求三连", "求关注", "求点赞", "求订阅",
    "加微信", "加个微信", "加群", "加关注", "加粉丝", "微信公众号",
    "下期再见", "下集再见", "下一集再见", "下一期再见", "我们下期", "精彩继续", "马上回来",
    "开通会员", "开会员", "评论区见", "直播间", "家人们", "老铁们",
    "粉丝团", "嘉年华",
]
_AD_SOFT = [
    "点赞", "关注", "订阅", "投币", "收藏", "打赏", "三连",
    "火箭", "飞机", "礼物", "红包", "主播", "弹幕", "点个赞",
]
_MEDIA_PATTERNS = re.compile("|".join(re.escape(w) for w in _AD_L1), re.IGNORECASE)


def _phrase_repeat(text: str, min_rep: int = 3) -> bool:
    """标点/空白切分后任一片段(≥2字)重复≥min_rep次 → 媒体口播/回声（如"欢迎订阅×3"）"""
    segs = [s for s in re.split(r"[，。！？、,.!?\s；;：:]+", text) if len(s) >= 2]
    if not segs:
        return False
    return any(v >= min_rep for v in Counter(segs).values())


def _is_valid_utterance(text: str) -> bool:
    """返回 True 才发给 LLM；False = 噪音/背景音，静默丢弃。"""
    t = text.strip()
    if not t:
        return False
    if _NOISE_PATTERNS.match(t):
        print(f"[pipeline] FILTERED(noise): {t!r}", flush=True)
        return False
    if _REPEAT_PATTERN.search(t):
        print(f"[pipeline] FILTERED(repeat): {t!r}", flush=True)
        return False
    # 连续重复单字 ≥4 次（如"啊啊啊啊"、"嗯嗯嗯嗯"）
    if re.search(r"(.)\1{3,}", t):
        print(f"[pipeline] FILTERED(stutter): {t!r}", flush=True)
        return False
    # 视频/直播口播套话（L1：多字强广告词命中即拦）
    if _MEDIA_PATTERNS.search(t):
        print(f"[pipeline] FILTERED(media): {t!r}", flush=True)
        return False
    # L2：短文本里 ≥2 个软广告词（避免误伤自然对话里的单字口语词）
    if len(t) <= 40:
        soft_hits = sum(1 for w in _AD_SOFT if w in t)
        if soft_hits >= 2:
            print(f"[pipeline] FILTERED(ad-dense): {t!r}", flush=True)
            return False
    # 同一短语重复 ≥3 次（"谢谢观看,欢迎订阅,欢迎订阅,欢迎订阅"）
    if _phrase_repeat(t):
        print(f"[pipeline] FILTERED(repeat3): {t!r}", flush=True)
        return False
    return True


# ── 回复质量守卫：拦截「四字/对仗诗句」八股（女友角色严格禁止）──
# 成因：role.rules 里若把违禁的 4+4 对仗当反面例子写出来，模型会负向锚定、
# 反而照着写。这里在运行时兜底——一旦模型又吐出对仗诗句，强制用更强指令重生成。
_CASUAL = set(
    "的了吗呢吧啊呀哦嘛呗咧哈咯喂哎呦是都在我你他她它这那不没就还都会议"
    "想说看听给对和跟被把让叫着过吗噢喔额嗯".split()
)


def _looks_poetic(text: str) -> bool:
    """回复像 4+4 对仗诗句（如「山川异域，风月同天」）则返回 True。

    判定：去掉标点后 4~16 个汉字，且被一个中顿标点切成两段、两段长度接近
    （3~8 字、差 <=2），同时几乎不含口语虚词——典型的八股对仗。
    """
    t = re.sub(r'[^\u4e00-\u9fff，,。！？!?、；;]', '', text)
    if not (4 <= len(t) <= 16):
        return False
    for sep in '，,、；;':
        if sep in t:
            a, _, b = t.partition(sep)
            if 3 <= len(a) <= 8 and 3 <= len(b) <= 8 and abs(len(a) - len(b)) <= 2:
                cas = sum(1 for ch in text if ch in _CASUAL)
                return cas <= 1
    return False


# 开场语气词 / 表情符号是 role.rules 明文禁止、但模型经常「口是心非」漏掉的硬约束。
# 与其指望模型自觉，不如在出口处机械执行，保证最终发到用户耳朵里的一定合规。
_LEADING_FILLER = re.compile(
    r'^[\s（(]*'
    r'(哎呀|好的|嗯+|这个嘛|其实|那个|呃|哎+|哟|嗨|哈喽|你好|抱歉|对不起)'
    r'[，,。.：:!！?？~～\s]*'
)
_EMOJI = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\u2190-\u21FF\u2B00-\u2BFF\uFE0F\u200D\u20E3]')


def _sanitize_reply(text: str) -> str:
    """出口清洗：去表情符号、去 Markdown 标记、去开场语气词。"""
    t = _EMOJI.sub('', text)
    t = re.sub(r'`{1,3}|[*_~]{1,3}', '', t)
    t = _LEADING_FILLER.sub('', t)
    t = t.lstrip('….,，、 ')
    return t.strip()

# 多轮对话记忆：按连接(session)维护滚动窗口，键为 id(websocket)
_SESSIONS: dict = {}

# 运行期 LLM 配置覆盖：按连接(session)隔离。
# 浏览器下发的 config 只作用于当前连接，不会写回全局 config.json，
# 保证 config.json 始终是权威默认值。
_SESSION_CFG: dict = {}


def _get_history(ws) -> list:
    """取该连接的对话历史（user/assistant 交替的消息列表）。"""
    key = id(ws)
    if key not in _SESSIONS:
        _SESSIONS[key] = []
    return _SESSIONS[key]


def _push_turn(ws, user_text: str, reply: str):
    """把一轮对话追加进历史，并按 max_turns 滚动裁剪。"""
    if not C.CONFIG.get("memory", {}).get("enabled", True):
        return
    hist = _get_history(ws)
    hist.append({"role": "user", "content": user_text})
    hist.append({"role": "assistant", "content": reply})
    max_turns = C.CONFIG.get("memory", {}).get("max_turns", 8)
    max_msgs = max(1, max_turns) * 2
    if len(hist) > max_msgs:
        del hist[: len(hist) - max_msgs]


def _clear_session(ws):
    _SESSIONS.pop(id(ws), None)
    _SESSION_CFG.pop(id(ws), None)


async def _send(ws, obj: dict):
    """尽力发送 JSON 消息；失败不打断主流程（连接可能已断开）。"""
    try:
        await ws.send(json.dumps(obj, ensure_ascii=False))
    except Exception:
        pass


def _pcm16_to_wav(pcm: bytes, sr: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


_OCC_KEYWORDS = (
    "杭州", "水彩", "画画", "画什么", "画啥", "画纸", "画笔", "颜料", "作品",
    "画师", "画家", "职业", "工作", "上班", "做什么", "干嘛", "西湖",
)


def _occupation_hint(user_text: str, history: list = None) -> str:
    """只有用户问起相关话题时才注入职业设定；没问时用中性约束，不出现具体职业词。"""
    text = user_text or ""
    if history:
        text += " " + " ".join(str(m.get("content", "")) for m in history[-4:])
    if any(k in text for k in _OCC_KEYWORDS):
        return f"你的身份是{C.CONFIG['role']['occupation']}，用户已经问起，可以自然回答。"
    return "不要主动提自己的职业、爱好或所在地，用户没问就不要展开这些话题。"


def _build_messages(user_text: str, history: list = None, web_context: str = "",
                    extra_sys: str = "") -> list:
    role = C.CONFIG["role"]
    # 职业（杭州水彩画师）默认不写进基础人设，只有用户问起时才注入，避免每轮主动汇报画水彩
    parts = [
        f"你是{role['name']}，{role['age']}岁。"
        f"{role['style']}。{role['rules']}"
    ]
    occ = _occupation_hint(user_text, history)
    if occ:
        parts.append(occ)
    # 事实性硬约束：实时信息必须依赖联网结果，不确定就直说，禁止编造
    parts.append(
        "回答必须基于客观事实与实时信息，独立思考，不要迎合我。"
        "涉及天气、新闻、价格、日期、赛事、人物等实时信息或你不确定的事，"
        "必须以联网结果为准；没查到或不确定就直接说不清楚，绝不编造具体数字或事实。"
    )
    # 知识库注入：命中文化背景关键词时补充片段；受 config.knowledge.enabled 控制。
    inj = ""
    if C.CONFIG.get("knowledge", {}).get("enabled", True):
        inj = inject_knowledge.maybe_inject(user_text)
    if inj:
        parts.append(inj)
    if web_context:
        if web_context == _NO_WEB_RESULT:
            parts.append(
                "本次联网查询没有找到可靠结果。请直接告诉用户目前查不到或不确定，"
                "不要凭记忆编造实时数据或具体数字。"
            )
        else:
            # 联网检索到的实时信息：准确优先，口语化转述
            parts.append(
                "以下是刚刚联网查到的实时信息，用于回答用户关于实时情况的问题：\n\n"
                f"{web_context}\n\n"
                "要求：优先依据这些信息准确回答，可以自然表述，"
                "不要说「根据搜索结果」「据网页显示」这类话；"
                "不要编造结果里没有的数据，信息不足就如实说不确定。"
            )
    if extra_sys:
        # 守卫重生成专用：把"禁止对仗诗句"的强指令合并进系统提示
        parts.append(extra_sys)
    # Qwen3.5 的聊天模板要求 system 消息只能出现在最开头且只有一条：
    # 所有系统级补充必须合并进同一条 system，否则 llama-server 直接返回 500
    messages = [{"role": "system", "content": "\n\n".join(parts)}]
    # 多轮记忆：把历史窗口注入到当前用户句之前
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": user_text})
    return messages


def _get_llm_cfg(ws) -> dict:
    """取该连接生效的 LLM 配置：本连接覆盖过的字段优先，其余回退 config.json。"""
    cfg = dict(C.CONFIG["llm"])
    cfg.update(_SESSION_CFG.get(id(ws), {}).get("llm", {}))
    return cfg


def _get_tts_cfg(ws) -> dict:
    """取该连接生效的 TTS 配置：先展开风格预设，再套用本连接覆盖。"""
    base = C.CONFIG.get("tts", {})
    styles = base.get("styles", {})
    cfg = {k: v for k, v in base.items() if k != "styles"}
    cfg.update(styles.get(base.get("style", ""), {}))

    override = dict(_SESSION_CFG.get(id(ws), {}).get("tts", {}))
    style = override.pop("style", None)
    cfg.update(override)
    if style:  # 前端切换风格：重新展开该风格的预设参数
        cfg.update(styles.get(style, {}))
        cfg["style"] = style
    return cfg


async def _generate_reply(ws, user_text: str, history: list = None,
                          web_context: str = "", extra_sys: str = "") -> str:
    llm = _get_llm_cfg(ws)
    try:
        # requests.post 是阻塞调用，放线程里跑，避免卡住事件循环
        # 导致 keepalive 超时断线（推理模型单轮 16~20s 尤其明显）
        return await asyncio.to_thread(
            llm_client.chat,
            llm["base_url"], llm["api_key"], llm["model"],
            _build_messages(user_text, history, web_context, extra_sys),
            llm.get("temperature", 0.5),
            llm.get("max_tokens", 350),
        )
    except Exception as e:
        return f"（LLM 连接失败：{e}）"


# ── 流式分句：LLM 边生成边切句，每凑够一句立即 TTS 下发 ──
_SENT_STRONG = "。！？!?；;\n"   # 强标点：必切
_SENT_COMMA = "，,"              # 弱标点：左侧累计够长才切（首包更快）


def _split_sentences(buf: str, final: bool = False):
    """从累积文本切出可直接合成的句子，返回 (句子列表, 余下缓冲)。

    强标点处必切；无强标点时逗号左侧 ≥5 字也切（女友角色单句本就短，
    早切早出声）。final=True 收尾时把余量全部吐出。
    """
    outs = []
    while True:
        strong = [i for i in (buf.find(c) for c in _SENT_STRONG) if i != -1]
        if strong:
            i = min(strong)
            outs.append(buf[:i + 1])
            buf = buf[i + 1:]
            continue
        if final:
            break
        cut = -1
        for c in _SENT_COMMA:
            i = buf.find(c)
            if i != -1 and i >= 5 and (cut == -1 or i < cut):
                cut = i
        if cut == -1:
            break
        outs.append(buf[:cut + 1])
        buf = buf[cut + 1:]
    if final and buf.strip():
        outs.append(buf)
        buf = ""
    return outs, buf


async def _speak_chunk(ws, chunk: str, tts: dict, spoken: list, wav_parts: list = None):
    """清洗单个句子并立即 TTS 下发；实际说出的文本追加进 spoken。"""
    text = _sanitize_reply(chunk)
    if not text:
        return
    if _looks_poetic(text):
        # 流式路径没有整句重生成机会：口语兜底替换，保证绝不念诗
        print(f"[pipeline] POETRY(chunk) replaced: {text[:30]!r}", flush=True)
        text = "我换个说法，直接说重点。"
    try:
        mp3 = await _tts_speak(ws, text, tts, wav_parts)
    except Exception as e:
        mp3 = b""
        print("TTS 失败:", e)
    spoken.append(text)
    # 文字随句更新（累计全文，前端逐句增长显示）
    await _send(ws, {"type": "reply", "text": "".join(spoken)})
    if mp3:
        await _send(ws, {"type": "audio", "data": base64.b64encode(mp3).decode()})
    else:
        print("[pipeline] WARNING: TTS produced no audio!", flush=True)


async def _reply_and_speak(ws, user_text: str):
    """回复主流程（流式优先）：LLM 流式生成 -> 按句切分 -> 逐句 TTS 下发。

    首句合成不等整段生成完；流式不可用/零输出时回退整段路径
    （含对仗诗句守卫重生成）。两条路径最终都把实际说出的文本写入记忆。
    """
    await _send(ws, {"type": "thinking"})
    history = _get_history(ws)
    # 联网检索：命中实时/事实类问题时先查网页，再把结果喂给 LLM
    web_ctx = await _maybe_web_context(ws, user_text)
    llm = _get_llm_cfg(ws)
    tts = _get_tts_cfg(ws)
    messages = _build_messages(user_text, history, web_ctx)

    spoken = []          # 实际播报过的句子（已清洗）
    wav_parts = []       # 本轮 Kokoro 各段 wav，结束后合并存档为完整回复
    buf = ""             # 未成句的余量
    got_any = False      # 流是否吐过字
    failed = False       # 流中途挂了
    # requests 流是阻塞迭代器：放线程泵进队列，事件循环不卡
    q = _queue.Queue()

    def _pump():
        try:
            for d in llm_client.chat_stream(
                llm["base_url"], llm["api_key"], llm["model"], messages,
                llm.get("temperature", 0.5), llm.get("max_tokens", 120),
            ):
                q.put(("d", d))
            q.put(("end", None))
        except Exception as e:
            q.put(("err", e))

    threading.Thread(target=_pump, daemon=True).start()
    loop = asyncio.get_running_loop()
    while True:
        kind, item = await loop.run_in_executor(None, q.get)
        if kind == "d":
            got_any = True
            buf += item
            sents, buf = _split_sentences(buf)
            for s in sents:
                await _speak_chunk(ws, s, tts, spoken, wav_parts)
        elif kind == "end":
            break
        else:  # err
            print(f"[pipeline] 流式中断: {type(item).__name__}: {item}", flush=True)
            failed = True
            break

    if failed and not spoken:
        # 流式完全不可用：回退整段路径（含守卫重生成），行为与旧版一致
        reply = (await _generate_reply(ws, user_text, history, web_ctx)).strip() \
            or FALLBACK_REPLY
        if _looks_poetic(reply):
            print(f"[pipeline] POETRY detected, regenerating: {reply[:40]!r}",
                  flush=True)
            strict = (
                "你刚才的回复是诗句/四字对仗八股，这是绝对禁止的。必须改成最口语、最日常的"
                "聊天句子，像朋友发微信：带主语、用「我/你/咱们」、允许口语虚词"
                "（的了吗呢吧啊呀），不要任何四字短语或排比。只回正常人在说的话。"
            )
            reply2 = (await _generate_reply(
                ws, user_text, history, web_ctx, extra_sys=strict)).strip()
            if reply2 and not _looks_poetic(reply2):
                reply = reply2
            else:
                reply = "嗯…我在呢。你想聊点什么，我都陪你。"
        reply = _sanitize_reply(reply)
        print(f"[pipeline] LLM[{_get_llm_cfg(ws).get('model')}](fallback)"
              f"{'+web' if web_ctx else ''} -> {len(reply)} chars: {reply[:60]!r}",
              flush=True)
        try:
            mp3 = await _tts_speak(ws, reply, tts, wav_parts)
        except Exception as e:
            mp3 = b""
            print("TTS 失败:", e)
        await _send(ws, {"type": "reply", "text": reply})
        if mp3:
            await _send(ws, {"type": "audio",
                             "data": base64.b64encode(mp3).decode()})
        else:
            print("[pipeline] WARNING: TTS produced no audio!", flush=True)
        tts_kokoro.save_wav(tts.get("output_wav"), wav_parts)
        _push_turn(ws, user_text, reply)
        return

    # 流式路径收尾：把不成句的余量全部吐出
    for s in _split_sentences(buf, final=True)[0]:
        await _speak_chunk(ws, s, tts, spoken, wav_parts)
    if not spoken:
        # LLM 一个字没吐（如网关异常返回空流）：兜底一句，保持有回应
        await _speak_chunk(ws, FALLBACK_REPLY, tts, spoken, wav_parts)
    tts_kokoro.save_wav(tts.get("output_wav"), wav_parts)
    full_said = "".join(spoken)
    print(f"[pipeline] LLM[{llm.get('model')}](stream){'+web' if web_ctx else ''}"
          f" -> {len(full_said)} chars: {full_said[:60]!r}", flush=True)
    _push_turn(ws, user_text, full_said)


_NO_WEB_RESULT = "__NO_WEB_RESULT__"


async def _maybe_web_context(ws, user_text: str) -> str:
    """需要联网时检索实时信息，返回给 LLM 的上下文。

    不需要联网返回空串；尝试过但没查到返回 _NO_WEB_RESULT，
    由系统提示明确要求模型回答「查不到/不确定」，禁止凭记忆编造。
    """
    cfg = C.CONFIG.get("websearch", {})
    if not cfg.get("enabled", True):
        return ""
    if not needs_search(user_text):
        return ""
    await _send(ws, {"type": "searching"})

    # 天气/汇率走专用数据源：通用搜索对这类「要具体数值」的问题只能给出
    # 一堆网站入口和笼统摘要，拿不到数字，专用 API 才有实况。
    if re.search(r"天气|气温|下雨|多少度|冷吗|热吗", user_text):
        city = extract_city(user_text)
        if city:
            w = await asyncio.to_thread(weather, city)
            if w:
                return f"实时天气数据：{w}"
    if re.search(r"汇率|兑换|值多少|兑美元|兑人民币", user_text):
        fx = await asyncio.to_thread(exchange_rate, user_text)
        if fx:
            return f"实时汇率数据：{fx}"

    try:
        results = await asyncio.to_thread(
            search, user_text,
            cfg.get("max_results", 5), cfg.get("timeout", 8),
        )
    except Exception as e:
        print(f"[pipeline] 搜索异常: {e}", flush=True)
        return _NO_WEB_RESULT
    if not results:
        print("[pipeline] 搜索无结果，按未知处理", flush=True)
        return _NO_WEB_RESULT
    return format_for_llm(results, cfg.get("max_chars", 1200))


async def _kokoro_tts(reply: str, tts: dict, collect: list = None) -> bytes:
    try:
        return await asyncio.to_thread(
            tts_kokoro.synth_mp3, reply,
            rate=tts.get("rate", "+0%"), save_path=None, collect=collect,
        )
    except Exception as e:
        print(f"[pipeline] Kokoro TTS 失败: {type(e).__name__}: {e}", flush=True)
        return b""


async def _edge_tts(reply: str, tts: dict, collect: list = None) -> bytes:
    """Edge 晓晓原声（与 AI女友.wav 同源）；失败返回空字节，不混用其它音色。"""
    try:
        mp3 = await tts_edge.synth_mp3_race(
            reply,
            voice=tts.get("voice", tts_edge.DEFAULT_VOICE),
            rate=tts.get("rate", "+0%"),
            volume=tts.get("volume", "+0%"),
            pitch=tts.get("pitch", "+0Hz"),
            save_path=None,
            n=3, timeout=5.5,
        )
        if not mp3:
            print("[pipeline] Edge TTS 多次重试仍失败（本轮仅下发文字）", flush=True)
            return b""
        if collect is not None:
            try:
                import io as _io
                import soundfile as sf

                wav, sr = sf.read(_io.BytesIO(mp3), dtype="float32")
                if wav.ndim > 1:
                    wav = wav[:, 0]
                collect.append((wav, sr))
            except Exception:
                pass
        return mp3
    except Exception as e:
        print(f"[pipeline] Edge TTS 异常: {type(e).__name__}: {str(e)[:80]}", flush=True)
        return b""


async def _tts_speak(ws, reply: str, tts: dict, collect: list = None) -> bytes:
    """合成语音，返回 mp3 字节。

    默认使用 Edge 晓晓原声（zh-CN-XiaoxiaoNeural，与 AI女友.wav 同源）；
    engine=local-kokoro 时使用本地 Kokoro zf_xiaoxiao。两者不互相兜底，避免混用音色。
    """
    if tts.get("engine", "edge-tts") == "local-kokoro":
        return await _kokoro_tts(reply, tts, collect)
    return await _edge_tts(reply, tts, collect)


async def _process_turn(ws, pcm: bytes):
    if not pcm:
        # 空音频直接丢弃：否则会白白跑一遍 VAD + STT 模型推理，既耗时又刷日志
        print("[pipeline] empty PCM, skip", flush=True)
        return
    print(f"[pipeline] received {len(pcm)} bytes PCM audio")
    wav_path = os.path.join(_TMP, f"{id(ws)}.wav")
    try:
        with open(wav_path, "wb") as f:
            f.write(_pcm16_to_wav(pcm))

        # VAD 裁剪静音（失败则跳过）。VAD/STT 均为同步阻塞调用，
        # 必须放进线程，否则会卡死事件循环 → keepalive 超时（1011 断线）
        try:
            trimmed = await asyncio.to_thread(trim, wav_path, C.CONFIG["vad"])
            if len(trimmed) == 0:
                # fail-closed：VAD 未检出语音（纯静音/噪音）→ 直接短路，
                # 不写 wav 不跑 STT，省一次白推理
                print("[pipeline] VAD: no speech, skip", flush=True)
                return
            sf.write(wav_path, trimmed, SAMPLE_RATE)
        except Exception as e:
            # 不静默：VAD 长期失败会让音频不裁剪、识别质量下降，需要能看见
            print(f"[pipeline] VAD trim failed, using raw audio: {e}", flush=True)

        text = await asyncio.to_thread(transcribe, wav_path)
        print(f"[pipeline] STT: {text[:80]!r}")

        if text and not _is_valid_utterance(text):
            # 噪音/背景音：只记日志，不回显到界面，也不发给 LLM。
            # 回显会让用户看到"字幕by索兰娅"这类误识别文本，误以为系统在乱说话。
            print(f"[pipeline] DROPPED (not valid utterance): {text[:80]!r}", flush=True)
            return

        await _send(ws, {"type": "partial", "text": text})
        if text:
            await _reply_and_speak(ws, text)
    finally:
        # 临时 wav 用后即删：否则每次对话都留一个文件在 %TEMP% 里永不清理
        try:
            os.remove(wav_path)
        except OSError:
            pass


async def handler(websocket):
    pcm = bytearray()
    try:
        async for message in websocket:
            if isinstance(message, bytes):
                pcm += message
                continue
            try:
                msg = json.loads(message)
            except Exception:
                continue
            t = msg.get("type")
            if t == "audio":
                pcm += base64.b64decode(msg.get("data", ""))
            elif t == "end":
                try:
                    await _process_turn(websocket, bytes(pcm))
                except Exception as e:
                    print("处理音频失败:", e)
                    await _send(websocket, {"type": "reply", "text": f"（处理出错了：{str(e)[:80]}）"})
                pcm = bytearray()
            elif t == "text":
                try:
                    await _reply_and_speak(websocket, msg.get("text", ""))
                except Exception as e:
                    print("处理文本失败:", e)
                    await _send(websocket, {"type": "reply", "text": f"（处理出错了：{str(e)[:80]}）"})
            elif t == "config":
                # 前端下发运行期配置（llm / tts）：仅作用于当前连接，不污染全局 config.json
                sess = _SESSION_CFG.setdefault(id(websocket), {})
                for scope in ("llm", "tts"):
                    if isinstance(msg.get(scope), dict):
                        sess.setdefault(scope, {}).update(msg[scope])
            elif t == "reset":
                # 清空当前连接的对话记忆
                _clear_session(websocket)
                await _send(websocket, {"type": "reset_ack", "text": "记忆已清空"})
    finally:
        # 连接断开，释放该会话的记忆
        _clear_session(websocket)


def _warmup_llm():
    """后台发一次 1-token 请求：初始化 CUDA 图，并把系统提示词前缀写入 KV 缓存，
    这样用户第一句话只需要计算新增的用户文本，少等 1~2 秒。"""
    try:
        llm = dict(C.CONFIG["llm"])
        msgs = _build_messages("你好", [], "")
        llm_client.chat(llm["base_url"], llm["api_key"], llm["model"], msgs,
                        llm.get("temperature", 0.5), 1, timeout=120)
        print("[pipeline] LLM 预热完成（系统提示已缓存）", flush=True)
    except Exception as e:
        print(f"[pipeline] LLM 预热失败: {type(e).__name__}: {e}", flush=True)


async def serve():
    # HTTP 页面/API 与 WebSocket 共用同一端口（默认 8780），不再额外监听 8781
    # 监听地址由 server.host 控制：默认 127.0.0.1 仅本机；需要手机/局域网访问时改 0.0.0.0
    host = C.CONFIG["server"].get("host", "127.0.0.1")
    port = C.CONFIG["server"].get("http_port", 8780)
    logging.getLogger("websockets.server").setLevel(logging.WARNING)
    loop = asyncio.get_running_loop()
    # 仅本地 Kokoro 引擎需要后台预热；Edge 晓晓原声无需本地加载
    if C.CONFIG.get("tts", {}).get("engine", "edge-tts") == "local-kokoro":
        loop.run_in_executor(None, tts_kokoro.preload)
    # STT 引擎后台预热：whisper 首次加载 ~9s，不预热用户首句会被卡
    loop.run_in_executor(None, stt.preload)
    # LLM 预热：缓存系统提示词，降低首轮响应延迟
    loop.run_in_executor(None, _warmup_llm)
    # keepalive 容错：即便事件循环短暂繁忙也不误判断线（兜底，主因已用 to_thread 解耦）
    async with websockets.serve(
        handler, host, port,
        process_request=config_server.http_process_request,
        ping_interval=30, ping_timeout=120, close_timeout=30,
        # 默认单帧上限仅 1MB：免按钮模式下一次说完可能录到 30s 音频，
        # 16k/16bit PCM 经 base64 约 1.28MB，会触发 1009 被服务端掐断。
        # 放宽到 8MB（≈180s 语音），彻底避免长句断线。
        max_size=8 * 1024 * 1024,
    ):
        await asyncio.Future()
