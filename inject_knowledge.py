"""知识注入：当用户话题命中文化背景关键词时，返回注入文本。"""
from knowledge import query_knowledge


def maybe_inject(user_text: str, max_len: int = 250):
    """命中则返回 '【知识补充】...' 字符串，否则返回空串。"""
    if not user_text:
        return ""
    snippets = query_knowledge(user_text)
    if not snippets:
        return ""
    merged = "；".join(snippets)
    if len(merged) > max_len:
        merged = merged[:max_len]
    return "【知识补充】" + merged
