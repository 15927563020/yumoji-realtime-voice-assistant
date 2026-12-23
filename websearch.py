"""联网搜索：让羽墨季能查到模型训练数据之外的信息（天气、新闻、价格、赛事等）。

搜索源选的是 cn.bing.com 结果页 —— 不需要申请任何 API Key，国内直连约 0.4s；
DuckDuckGo 在国内不可达，百度/搜狗结果页反爬较重、结构不稳定。
抓取的是服务端渲染的 HTML，用正则提取标题/摘要/链接，不执行页面脚本。

设计原则：搜索是**增强**而非**阻断**。任何环节失败（超时、被限流、解析不到）
都返回空列表，由调用方按「没搜到」继续正常作答，绝不让对话崩掉。
"""
import html as html_mod
import re
import urllib.parse

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
ENDPOINT = "https://cn.bing.com/search"

# ── 触发判断 ────────────────────────────────────────────────
# 显式指令：用户明说了要查
_EXPLICIT = re.compile(
    r"(搜索|搜一下|搜搜|查一下|查查|查查看|帮我查|帮我搜|上网查|百度一下|检索|查一查)",
)
# 实时/客观事实类主题：这类信息模型大概率不知道或已过期
_FACTUAL = re.compile(
    r"(天气|气温|气温多少|下雨|几号|星期几|农历|"
    r"新闻|最新消息|最新进展|发生了什么|"
    r"股价|股票|基金|汇率|金价|油价|比特币|"
    r"多少钱|什么价|价格|报价|涨价|降价|"
    r"比分|比赛结果|赛程|夺冠|排名|榜首|"
    r"上映|票房|首播|更新到第几集|"
    r"快递|物流|航班|火车票|余票|路况|限行)",
)
# 时效词
_TIME = re.compile(r"(今天|明天|昨天|后天|现在|目前|最新|最近|刚刚|近期|今年|本月|这周|本周)")
# 疑问语境：避免把「今天天气不错」这类陈述句也拿去搜。
# 注意不含 怎么/如何——这两个问的是「建议/方式」不是事实，「你说怎么办」全靠它们误触发
_QUESTION = re.compile(r"(吗|呢|？|\?|什么|多少|几号|几时|谁|哪|是否|啥)")
# 问的是羽墨季自己（你今天画画了吗 / 你最近好吗）——这类不需要联网
_SELF_ASK = re.compile(r"(^(你|羽墨季)|你今天|你现在|你最近|你昨天|你明天|你刚才|你过)")
# 求安慰/求建议的闲聊语境：问感受、要主意，不是问外部事实。
# 「今天好累啊你说怎么办」曾命中 时效+疑问 被白白拉去联网吃 3s
_ADVICE = re.compile(
    r"(怎么办|怎么样|怎样|如何是好|咋办|好不好|行不行|行吗|可以吗|好吗"
    r"|对不对|是不是呀|你说嘛|你说呢|陪陪我|哄哄我|安慰"
    r"|吃什么|喝什么|穿什么|玩什么|去哪玩)"
)


def needs_search(text: str) -> bool:
    """判断这句话是否需要联网查。宁可少搜——语音闲聊不该每次都联网。"""
    t = (text or "").strip()
    if len(t) < 4:
        return False
    if _EXPLICIT.search(t):
        return True
    # 问她自己的事，答案在她脑子里，不在网页上
    if _SELF_ASK.search(t):
        return False
    if _FACTUAL.search(t):
        return True
    # 求安慰/求建议（且没带显式搜索指令）：绝不联网
    if _ADVICE.search(t):
        return False
    # 时效词 alone 不够：「今天心情不错」不该触发，得同时是事实性疑问句
    if _TIME.search(t) and _QUESTION.search(t):
        return True
    return False


