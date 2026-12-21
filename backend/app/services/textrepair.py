"""修复部分 PDF 因自定义字体编码导致的正文错码。

现象：正文看起来像 `7KRXJKW\x03\x14 \x03,\x03QHHG\x03WR\x03VHDUFK\x03$SSOH...`，
实际是 `THOUGHT 1  I NEED TO SEARCH APPLE...`。这是字体把字符码整体做了偏移，
不是 OCR 错误；把错码直接送去翻译，模型会“一本正经地译出乱码”。

编码映射（从原论文与抽取结果逐字比对得出）：
- 码位 0x03–0x3F → 明文 0x20–0x5C（+0x1D）
- 码位 0x41–0x5D → 明文 0x3E–0x5A（-0x03）

只在高度可疑时才修复：必须有控制字符或极低空格率，解码后空格率和常见英文词
命中数都必须明显上升。代码块、公式、正常英文段落一律原样返回，避免误伤。
"""
from __future__ import annotations

import re

__all__ = ["repair_pdf_text"]

_COMMON = re.compile(
    r"\b(the|and|to|of|is|in|for|we|with|that|this|was|are|as|from|it|on|"
    r"by|at|you|not|or|be|have|has|which|but|they|their|can|will|if)\b", re.I)


def _decode(text: str) -> str:
    out: list[str] = []
    for ch in text:
        o = ord(ch)
        if ch in "|-":          # Markdown 表格分隔符来自解析器，不是字体编码
            out.append(ch)
        elif o == 0x20:
            out.append(ch)
        elif 3 <= o <= 0x3F:
            out.append(chr(o + 0x1D))
        elif 0x41 <= o <= 0x5D:
            out.append(chr(o - 3))
        elif o == 0xAA:
            out.append("\u00ae")
        else:
            out.append(ch)
    return "".join(out)


def repair_pdf_text(text: str | None) -> str:
    """返回修复后的文本；不确定时原样返回。"""
    if not text or len(text) < 25:
        return text or ""
    ctrl = sum(1 for ch in text if ord(ch) < 32 and ch not in "\n\t")
    spaces = text.count(" ")
    if ctrl == 0 and spaces / len(text) > 0.08:
        return text
    fixed = _decode(text)
    if fixed == text or fixed.count(" ") < max(3, spaces * 2):
        return text
    if len(_COMMON.findall(fixed)) < 3:
        return text
    if fixed.count(" ") / len(fixed) <= 0.08:
        return text
    return fixed
