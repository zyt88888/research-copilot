"""本地离线翻译（Helsinki-NLP/opus-mt-en-zh）。

无需任何 API Key，模型随镜像预置（HF_HOME=/opt/hf）；
若未预置则首次使用时从镜像站下载到 DATA_DIR/hf 并缓存。
模型未就绪时返回 None，由调用方降级，不阻塞页面。
"""
from __future__ import annotations

import os
import re
import threading

from ..settings import DATA_DIR
from . import academic_terms

_MODEL = "Helsinki-NLP/opus-mt-en-zh"
_lock = threading.Lock()
_state = {"tried": False, "ok": False, "error": "", "tok": None, "mdl": None}

# 通用 NMT 对 AI 术语常译错，这里做保守的术语修正（只改明确的多词组合，避免误伤）
_TERMS = (
    ("点产品关注", "点积注意力"), ("点产品注意", "点积注意力"),
    ("添加关注", "加性注意力"), ("添加注意", "加性注意力"),
    ("自主关注", "自注意力"), ("自我关注", "自注意力"),
    ("多头关注", "多头注意力"), ("多头注意", "多头注意力"),
    ("注意机制", "注意力机制"), ("关注机制", "注意力机制"),
    ("闪电注意", "FlashAttention"), ("电磁电磁", "FlashAttention"),
    ("自省机制", "自注意力机制"), ("自留机制", "自注意力机制"),
    ("交叉注意", "交叉注意力"),
    ("变压器", "Transformer"), ("平铺", "分块"),
    ("记忆", "内存"),
)


def _fix_terms(text: str) -> str:
    for a, b in _TERMS:
        # "交叉注意" 这类前缀不能在已经是 "交叉注意力" 上再补一个 "力"
        if b.startswith(a) and a.endswith(("注意", "关注")):
            text = re.sub(re.escape(a) + r"(?!力)", b, text)
        else:
            text = text.replace(a, b)
    # 统一修复历史缓存/其它路径里已知的学术名词误译
    return academic_terms.repair_translation(text)


# 退化输出检测：NMT 在「纯人名列表」「无标点长串」上容易陷入重复循环，
# 典型表现是同一个字/片段被重复几十次（如「伊伊伊伊伊…」）。
_REPEAT_CHAR = re.compile(r"(.)\1{5,}")
_REPEAT_NGRAM = re.compile(r"(.{2,4}?)\1{3,}")

# 非自然语言输入：引用编号/页码标记/单字符/纯符号/OCR 碎片。
# NMT 对这类输入会强行"翻译"出毫无意义的乱码（实测 "([1]) 3. 0.00c4 d282c903))24"
# → "([1]) 3.0.00c4 d282 c903)24"、"O - ?" → "- O? - 欧?"），
# 必须在送模型之前拦截——这类内容本来就不该翻译，保留原文才是对的。
_CJK = re.compile(r"[\u4e00-\u9fff]")
_WORD = re.compile(r"[A-Za-z]{2,}")
_CHINESE_STOP = set("，。！？；：、（）《》“”‘’—…·")


def _linguistic_ratio(text: str) -> tuple[float, int]:
    """返回 (可译语言字符占比, 有效词数)。可译 = 中日韩汉字 或 2 字母以上英文单词。"""
    if not text:
        return 0.0, 0
    cjk = len(_CJK.findall(text))
    words = sum(len(w) for w in _WORD.findall(text))
    meaningful = cjk + words
    # 去掉所有空白与常见标点后的"字符总数"作为分母，数字/符号占比高则比例低
    total = len(re.sub(r"[\s\W_]", "", text, flags=re.UNICODE))
    if total == 0:
        return 0.0, 0
    return meaningful / total, len(_WORD.findall(text)) + cjk


def is_untranslatable(text: str) -> bool:
    """判断是否为不该送 NMT 的碎片：几乎无可读字词、数字/符号占绝对多数。"""
    if not text or not text.strip():
        return True
    ratio, units = _linguistic_ratio(text)
    # 没有任何可读词，或可读内容占比不到 35%（如 "([1]) 3. 0.00c4 d282c903))24"）
    if units == 0 or ratio < 0.35:
        return True
    return False