# ── 天气：走 wttr.in ────────────────────────────────────────
# 通用搜索对「杭州天气」只能给出一堆天气网站链接和笼统摘要，拿不到具体温度。
# wttr.in 免费、无需 Key、支持中文城市名，直接返回结构化实况，准确得多。
_WEATHER_ZH = [
    ("thundery outbreaks in nearby", "附近有雷雨"),
    ("light rain shower", "小阵雨"),
    ("moderate rain shower", "中阵雨"),
    ("torrential rain shower", "暴雨"),
    ("light snow", "小雪"), ("heavy snow", "大雪"), ("blizzard", "暴雪"),
    ("partly cloudy", "多云"), ("overcast", "阴"), ("cloudy", "多云转阴"),
    ("sunny", "晴"), ("clear", "晴"),
    ("patchy rain possible", "可能有零星小雨"),
    ("moderate rain", "中雨"), ("heavy rain", "大雨"), ("light rain", "小雨"),
    ("mist", "薄雾"), ("fog", "雾"), ("haze", "霾"),
    ("thunder", "雷阵雨"), ("drizzle", "毛毛雨"),
]


def _zh_weather(desc: str) -> str:
    d = (desc or "").lower()
    for en, zh in _WEATHER_ZH:
        if en in d:
            return zh
    return desc or "未知"


def extract_city(text: str) -> str:
    """从「今天杭州天气怎么样」里取出城市名；没有明确城市则返回空串。

    匹配范围不局限于「天气」，气温/下雨/多少度 同样算天气问法；
    清理指令词时用全局替换（不加 ^ 锚点），否则「帮我查一下广州」会残留「查一下」。
    """
    m = re.search(
        r"([\u4e00-\u9fa5A-Za-z]{2,8}?)(?:的)?"
        r"(?:今天|明天|后天|现在|最近)?"
        r"(?:天气|气温|下雨|下雪|多少度|冷吗|热吗)", text)
    if not m:
        return ""
    city = re.sub(r"(今天|明天|后天|现在|最近|帮我|查一下|查查|查询|搜索|一下|请问|的)", "", m.group(1))
    return city.strip()


def weather(city: str, timeout: int = 6) -> str:
    """查天气，返回一段中文描述；失败返回空串（由调用方按没查到处理）。"""
    if not city:
        return ""
    try:
        r = requests.get(
            f"https://wttr.in/{urllib.parse.quote(city)}",
            params={"format": "j1"},
            headers={"User-Agent": UA, "Accept-Language": "zh-CN"},
            timeout=timeout,
        )
        r.raise_for_status()
        d = r.json()
        cur = d["current_condition"][0]
        today = d["weather"][0]
        area = d["nearest_area"][0]["areaName"][0]["value"]
        desc = _zh_weather(cur["weatherDesc"][0]["value"])
        return (
            f"{area}实况：{desc}，气温 {cur['temp_C']}℃"
            f"（体感 {cur['FeelsLikeC']}℃），湿度 {cur['humidity']}%。"
            f"今天 {today['mintempC']}~{today['maxtempC']}℃。"
        )
    except Exception as e:
        print(f"[websearch] 天气查询失败: {type(e).__name__}: {e}", flush=True)
        return ""


# ── 汇率：走 open.er-api.com ────────────────────────────────
# 同上：通用搜索查汇率只会给出一堆财经网站入口，拿不到数值。
_CURRENCY = [
    ("美元", "USD"), ("美金", "USD"), ("人民币", "CNY"),
    ("欧元", "EUR"), ("日元", "JPY"), ("港币", "HKD"), ("港元", "HKD"),
    ("英镑", "GBP"), ("韩元", "KRW"), ("澳元", "AUD"), ("加元", "CAD"),
    ("台币", "TWD"), ("新台币", "TWD"), ("新加坡元", "SGD"), ("泰铢", "THB"),
]
_CUR_NAME = {
    "USD": "美元", "CNY": "人民币", "EUR": "欧元", "JPY": "日元",
    "HKD": "港币", "GBP": "英镑", "KRW": "韩元", "AUD": "澳元",
    "CAD": "加元", "TWD": "台币", "SGD": "新加坡元", "THB": "泰铢",
}


