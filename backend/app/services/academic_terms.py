"""学术术语/专有名词保护与修复。

离线 NMT（opus-mt-en-zh）对 AI 论文里的专有名词非常不可靠：
实测 self-attention → "自 己" / "自己注意"、Transformer → "变形器"、
BERT → "企业、环境和环境专家小组"、Understanding Deep Learning → "了解深学习"。
这些不是风格问题，而是事实性错误：读者会误以为论文在讲别的实体。

策略：
1. 翻译前把已知学术术语/书名/模型名替换为占位符，占位符恢复为**规范中文**或
   原英文实体，绝不交给 NMT 自由发挥；
2. 翻译后对历史缓存/其它路径产生的已知误译做保守修复；
3. 已经是中文、或明显是目录/条目片段的文本不送 NMT，避免把中文句子译丢。
"""
from __future__ import annotations

import re

# 顺序很重要：长词优先，避免 "attention" 先命中而破坏 "self-attention"。
# canonical=None 表示保留英文原文（模型/论文名/作者名等专有名词）。
_TERM_DEFS: list[tuple[str, str | None]] = [
    (r"scaled\s+dot[-\s]?product\s+attention", "缩放点积注意力"),
    (r"multi[-\s]?head\s+attention", "多头注意力"),
    (r"self[-\s]?attention", "自注意力"),
    (r"cross[-\s]?attention", "交叉注意力"),
    (r"dot[-\s]?product\s+attention", "点积注意力"),
    (r"additive\s+attention", "加性注意力"),
    (r"FlashAttention", None),
    (r"Understanding\s+Deep\s+Learning", None),
    (r"Attention\s+Is\s+All\s+You\s+Need", None),
    (r"BERT", None),
    (r"GPT(?:-\d+)?", None),
    (r"Transformers?", None),
    (r"RAG", None),
    (r"PageRank", None),
    (r"MinHash", None),
    (r"LLMs?", None),
    (r"ViT", None),
    (r"CLIP", None),
    (r"ResNet", None),
    (r"CNN", None),
    (r"RNN", None),
]
# 术语正则必须带**词边界**。
#
# 没有 \b 时的真实后果：缩写型术语（RAG、CNN、ViT…）会命中单词内部，
# 于是 "paragraph" 里的 "rag"、"storage" 里的 "rag"、"fragment" 里的
# "rag" 全被当成术语切出来——原文被从中间劈开，译文必然语序错乱。
# 实测 "This is a test paragraph for retry logic." 被切成
# ['This is a test pa', 'rag', 'raph for retry logic.']，译文直接变成乱码。
#
# \b 只在词边界处生效，能挡住词内匹配；但对含空格/连字符的复合术语
# （"self-attention"、"multi head attention"）两侧的 \b 同样正确，
# 因为连字符与空格本身就是非单词字符。
_TERM_RE = re.compile(
    r"\b(?:" + "|".join(f"(?:{p})" for p, _ in _TERM_DEFS) + r")\b", re.I)
TERM_RE = _TERM_RE  # 供 nmt.py 做分段翻译
_CANON = [(re.compile(r"\b(?:" + p + r")\b", re.I), c) for p, c in _TERM_DEFS]
# 已知错误译法 → 规范中文。只在命中明确模式时替换，避免误伤普通中文。
_BAD_ZH: list[tuple[re.Pattern, str]] = [
    (re.compile(r"自\s*己\s*注\s*意\s*力?"), "自注意力"),
    (re.compile(r"自\s*我\s*注\s*意\s*力?"), "自注意力"),
    (re.compile(r"自\s*主\s*关\s*注"), "自注意力"),
    (re.compile(r"自\s*留\s*机\s*制"), "自注意力机制"),
    (re.compile(r"自\s*省\s*机\s*制"), "自注意力机制"),
    (re.compile(r"交\s*叉\s*注\s*意\s*力?"), "交叉注意力"),
    (re.compile(r"多\s*头\s*(?:目\s*)?关\s*注"), "多头注意力"),
    (re.compile(r"点\s*产\s*品\s*注\s*意\s*力?"), "点积注意力"),
    (re.compile(r"变\s*形\s*器|变\s*压\s*器|变\s*换\s*器"), "Transformer"),
]

_CJK = re.compile(r"[\u4e00-\u9fff]")


def canonical(match: re.Match) -> str:
    """返回该术语的规范译法；专有名词返回原英文。"""
    return canonical_text(match.group(0))


def canonical_text(raw: str) -> str:
    for pattern, repl in _CANON:
        if pattern.fullmatch(raw):
            return repl if repl is not None else raw
    return raw


def contains_term(text: str) -> bool:
    return bool(text and _TERM_RE.search(text))


def cjk_ratio(text: str) -> float:
    """汉字占非空白字符的比例，用于判断是否已经是中文文本。"""
    if not text:
        return 0.0
    visible = re.sub(r"\s", "", text)
    if not visible:
        return 0.0
    return len(_CJK.findall(visible)) / len(visible)


def looks_like_outline_fragment(text: str) -> bool:
    """目录/条目/半句话片段：NMT 在这类输入上会编造，必须绕开。"""
    if not text:
        return False
    t = text.strip()
    if len(t) > 160:
        return False
    # 目录点线、冒号分段、结尾是系动词/介词，都是典型半截条目
    if re.search(r"\.{3,}|…{2,}", t):
        return True
    if re.search(r"\s[:：]\s", t) and len(t.split()) <= 24:
        return True
    if re.search(r"\b(?:is|are|of|to|and|the|in|for)\s*$", t, re.I):
        return True
    return False


def render_fragment(text: str) -> str:
    """对术语密集的短片段做确定性替换，不调用 NMT。"""
    out = _TERM_RE.sub(lambda m: canonical(m), text)
    out = re.sub(r"\.{3,}", "……", out)
    out = re.sub(r"\s*[:：]\s*", "：", out)
    # 标题/条目结尾的系动词是 NMT 最容易胡翻的部分；规范译法本身已完整，直接删掉
    out = re.sub(r"\b(?:is|are)\s*$", "", out, flags=re.I)
    # 中英文之间补空格，避免 "Deep Learning……：自注意力" 被排成一团
    out = re.sub(r"(?<=[一-龥])(?=[A-Za-z])", " ", out)
    out = re.sub(r"(?<=[A-Za-z])(?=[一-龥])", " ", out)
    return re.sub(r"\s{2,}", " ", out).strip()


def repair_translation(text: str) -> str:
    """修复已知误译（用于 NMT 输出与历史缓存的读时清洗）。"""
    if not text:
        return text
    out = text
    for pattern, repl in _BAD_ZH:
        out = pattern.sub(repl, out)
    return out


def has_bad_term(text: str) -> bool:
    return bool(text) and any(p.search(text) for p, _ in _BAD_ZH)


def split_segments(text: str) -> list[tuple[str, str]]:
    """把文本切成 (term|prose, 原文) 段；term 段用规范译法，不送 NMT。"""
    parts: list[tuple[str, str]] = []
    last = 0
    for m in _TERM_RE.finditer(text):
        if m.start() > last:
            parts.append(("prose", text[last:m.start()]))
        parts.append(("term", m.group(0)))
        last = m.end()
    if last < len(text):
        parts.append(("prose", text[last:]))
    return parts or [("prose", text)]