def is_degenerate(source: str, output: str) -> bool:
    """判断译文是否为垃圾输出：重复循环、长度异常，或"数字/符号碎片被翻译成中文"。"""
    if not output.strip():
        return False
    if _REPEAT_CHAR.search(output) or _REPEAT_NGRAM.search(output):
        return True
    # 中文译文通常明显短于英文原文，长度暴涨说明模型跑飞了
    if len(output) > max(80, len(source) * 3):
        return True
    # 输出侧同样拦截：译文里若几乎全是数字/符号，或可读语言占比过低，
    # 说明模型只是在复述输入片段（如 "() 1. § p181004805) 5)"），不是译文。
    # 注意阈值比输入侧宽松，避免误杀含数字的正常学术句（如 "[12] 方法被提出"）。
    ratio, units = _linguistic_ratio(output)
    if units == 0 or ratio < 0.25:
        return True
    # 正常输入却只译出 1 个可读字/词（如 "- O? - 欧?"），也是跑飞
    src_ratio, src_units = _linguistic_ratio(source)
    if src_units >= 3 and units <= 1:
        return True
    return False


def looks_like_name_list(text: str) -> bool:
    """人名列表 / 参考文献列表：短片段极多、几乎没有完整句子。

    这类输入逐段翻译只会编造并不存在的音译人名（比不译更有误导性），
    因此直接跳过，页面保留英文原文。
    """
    parts = [p for p in re.split(r"[,;]\s*", text or "") if p.strip()]
    if len(parts) < 12:
        return False
    short = sum(1 for p in parts if len(p.split()) <= 4)
    return short / len(parts) >= 0.8


def _generate(tok, mdl, texts: list[str], penalty: float, no_repeat: int) -> list[str]:
    import torch
    enc = tok(texts, return_tensors="pt", padding=True, truncation=True, max_length=512)
    max_new = min(512, max(48, int(max(len(t) for t in texts) * 2)))
    with torch.no_grad():
        ids = mdl.generate(**enc, max_new_tokens=max_new, num_beams=1,
                           repetition_penalty=penalty,
                           no_repeat_ngram_size=no_repeat)
    return tok.batch_decode(ids, skip_special_tokens=True)


def _translate_segments(tok, mdl, src: str) -> str:
    """把长串按标点切成短段分别翻译，绕开列表型输入的重复退化。"""
    parts = [p.strip() for p in re.split(r"[,;.]\s*", src) if p.strip()][:24]
    if len(parts) < 2:
        return ""
    outs = _generate(tok, mdl, [p[:300] for p in parts], 1.4, 3)
    return "，".join(s.strip() for s in outs if s.strip())


def _translate_whole(tok, mdl, src: str) -> str:
    """整句翻译：退化时加强 penalty 重试一次，仍退化则返回空串。

    返回空串表示「这条路走不通」，调用方应退回分段翻译。
    """
    out = _generate(tok, mdl, [src], 1.25, 3)[0].strip()
    if is_degenerate(src, out):
        out = _generate(tok, mdl, [src], 1.6, 2)[0].strip()
        if is_degenerate(src, out):
            return ""
    return out


def _apply_canonical_terms(text: str, src: str) -> str:
    """把译文里**没被翻译的英文术语**换成规范中文译法。

    整句翻译时模型可能原样保留 "self-attention"；译法表里有对应的中文
    （自注意力）时用它替上，译文才是中文读者能用的。
    规范译法本身就是英文的（Transformer/BERT 这类专名）则保持原样。
    """
    if not text:
        return text
    out = text
    for kind, raw in academic_terms.split_segments(src):
        if kind != "term":
            continue
        canon = academic_terms.canonical_text(raw)
        if not canon or not re.search(r"[一-鿿]", canon):
            continue          # 规范译法是英文专名：保持原样，不做替换
        # 只替换「原样保留了英文术语」的情况；若模型已译出中文术语，
        # 这里匹配不到（英文原词不在译文里），自然跳过。
        out = re.sub(re.escape(raw), canon, out, flags=re.I)
    return out


