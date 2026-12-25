"""翻译链路的两个底层缺陷回归测试。

两个都不是"翻译不准"，而是**结构性错误**，用户直接可见：

1. **术语正则缺词边界**：缩写型术语（RAG/CNN/ViT…）会命中单词内部，
   于是 "paragraph" 里的 "rag"、"storage" 里的 "rag" 被当成术语切出来，
   原文从中间被劈开 → 译文语序错乱、出现半中半英的怪句子。
   这在真实论文里极常见（paragraph / storage / fragment 都含 "rag"）。

2. **含术语的句子被拆碎翻译**：分段翻译让模型每段只看到半句，
   模型常把整句吐出来，拼接后变成复读文本
   （「…机制提升了性能。该点积注意力机制提升了性能。」）。
   现在改为**整句翻译优先**，术语问题事后修正。

跑法：pytest backend/tests/test_nmt_term_boundaries.py
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import academic_terms, nmt      # noqa: E402


class TestTermWordBoundary:
    """术语必须按整词匹配，不能命中单词内部。"""

    @pytest.mark.parametrize("text,forbidden", [
        ("This is a test paragraph for retry logic.", "rag"),
        ("Storage of fragments in a paragraph.", "rag"),
        ("The fragment boundary is important.", "rag"),
    ])
    def test_no_substring_match(self, text, forbidden):
        segs = academic_terms.split_segments(text)
        terms = [t for k, t in segs if k == "term"]
        assert forbidden not in [t.lower() for t in terms], \
            f"「{forbidden}」被从单词内部误切出来：{segs}"
        # 关键：原文必须能原样拼回（分段不能破坏原文）
        assert "".join(t for _, t in segs) == text

    def test_real_terms_still_detected(self):
        text = "We use self-attention, multi-head attention and RAG with CNN."
        segs = academic_terms.split_segments(text)
        terms = [t.lower() for k, t in segs if k == "term"]
        assert "self-attention" in terms
        assert "multi-head attention" in terms
        assert "rag" in terms
        assert "cnn" in terms

    def test_paragraph_intact(self):
        """最典型的受害词：paragraph 必须完整保留。"""
        text = "We split each paragraph into chunks."
        segs = academic_terms.split_segments(text)
        assert [k for k, _ in segs] == ["prose"]
        assert segs[0][1] == text


class TestWholeSentenceFirst:
    """含术语的句子优先整句翻译，不拆碎。"""

    def _patch_model(self, monkeypatch):
        monkeypatch.setattr(nmt, "_state", {"tried": True, "ok": True,
                                            "error": "", "tok": object(),
                                            "mdl": object()})

    def test_whole_sentence_not_duplicated(self, monkeypatch):
        self._patch_model(monkeypatch)

        def fake_generate(tok, mdl, texts, penalty, no_repeat):
            # 模型对任何输入都回一句完整的译文
            return ["该点积注意力机制提升了性能。" for _ in texts]

        monkeypatch.setattr(nmt, "_generate", fake_generate)
        out = nmt.translate(["The dot-product attention improves performance."])
        assert out == ["该点积注意力机制提升了性能。"], \
            f"整句译文被重复拼接：{out}"

    def test_no_half_chinese_half_english(self, monkeypatch):
        self._patch_model(monkeypatch)

        def fake_generate(tok, mdl, texts, penalty, no_repeat):
            return ["译文。" for _ in texts]

        monkeypatch.setattr(nmt, "_generate", fake_generate)
        out = nmt.translate(["We propose a new attention mechanism for transformers."])
        assert out == ["译文。"], f"出现了半中半英的拼接：{out}"

    def test_english_term_replaced_by_canonical(self, monkeypatch):
        """模型原样保留英文术语时，用规范中文译法替换。"""
        self._patch_model(monkeypatch)

        def fake_generate(tok, mdl, texts, penalty, no_repeat):
            return ["我们使用了 self-attention 机制。" for _ in texts]

        monkeypatch.setattr(nmt, "_generate", fake_generate)
        out = nmt.translate(["We use self-attention in the model."])
        assert "self-attention" not in out[0], f"英文术语未被替换：{out}"
        assert "自注意力" in out[0]