def exchange_rate(text: str, timeout: int = 6) -> str:
    """从问句认出货币并查实时汇率；认不出或失败返回空串。

    中文「人民币兑美元」方向有歧义，所以两个方向都报，用户怎么看都不会错。
    """
    low = (text or "").lower()
    codes = []
    for zh, code in _CURRENCY:
        if zh in low and code not in codes:
            codes.append(code)
    if len(codes) == 1 and codes[0] != "CNY":
        codes.append("CNY")          # 只提了一种货币，默认配人民币
    if len(codes) < 2:
        return ""
    src, dst = codes[0], codes[1]
    try:
        r = requests.get(
            f"https://open.er-api.com/v6/latest/{src}", timeout=timeout)
        r.raise_for_status()
        d = r.json()
        if d.get("result") != "success":
            return ""
        rate = d["rates"].get(dst)
        if not rate:
            return ""
        updated = d.get("time_last_update_utc", "")[:16]
        sn, dn = _CUR_NAME.get(src, src), _CUR_NAME.get(dst, dst)
        inv = round(1 / rate, 6)
        return (
            f"实时汇率（更新于 {updated}）："
            f"1 {sn} ≈ {round(rate, 4)} {dn}，"
            f"反过来 1 {dn} ≈ {inv} {sn}。"
        )
    except Exception as e:
        print(f"[websearch] 汇率查询失败: {type(e).__name__}: {e}", flush=True)
        return ""


def _clean(s: str) -> str:
    """去掉 HTML 标签、还原实体、压缩空白。"""
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", "", s)
    s = html_mod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def build_query(text: str) -> str:
    """把自然问句压成搜索关键词。

    语音输入是「今天杭州天气怎么样」，直接拿整句去搜效果很差，
    得去掉指令词和疑问助词，留下「今天杭州天气」这样的核心词。
    """
    q = (text or "").strip()
    q = _EXPLICIT.sub("", q)
    q = re.sub(r"(怎么样|怎样|如何|是什么|什么情况|是多少|多少|吗|呢|吧|啊|"
               r"？|\?|请问|告诉我|你知道|我想问)", "", q)
    q = re.sub(r"\s+", " ", q).strip(" ，,。.、")
    return q or (text or "").strip()


def search(query: str, max_results: int = 5, timeout: int = 8) -> list:
    """返回 [{"title","snippet","url"}]；失败一律返回空列表。"""
    if not query or not query.strip():
        return []
    q = build_query(query)
    try:
        resp = requests.get(
            ENDPOINT,
            params={"q": q, "ensearch": "0"},
            headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"},
            timeout=timeout,
        )
        resp.raise_for_status()
        html = resp.text
    except Exception as e:
        print(f"[websearch] 请求失败: {type(e).__name__}: {e}", flush=True)
        return []

    blocks = re.findall(r'<li class="b_algo".*?</li>', html, re.S)
    out, seen = [], set()
    for b in blocks:
        if len(out) >= max_results:
            break
        # 注意 h2 带属性（class=""），正则必须允许
        m_title = re.search(r"<h2[^>]*>\s*<a[^>]*>(.*?)</a>", b, re.S)
        m_link = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"', b, re.S)
        m_snip = re.search(r"<p[^>]*>(.*?)</p>", b, re.S)
        title = _clean(m_title.group(1)) if m_title else ""
        snippet = _clean(m_snip.group(1)) if m_snip else ""
        url = m_link.group(1) if m_link else ""
        if not (title or snippet):
            continue
        key = title or snippet[:30]
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": title, "snippet": snippet, "url": url})
    print(f"[websearch] {query!r} -> {len(out)} 条", flush=True)
    return out


def format_for_llm(results: list, max_chars: int = 1200) -> str:
    """把结果压成给 LLM 看的紧凑文本，控制长度避免挤占上下文与额度。"""
    if not results:
        return ""
    lines = []
    total = 0
    for i, r in enumerate(results, 1):
        piece = f"[{i}] {r['title']}\n{r['snippet']}"
        if total + len(piece) > max_chars:
            break
        lines.append(piece)
        total += len(piece)
    return "\n".join(lines)