def _translate_with_terms(tok, mdl, src: str) -> str:
    """术语分段翻译：学术名词用规范译法，只把连接性散文送 NMT。

    这比「占位符 → NMT → 还原」更稳：NMT 根本看不到 self-attention /
    Transformer / BERT 这些词，也就没有机会把它们译成「自己注意 / 变形器」。
    散文段独立翻译后按原顺序拼回；单段退化时保留原文，不产生乱码。
    """
    segments = academic_terms.split_segments(src)
    prose_idx = [i for i, (kind, text) in enumerate(segments)
                 if kind == "prose" and text.strip() and not is_untranslatable(text)]
    if not prose_idx:
        return academic_terms.render_fragment(src)
    texts = [segments[i][1][:600] for i in prose_idx]
    raw = _generate(tok, mdl, texts, 1.25, 3)
    translated: dict[int, str] = {}
    for i, source, out in zip(prose_idx, texts, raw):
        out = out.strip()
        if is_degenerate(source, out):
            retry = _generate(tok, mdl, [source], 1.6, 2)[0].strip()
            out = "" if is_degenerate(source, retry) else retry
        translated[i] = out
    # 分段翻译最大的坑：**同一句译文被拼进多个片段**。
    # 模型面对 "The "、" improves performance." 这种被术语切碎的短片段时，
    # 常常把整句都吐出来；两段各来一遍，拼起来就成了
    # 「…机制提升了性能。该点积注意力机制提升了性能。」这种复读文本——
    # 用户看到的是一句重复的译文，比不翻译还糟。
    #
    # 修法：出现重复译文时只保留一次，放在**第一个**片段的位置上，
    # 其余重复项丢弃（保留原文碎片也不拼接）。为什么保留第一个而不是
    # 保留最长的：分段是按术语切出来的，第一个散文段通常是句子的开头，
    # 模型对它的输出最可能是完整句；换成"最长的"会打乱语序。
    seen_outputs: set[str] = set()
    dropped_echo: set[int] = set()
    for i in prose_idx:
        out = translated.get(i)
        if not out:
            continue
        if out in seen_outputs:
            translated[i] = ""
            dropped_echo.add(i)
        else:
            seen_outputs.add(out)
    pieces: list[str] = []
    for i, (kind, text) in enumerate(segments):
        if kind == "term":
            pieces.append(academic_terms.canonical_text(text))
        elif i in translated and translated[i]:
            pieces.append(translated[i])
        elif i in dropped_echo:
            # 复读片段：译文已在前一段出现过，原文碎片也不能再拼上去，
            # 否则会变成「译文。transformers.」这种半中半英的拼接。
            continue
        else:
            # 纯标点/空格/无法翻译的碎片：原样保留，绝不编造
            pieces.append(text)
    result = "".join(pieces)
    # 英文术语与中文之间补空格，避免 "自注意力机制" 前后粘连
    result = re.sub(r"(?<=[一-龥])(?=[A-Za-z])", " ", result)
    result = re.sub(r"(?<=[A-Za-z])(?=[一-龥])", " ", result)
    return re.sub(r"\s{2,}", " ", result).strip()


def _translate_prose(tok, mdl, src: str) -> str:
    """人名/文献列表型段落：只翻译列表之前的完整句子，丢弃姓名片段。

    这样「写这本书离不开以下同事的帮助，张三，李四…」仍能给出正文译文，
    又不会编造并不存在的音译人名。
    """
    # 冒号后的内容通常是名单：模型会在那里提前结束，产出半截译文，先截掉
    head = re.split(r"[:：]", src, maxsplit=1)[0]
    parts = [p for p in re.split(r"[,;]\s*", head) if p.strip()]
    # 找到列表起点：从这里开始连续出现短片段（人名/文献条目）；至少保留首段
    cut = len(parts)
    for i in range(1, len(parts)):
        tail = parts[i:]
        if len(tail) >= 5 and sum(
                1 for p in tail if len(p.split()) <= 4) / len(tail) >= 0.8:
            cut = i
            break
    prose = ", ".join(parts[:cut]).strip(" ,;")
    if len(prose.split()) < 5:
        return ""
    out = _generate(tok, mdl, [prose[:400]], 1.25, 3)[0].strip()
    out = re.sub(r"[，,、；;：:]+$", "", out)
    return "" if is_degenerate(prose, out) else out


