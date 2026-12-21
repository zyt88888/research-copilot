"""阶段 A 验收：文库折叠（列表瘦身 + 分页 + summary + chunks 分片）与自动分类。

这一阶段改的是**契约**：`GET /api/papers` 的字段集从 12 个收到 9 个，
`GET /api/papers/{id}/chunks` 从「一次全量」改成「按页区间」。
契约变了就必须有测试锁住，否则前端按新契约写的代码会被旧响应悄悄打穿。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.services import classify, store, taxonomy  # noqa: E402

# 列表接口只允许出现这些字段（见 store._LIST_FIELDS 与 has_translation）
LIST_KEYS = {"id", "title", "category", "subcategory", "year", "num_pages", "status",
             "created_at", "is_scanned", "has_translation"}


# 当前用例的用户 id（由 stageadb 夹具建好）
UID = ""


@pytest.fixture()
def stageadb(tmp_path, monkeypatch):
    """临时库 + 一个真实用户；后续所有写入都带这个 uid。"""
    from conftest import new_user

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    store.reset_list_cache()
    global UID
    UID = new_user()["id"]
    store.forget_user(UID)
    return data


@pytest.fixture()
def client(stageadb):
    """已登录的客户端（真会话、真 cookie）。"""
    from conftest import login_as

    return login_as({"id": UID})


def _insert(pid: str, title: str, category: str = "other",
            num_pages: int = 1, created: str = "2026-12-08T00:00:00",
            abstract: str = "") -> None:
    # 用 normalize 而不是原样写入：测试里为了简短写 "nlp"，而库里现在存的是
    # (cs, nlp)。让 helper 走一遍生产同款的收敛逻辑，断言才能反映真实行为。
    cat, sub = taxonomy.normalize(category)
    db.execute(
        "INSERT INTO papers (id,user_id,title,authors,year,venue,abstract,num_pages,"
        "content_hash,category,subcategory,created_at,status) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, UID, title, json.dumps(["A"]), 2026, "Test", abstract, num_pages,
         f"h_{pid}", cat, sub, created, "ready"))


def _chunks(pid: str, pages: int) -> None:
    rows = []
    for page in range(1, pages + 1):
        rows.append((f"{pid}:c{page}", pid, page, "[]", "Intro", 0,
                     "paragraph", f"page {page} text", page))
    with db.get_conn() as conn:        conn.executemany(
            "INSERT INTO chunks (id,user_id,paper_id,page,bbox,section,level,"
            "kind,text,seq) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(c[0], UID, *c[1:]) for c in rows])


# ---------------------------------------------------------------- 列表契约
def test_list_returns_slim_fields_only(stageadb, client):
    _insert("p1", "Attention Is All You Need", "nlp", num_pages=15)
    _insert("p2", "Swin Transformer", "cv", num_pages=20)
    body = client.get("/api/papers").json()

    assert body["total"] == 2
    assert body["limit"] == 30
    assert body["next_cursor"] is None
    row = body["papers"][0]
    assert set(row) == LIST_KEYS, f"列表多回了字段：{set(row) - LIST_KEYS}"
    # 这些大字段绝不能再出现在列表里（阶段 A 的核心目的）
    for gone in ("meta", "page_flags", "toc", "abstract", "authors"):
        assert gone not in row
    assert isinstance(row["is_scanned"], bool)


def test_list_pagination_and_category_filter(stageadb, client):
    for i in range(5):
        _insert(f"p{i}", f"论文 {i}", "nlp" if i < 3 else "cv",
                created=f"2026-12-0{i + 1}T00:00:00")
    first = client.get("/api/papers?limit=2").json()
    assert len(first["papers"]) == 2 and first["next_cursor"] == "2"
    second = client.get(f"/api/papers?limit=2&cursor={first['next_cursor']}").json()
    assert len(second["papers"]) == 2
    assert {p["id"] for p in first["papers"]} & {p["id"] for p in second["papers"]} == set()

    # 两级分类后，nlp 是「计算机科学」下的方向：按方向筛，或按学科筛都能拿到
    nlp = client.get("/api/papers?subcategory=nlp").json()
    assert nlp["total"] == 3 and all(p["subcategory"] == "nlp" for p in nlp["papers"])
    cs = client.get("/api/papers?category=cs").json()
    assert cs["total"] == 5, "老 key 已被 init_db 迁到 cs，按学科应能全筛到"

    # 非法分类当成「全部」，不能变成空文库
    bogus = client.get("/api/papers?category=not-a-category").json()
    assert bogus["total"] == 5

    hit = client.get("/api/papers?q=论文 3").json()
    assert [p["id"] for p in hit["papers"]] == ["p3"]


def test_list_limit_is_capped(stageadb, client):
    for i in range(3):
        _insert(f"p{i}", f"t{i}")
    body = client.get("/api/papers?limit=999").json()
    assert body["limit"] == 100


# ---------------------------------------------------------------- 展开与分片
def test_summary_endpoint_returns_expand_fields(stageadb, client):
    _insert("p1", "BERT", "nlp", num_pages=12,
            abstract="x" * 500)
    r = client.get("/api/papers/p1/summary")
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "BERT"
    assert body["authors"] == ["A"]
    assert body["abstract_short"] == "x" * 200
    assert body["cover_url"] == "/api/thumbnails/p1"
    assert (body["category"], body["subcategory"]) == ("cs", "nlp")
    assert body["category_source"] == "rule"
    assert 404 == client.get("/api/papers/nope/summary").status_code


def test_chunks_are_paged_by_page_range(stageadb, client):
    _insert("p1", "长文", num_pages=45)
    _chunks("p1", 45)

    first = client.get("/api/papers/p1/chunks").json()
    assert first["from_page"] == 1 and first["to_page"] == 20
    assert first["total_pages"] == 45 and first["has_more"] is True
    assert len(first["chunks"]) == 20

    mid = client.get("/api/papers/p1/chunks?from_page=21&to_page=40").json()
    assert mid["from_page"] == 21 and len(mid["chunks"]) == 20

    tail = client.get("/api/papers/p1/chunks?from_page=41").json()
    assert tail["has_more"] is False and len(tail["chunks"]) == 5
    assert 404 == client.get("/api/papers/nope/chunks").status_code


# ---------------------------------------------------------------- 分类
def test_rule_classify_is_deterministic_and_explainable():
    cases = [
        ("Attention Is All You Need", "nlp"),
        ("An Image is Worth 16x16 Words: Transformers for Image Recognition", "cv"),
        ("Swin Transformer: Hierarchical Vision Transformer", "cv"),
        ("Deep Learning", "ai_ml"),
        ("End-to-End Object Detection with Transformers", "cv"),
    ]
    for title, want in cases:
        got = classify.rule_classify(title, "")
        # 两级之后，规则命中的是 (学科, 方向)：老的 7 大类全部是 cs 下的方向
        assert (got["category"], got["subcategory"]) == ("cs", want), \
            f"{title} → {got}"
        assert got["reason"], "必须给出可排查的理由"
        # 同一输入重复分类必须完全一致（规则表按固定顺序遍历）
        assert classify.rule_classify(title, "") == got
    empty = classify.rule_classify("", "")
    assert empty["category"] == "other" and empty["confidence"] <= 0.3


def test_manual_category_is_never_overwritten(stageadb):
    _insert("p1", "Attention Is All You Need", "nlp")
    assert classify.set_manual(UID, "p1", "other")
    res = classify.classify_paper(UID, "p1")
    assert (res["category"], res["subcategory"]) == ("cs", "nlp")   # 算出来是 nlp
    assert res["applied"] is False           # 但不写库
    row = db.query("SELECT category, category_source FROM papers WHERE id=?",
                   ("p1",))[0]
    assert row["category"] == "other" and row["category_source"] == "manual"

    # --force 才允许覆盖
    forced = classify.classify_paper(UID, "p1", force=True)
    assert forced["applied"] is True


def test_patch_category_endpoint(stageadb, client):
    _insert("p1", "某论文", "other")

    bad = client.patch("/api/papers/p1/category", json={"category": "量子计算"})
    assert bad.status_code == 400
    assert 404 == client.patch("/api/papers/nope/category",
                               json={"category": "nlp"}).status_code

    # 只传老 key（hci）也接受：normalize 会补上一级 cs
    ok = client.patch("/api/papers/p1/category", json={"category": "hci"})
    assert ok.status_code == 200 and ok.json()["category_source"] == "manual"
    assert (ok.json()["category"], ok.json()["subcategory"]) == ("cs", "hci")
    listed = client.get("/api/papers").json()["papers"][0]
    assert listed["category"] == "cs" and listed["subcategory"] == "hci"
    assert 404 == client.get("/api/papers/nope/chunks").status_code


def test_classify_never_raises_when_llm_unavailable(monkeypatch):
    """LLM 不可用时必须走规则，不能抛异常把入库卡在 classifying。"""
    monkeypatch.setattr(classify.llm, "is_available", lambda: False)
    got = classify.classify_text("Attention Is All You Need", "")
    assert (got["category"], got["subcategory"]) == ("cs", "nlp")
    assert got["source"] == "rule"
