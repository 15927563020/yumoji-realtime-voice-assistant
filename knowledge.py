"""知识库：根据话题关键词返回文化背景知识片段。

优先读取项目内 knowledge/ 目录下的 .txt/.md 文件，并对文件内容做
「关键词片段检索」——用户提到山海经中的神兽/地名/篇名时，自动抽取
最相关的原文+译文片段返回；
若目录不存在或为空，则回退到内置的五个经典主题短摘要，保证开箱即用。

检索策略（避免误命中）：
- 关键词用 2~4 字 n-gram 滑动切分；
- 仅保留「在语料中出现且较稀有（出现次数 <= RARE）」的关键词，过滤掉
  「州/阳/山/水」这类高频泛字造成的误触发；
- 片段级再过滤掉页脚「章节链接串」等导航噪声。
"""
import os
import re

_CORPUS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge")

# 片段切分缓存： (name, len) -> [fragments]
_FRAG_CACHE = {}
# 全局词频缓存（按语料长度）
_FREQ_CACHE = {}

# 出现次数 <= 此值视为「有区分度的词」，参与检索；高于此值视为泛词丢弃。
# 取值需同时覆盖真实主题词（夸父=20、南山经=16、西王母=12）并高于泛词
# 2-gram（南山/西山/太阳… 在 11 万字里远高于此）。单字与 0 频词本就不参与。
RARE = 30

_BUILTIN = {
    "山海经": "《山海经》是中国先秦重要古籍，含丰富神话与地理志怪，如精卫填海、夸父逐日、大禹治水。",
    "唐诗宋词": "唐诗宋词是中国古典诗歌巅峰：李白豪放、杜甫沉郁、苏轼旷达、李清照婉约。",
    "四书五经": "四书五经为儒家核心典籍：四书《大学》《中庸》《论语》《孟子》，五经《诗》《书》《礼》《易》《春秋》。",
    "中华五千年": "中华五千年文明自黄帝部落、夏商周、秦汉唐宋明清延续至今，是世界上唯一未中断的文明。",
    "道家经典": "道家经典以《道德经》《庄子》为代表，主张道法自然、清静无为、上善若水。",
}

# 用户话题关键词 -> 内置主题键
_TOPIC_KEYS = {
    "神话": "山海经", "山海经": "山海经",
    "唐诗": "唐诗宋词", "宋词": "唐诗宋词", "诗词": "唐诗宋词", "古诗": "唐诗宋词", "诗": "唐诗宋词",
    "论语": "四书五经", "四书五经": "四书五经", "儒家": "四书五经", "孟子": "四书五经",
    "历史": "中华五千年", "五千年": "中华五千年", "朝代": "中华五千年",
    "道家": "道家经典", "道德经": "道家经典", "庄子": "道家经典", "老子": "道家经典",
}

_STOP = set(
    "的 了 吗 呢 啊 吧 是 在 我 你 他 她 它 们 这 那 有 和 与 及 也 都 就 还 很 不 没 "
    "一个 什么 怎么 为什么 如何 可以 想 听 讲 说 给 对 关于 一下 个 些 这个 那个 "
    "天气 样子 看 听 讲 啥 哪 哪里 那儿 这儿".split()
)

# 片段级噪声（残留的导航/页脚/广告文本，命中即丢弃该片段）
_FRAG_NOISE = ["好文推荐", "下一篇", "上一篇", "推荐阅读", "相关推荐", "复制链接",
               "发表评论", "人工审核", "昵称", "提交评论", "点赞", "打赏", "热门"]


def _extract_keywords(text: str):
    """中文串按 2~4 字滑动窗口切成 n-gram；英文/数字取 >=2 字。"""
    toks = re.findall(r'[\u4e00-\u9fff]+|[A-Za-z0-9]+', text)
    kws = set()
    for t in toks:
        if re.match(r'[A-Za-z0-9]+$', t):
            if len(t) >= 2:
                kws.add(t)
            continue
        n = len(t)
        if n == 1:
            continue
        for L in range(2, min(n, 4) + 1):
            for i in range(n - L + 1):
                kws.add(t[i:i + L])
    return [k for k in kws if k not in _STOP]