def _ensure_model():
    if _state["tried"]:
        return _state["ok"]
    with _lock:
        if _state["tried"]:
            return _state["ok"]
        _state["tried"] = True
        # 国内直连 huggingface.co 会超时，默认走镜像站
        os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
        os.environ.setdefault("HF_HOME", os.path.join(str(DATA_DIR), "hf"))
        try:
            from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
            _state["tok"] = AutoTokenizer.from_pretrained(_MODEL)
            mdl = AutoModelForSeq2SeqLM.from_pretrained(_MODEL)
            mdl.eval()
            _state["mdl"] = mdl
            _state["ok"] = True
        except Exception as exc:  # 下载/加载失败不抛出，交给调用方降级
            _state["error"] = str(exc)[:300]
            _state["ok"] = False
    return _state["ok"]


def ready() -> bool:
    return _state["ok"]


def warmup() -> dict:
    _ensure_model()
    return {"ok": _state["ok"], "error": _state["error"]}


def translate(texts: list[str], batch_size: int = 8) -> list[str] | None:
    """把英文段落批量译成中文；模型不可用时返回 None。

    输出做退化检测：重复循环先用更强的重复惩罚重译，
    仍失败则按标点分段翻译，最终仍为垃圾时返回空串（调用方不落库）。
    """
    if not _ensure_model():
        return None

    tok, mdl = _state["tok"], _state["mdl"]
    out: list[str] = []
    try:
        for i in range(0, len(texts), batch_size):
            group = texts[i:i + batch_size]
            results = [""] * len(group)
            # 第一道防线：数字/符号碎片等本来就不该翻译，直接跳过，
            # 避免 NMT 编造出 "- O? - 欧?" 这类乱码冒充译文。
            namey = [j for j, t in enumerate(group)
                     if looks_like_name_list(t) or is_untranslatable(t)]
            usable = [j for j, t in enumerate(group) if j not in namey]
            for j in namey:
                # 列表型段落只翻其中的完整句子，不编造人名
                results[j] = _fix_terms(_translate_prose(tok, mdl, group[j]))
            # 含学术术语的文本：先试**整句翻译**。
            #
            # 为什么不是直接分段：分段会把句子按术语切开，模型每段只看到
            # 半句话，常常把整句吐出来或漏译，拼接后语序错乱
            # （实测 "…机制提升了性能。该点积注意力机制提升了性能。"）。
            # 整句翻译的语序天然正确，术语问题由 _fix_terms 与
            # _apply_canonical_terms 事后修正即可。
            # 整句退化时才退回分段翻译（那里有规范译法兜底）。
            termy = [j for j in usable if academic_terms.contains_term(group[j])]
            for j in termy:
                src = group[j][:1200]
                whole = _translate_whole(tok, mdl, src)
                if whole:
                    results[j] = _fix_terms(_apply_canonical_terms(whole, src))
                else:
                    results[j] = _fix_terms(_translate_with_terms(tok, mdl, src))
            usable = [j for j in usable if j not in termy]
            if not usable:
                out.extend(results)
                continue
            batch = [group[j][:1200] or " " for j in usable]
            raw = _generate(tok, mdl, batch, 1.25, 3)
            for j, src, s in zip(usable, batch, raw):
                s = _fix_terms(s.strip())
                if is_degenerate(src, s):
                    # 加重重复惩罚重试一次
                    s = _fix_terms(_generate(tok, mdl, [src], 1.6, 2)[0].strip())
                if is_degenerate(src, s):
                    # 仍退化：按标点切段翻译
                    s = _fix_terms(_translate_segments(tok, mdl, src))
                results[j] = "" if is_degenerate(src, s) else s
            out.extend(results)
    except Exception as exc:
        _state["error"] = str(exc)[:300]
        return None
    return out
