"""端到端冒烟测试：不用 LLM，只用 Attention v1+v7 验证解析、去重、RAG、图谱。

运行：pytest tests/ -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings
from app.services import dedup, graph, pdf_parser, rag, store

PDF_V1 = ROOT / "data" / "uploads" / "1706.03762v1.pdf"
PDF_V7 = ROOT / "data" / "uploads" / "1706.03762v7.pdf"


# 当前用例的测试用户 id（由 _fresh 夹具建好）
UID = ""


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    """临时库 + 一个真实用户。

    这里刻意用 `monkeypatch.setattr` 而不是 `setenv`：`db.DB_PATH` 是模块级常量，
    在 `import app.db` 时就已从环境变量定型，改环境变量对已导入的模块无效——
    老写法会让 init_db() 落到 conftest 的固定临时库上（那个文件跨轮次残留，
    表结构还是阶段 B 之前的，于是报 `no such column: user_id`）。
    """
    from conftest import new_user

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    global UID
    UID = new_user(account="smoke@test.local")["id"]


def _upload_pdf(path: Path, paper_id: str) -> None:
    """把 PDF 拷进当前用户的目录再入库。

    `store.save_paper` 会把源文件挂到论文行上，直接引用 ROOT 下的演示 PDF
    会让删除类用例误删仓库文件；拷一份进临时目录更安全。
    """
    up = settings.USERS_DIR / UID / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    dst = up / f"{paper_id}.pdf"
    dst.write_bytes(path.read_bytes())
    parsed = pdf_parser.parse_pdf(str(dst))
    store.save_paper(UID, parsed, str(dst), paper_id=paper_id)
    return parsed


@pytest.mark.skipif(not PDF_V1.exists() or not PDF_V7.exists(), reason="缺测试 PDF")
def test_parse_attention_v7():
    parsed = pdf_parser.parse_pdf(PDF_V7)
    assert "Attention" in parsed["title"] or "attention" in parsed["title"].lower()
    assert parsed["num_pages"] >= 10
    assert len(parsed["chunks"]) > 50
    assert len(parsed["refs"]) > 10
    assert any(c["kind"] == "table" for c in parsed["chunks"]) or any(
        c["kind"] == "paragraph" for c in parsed["chunks"])


@pytest.mark.skipif(not PDF_V1.exists() or not PDF_V7.exists(), reason="缺测试 PDF")
def test_detect_duplicate_version():
    _upload_pdf(PDF_V7, "paper_v7")
    parsed_v1 = pdf_parser.parse_pdf(str(PDF_V1))
    dup = dedup.find_duplicates(UID, parsed_v1)
    assert dup is not None, "同一论文 v1 上传时应检测到 v7"
    assert dup["same_arxiv_family"]
    assert dup["similarity"] >= 0.3
    # 去重候选只在本人的库里找：换个人上传同一篇，不能看到别人的论文
    assert dedup.find_duplicates("someone-else", parsed_v1) is None
    diff = dedup.version_diff(UID, "paper_v7", parsed_v1)
    assert "正文" in diff["summary"] or "重合" in diff["summary"]


@pytest.mark.skipif(not PDF_V7.exists(), reason="缺测试 PDF")
def test_rag_offline():
    _upload_pdf(PDF_V7, "attn_v7")
    result = rag.answer(UID, "self-attention 的作用是什么", ["attn_v7"])
    assert result["mode"] in ("offline", "llm", "fallback", "refuse")
    assert isinstance(result["sources"], list)


@pytest.mark.skipif(not PDF_V7.exists(), reason="缺测试 PDF")
def test_graph_baseline():
    _upload_pdf(PDF_V7, "attn_v7")
    g = graph.build_graph(UID, ["attn_v7"])
    assert "nodes" in g and "links" in g
    assert g["stats"]["papers"] >= 1