def _build_freq(corpus: str):
    freq = {}
    for m in re.finditer(r'[\u4e00-\u9fff]+', corpus):
        s = m.group()
        n = len(s)
        for L in range(2, min(n, 4) + 1):
            for i in range(n - L + 1):
                g = s[i:i + L]
                freq[g] = freq.get(g, 0) + 1
    return freq


def _get_freq(corpus: str):
    key = len(corpus)
    if key not in _FREQ_CACHE:
        _FREQ_CACHE[key] = _build_freq(corpus)
    return _FREQ_CACHE[key]


_FILE_CACHE = {}  # 文件名 -> (mtime, size, content)；按文件元数据缓存，避免每轮重读磁盘


def _load_files():
    data = {}
    if os.path.isdir(_CORPUS_DIR):
        for fn in os.listdir(_CORPUS_DIR):
            if fn.lower().endswith((".txt", ".md")):
                try:
                    fp = os.path.join(_CORPUS_DIR, fn)
                    st = os.stat(fp)
                    cached = _FILE_CACHE.get(fn)
                    if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
                        data[fn] = cached[2]
                    else:
                        with open(fp, encoding="utf-8") as f:
                            content = f.read()
                        _FILE_CACHE[fn] = (st.st_mtime, st.st_size, content)
                        data[fn] = content
                except Exception:
                    pass
    return data


def _split_fragments(text: str, maxlen: int = 220):
    parts = re.split(r'(?<=[。！？\n])', text)
    frags, buf = [], ""
    for s in parts:
        s = s.strip()
        if not s:
            continue
        if len(buf) + len(s) <= maxlen:
            buf += s
        else:
            if buf:
                frags.append(buf)
            buf = s
    if buf:
        frags.append(buf)
    return frags


def _get_fragments(name: str, content: str):
    key = (name, len(content))
    if key not in _FRAG_CACHE:
        _FRAG_CACHE[key] = _split_fragments(content)
    return _FRAG_CACHE[key]


def _is_nav_fragment(f: str):
    """片段里出现 >=3 处『卷X 山/海经』模式 -> 判定为页脚章节链接串。"""
    return len(re.findall(r'卷[一二三四五六七八九十]+[\s·]*(山|海)经', f)) >= 3


def _search(frags: list, keywords, k: int = 2):
    if not keywords or not frags:
        return []
    frags = [f for f in frags if not any(n in f for n in _FRAG_NOISE)]
    frags = [f for f in frags if not _is_nav_fragment(f)]
    scored = []
    for f in frags:
        score = 0
        for kw in keywords:
            c = f.count(kw)
            if c:
                score += c * (3 if len(kw) >= 3 else 1)
        if score > 0:
            scored.append((score, f))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [f for _, f in scored[:k]]


def query_knowledge(text: str):
    """返回与 text 相关的知识片段列表（去重，按相关度靠前）。"""
    files = _load_files()
    hits = []

    # 1) 内置主题摘要（概览）
    for kw, key in _TOPIC_KEYS.items():
        if kw in text and key in _BUILTIN and _BUILTIN[key] not in hits:
            hits.append(_BUILTIN[key])

    # 2) 知识文件全文片段检索
    corpus = "\n".join(files.values())
    if corpus:
        freq = _get_freq(corpus)
        # 仅保留在语料中出现且较稀有的关键词，避免高频泛字误触发
        keywords = [k for k in _extract_keywords(text)
                    if 0 < freq.get(k, 0) <= RARE]
        # 相关性门槛：至少命中一个 ≥3 字词，或命中 ≥2 个不同关键词。
        # 否则日常口语偶然撞上的单个双字词（如「说话」在山海经语料里只出现 1 次）
        # 会误触发整段无关知识注入，既污染回复又破坏 KV 缓存导致首包变慢。
        if any(len(k) >= 3 for k in keywords) or len(keywords) >= 2:
            for name, content in files.items():
                frags = _get_fragments(name, content)
                for f in _search(frags, keywords, k=2):
                    if f not in hits:
                        hits.append(f)

    return hits
