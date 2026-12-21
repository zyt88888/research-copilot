"""模块五 / 六：领域综述生成、Graphviz/Matplotlib 图、学术英译入口。

全部使用临时 DB 与假的 LLM 函数，不访问外网。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.services import copilot, llm, store, survey, translate  # noqa: E402


# 当前用例的测试用户 id（由 lib 夹具建好）
UID = ""


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    """临时库 + 一个真实用户；缓存按 uid 分槽，用 forget_user 清。"""
    from conftest import new_user

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    global UID
    UID = new_user(account="module56@test.local")["id"]
    store.reset_list_cache()
    store.forget_user(UID)
    store.bump_graph_version(UID)
    monkeypatch.setattr(llm, "is_available", lambda: False)
    return data


def add_paper(pid: str, title: str, abstract: str, year: int,
              chunks: list[tuple[str, str, str]] | None = None,
              refs: list[dict] | None = None) -> None:
    """直接写库造数据（绕过 ingest），所有行都带当前用户的 user_id。"""
    db.execute(
        "INSERT OR REPLACE INTO papers(id,user_id,title,authors,year,abstract,arxiv_id,"
        "filename,path,num_pages,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (pid, UID, title, json.dumps(["Alice Smith"]), year, abstract, None, "", "", 3,
         "2026-01-01T00:00:00+00:00"))
    for i, (section, kind, text) in enumerate(chunks or []):
        db.execute(
            "INSERT OR REPLACE INTO chunks(id,paper_id,user_id,page,bbox,section,level,kind,"
            "text,seq) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"{pid}:c{i}", pid, UID, 1 + i // 3, "[0,0,0,0]", section, 0, kind, text, i))
    for r in refs or []:
        db.execute(
            "INSERT INTO refs(user_id,paper_id,raw,title,arxiv_id,year) VALUES(?,?,?,?,?,?)",
            (UID, pid, r.get("raw") or r.get("title"), r.get("title"),
             r.get("arxiv_id"), r.get("year")))
    store.bump_graph_version(UID)


def seed(lib) -> list[str]:
    add_paper(
        "p1", "Attention Is All You Need",
        "We propose the Transformer, a model based entirely on attention mechanisms.",
        2017,
        chunks=[("Front", "paragraph",
                 "Google Research, Mountain View, CA, USA"),
                ("Introduction", "paragraph",
                 "The Transformer replaces recurrence with self-attention."),
                ("Limitations", "paragraph",
                 "Future work should extend the Transformer to long documents and "
                 "multimodal inputs, which remains open for efficient attention design.")],
    )
    add_paper(
        "p2", "Efficient Transformers for Long Documents",
        "We study sparse attention and retrieval for long document transformers.",
        2023,
        chunks=[("Method", "paragraph",
                 "We combine sparse attention with dense retrieval for long documents.")],
        refs=[{"raw": "Vaswani et al. Attention Is All You Need. NeurIPS 2017.",
               "title": "Attention Is All You Need", "year": 2017}],
    )
    add_paper(
        "p3", "Retrieval Augmented Generation for Science",
        "A retrieval augmented generation system for scientific question answering.",
        2024,
    )
    return ["p1", "p2", "p3"]


def test_survey_offline_uses_real_metadata_only(lib):
    ids = seed(lib)
    out = survey.generate(UID, topic=None, paper_ids=ids)
    assert out["mode"] == "offline"
    md = out["markdown"]
    assert "## 参考文献" in md
    assert "Attention Is All You Need" in md
    assert "[P1]" in md
    # 只允许出现库内编号，且参考文献条目数与论文数一致
    assert out["stats"]["papers"] == 3
    assert len(out["citations"]) == 3
    assert "[P9]" not in md
    # 开放问题来自真实 Future Work 句子
    assert "long documents" in md.lower() or "开放问题" in md


def test_survey_llm_drops_invalid_citations(lib, monkeypatch):
    ids = seed(lib)
    monkeypatch.setattr(llm, "is_available", lambda: True)
    monkeypatch.setattr(
        llm, "chat",
        lambda *a, **k: ("Transformer 已成为主流 [P1]，长文档效率仍是开放问题 [P9]。\n\n"
                         "## 参考文献\n- Fake, 2020. A Fabricated Reference."))
    out = survey.generate(UID, topic="长文档建模", paper_ids=ids)
    assert out["mode"] == "llm"
    assert "[P1]" in out["markdown"]
    assert "[P9]" not in out["markdown"]
    assert "Fabricated Reference" not in out["markdown"]
    assert out["dropped_citations"] == 1
    assert "Attention Is All You Need" in out["markdown"]  # 自动附真实参考文献


def test_diagram_graphviz_and_matplotlib_offline(lib):
    dot = copilot.diagram("长文档检索增强", "graphviz")
    assert dot["kind"] == "graphviz" and dot["mode"] == "offline"
    assert dot["code"].startswith("digraph")
    assert "->" in dot["code"]

    py = copilot.diagram("长文档检索增强", "matplotlib")
    assert py["kind"] == "matplotlib" and py["mode"] == "offline"
    assert "import matplotlib" in py["code"]
    assert "pipeline.png" in py["code"]
    assert "FancyBboxPatch" in py["code"]


def test_affiliations_and_figure_listing(lib):
    seed(lib)
    db.execute("INSERT OR REPLACE INTO chunks(id,paper_id,user_id,page,bbox,section,level,kind,"
               "text,seq) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("p1:fig1", "p1", UID, 2, "[10,10,300,200]", "Results", 0,
                "figure", "Figure 1: Sparse attention pattern.", 99))
    store.bump_graph_version(UID)
    aff = store.affiliations_of(UID, "p1")
    assert any("Google Research" in a for a in aff)
    from app.api import papers
    figs = papers.list_figures("p1", user={"id": UID})
    assert figs["total"] == 1
    assert figs["figures"][0]["n"] == 1
    assert "Sparse attention" in figs["figures"][0]["caption"]


def test_export_markdown_and_html_with_cached_translation(lib):
    seed(lib)
    db.execute("INSERT INTO translations(user_id,paper_id,chunk_id,lang,text) "
               "VALUES(?,?,?,?,?)",
               (UID, "p1", "p1:p1:c0", "zh", "Transformer 用自注意力替代循环。"))
    from app.api import papers

    md = papers.export_paper("p1", format="md", lang="both", user={"id": UID})
    body = md.body.decode("utf-8")
    assert "Attention Is All You Need" in body
    assert "Transformer 用自注意力替代循环" in body
    assert "attachment" in md.headers["content-disposition"]

    html = papers.export_paper("p1", format="html", lang="both",
                               user={"id": UID}).body.decode("utf-8")
    assert html.startswith("<!doctype html>")
    assert "Transformer 用自注意力替代循环" in html


def test_csv_chart_echarts_tikz_mermaid(lib):
    data = ("model,acc_%,lat#ms\nA,81,12\nB,90,18\nC,95,30\n").encode("utf-8")
    base = copilot.csv_to_chart(data, "models.csv")
    assert base["target"] == "echarts" and base["code"] == ""
    assert base["chart"]["series"]

    tikz = copilot.csv_to_chart(data, "models.csv", "tikz")
    assert tikz["target"] == "tikz"
    assert "\\begin{axis}" in tikz["code"]
    assert "\\addplot coordinates" in tikz["code"]
    assert "symbolic x coords" in tikz["code"]
    # 表头里的 LaTeX 特殊字符必须转义，否则编译失败
    assert "acc\\_\\%" in tikz["code"] and "lat\\#ms" in tikz["code"]

    mmd = copilot.csv_to_chart(data, "models.csv", "mermaid")
    assert mmd["target"] == "mermaid"
    assert mmd["code"].startswith("xychart-beta")
    assert "x-axis" in mmd["code"] and "bar [" in mmd["code"]

    assert copilot.csv_to_chart(data, "models.csv", "unknown")["target"] == "echarts"


def test_translate_zh_to_en_offline_never_fakes(lib):
    out = translate.translate_text("本文提出一种基于稀疏注意力的长文档建模方法。", "en")
    assert out["mode"] == "offline"
    assert out["text"] == ""
    assert "LLM_API_KEY" in out["notice"]
