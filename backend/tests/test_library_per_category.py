"""文库「每类最多 N 篇」与多维筛选的数据库层验收。

规则（v1.8）：
- 概览模式（无任何额外限制条件）按一级学科分组，每类最多 per_category 篇；
- 分类（一级学科 / 二级方向）只是「在哪一类里看」的浏览维度，
  两者都不解除 per_category 上限，类内仍最多 N 篇；
- 一旦施加任一额外限制条件（q/year/status/译文/扫描件），
  限量自动失效，返回该条件下全部命中；
- total 是可见条数，total_all 是不受限命中总数，供前端提示。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.services import store  # noqa: E402

UID = "percat-user"


@pytest.fixture()
def libdb(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    db.init_db()
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO users (id,account,account_type,password_hash,is_active,onboarded) "
            "VALUES (?,?,?,?,1,1)", (UID, "percat@test.local", "email", "!disabled"))
    store.forget_user(UID)
    return data


_seq = [0]


def _add(pid: str, category: str, *, year: int = 2022, status: str = "ready",
         scanned: int = 0, title: str | None = None, sub: str = "") -> None:
    _seq[0] += 1
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO papers (id,title,authors,year,status,category,subcategory,"
            "is_scanned,user_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pid, title or f"Paper {pid}", "[]", year, status, category, sub,
             scanned, UID, f"2026-01-01T00:00:{_seq[0]:02d}"))


def test_per_category_caps_each_discipline(libdb):
    # 计算机 4 篇、数学 2 篇、物理 1 篇
    for i in range(4):
        _add(f"cs{i:02d}", "cs")
    for i in range(2):
        _add(f"ma{i:02d}", "math")
    _add("ph00", "physics")

    bare = store.list_papers_page(UID, per_category=2)
    assert bare["total"] == 5          # cs 2 + math 2 + physics 1
    assert bare["total_all"] == 7
    assert bare["per_category"] == 2
    assert all(p["category"] for p in bare["papers"])

    # 分类分布：每类都不超过 2
    from collections import Counter
    counts = Counter(p["category"] for p in bare["papers"])
    assert counts == {"cs": 2, "math": 2, "physics": 1}


def test_any_filter_lifts_the_cap(libdb):
    for i in range(4):
        _add(f"cs{i:02d}", "cs", year=2022 if i < 3 else 2020)

    # 裸列表限量 2
    assert store.list_papers_page(UID, per_category=2)["total"] == 2
    # 切换一级学科只是「看哪一类」，不算下钻：cs 类仍最多 2 篇
    by_cat = store.list_papers_page(UID, per_category=2, category="cs")
    assert by_cat["total"] == 2 and by_cat["per_category"] == 2
    assert all(p["category"] == "cs" for p in by_cat["papers"])
    # 加年份：只返回 2022 的 3 篇
    by_year = store.list_papers_page(UID, per_category=2, year=2022)
    assert by_year["total"] == 3 and by_year["per_category"] is None
    # 加关键词：按标题命中
    by_q = store.list_papers_page(UID, per_category=2, q="cs03")
    assert by_q["total"] == 1 and by_q["per_category"] is None


def test_subcategory_keeps_the_cap(libdb):
    """二级方向也只是浏览维度：不解除每类限量。"""
    for i in range(4):
        _add(f"n{i:02d}", "cs", sub="nlp")
    _add("m00", "cs", sub="ai_ml")

    by_sub = store.list_papers_page(UID, per_category=2, subcategory="nlp")
    # nlp 下共 4 篇，但概览只取前 2 篇
    assert by_sub["total"] == 2 and by_sub["per_category"] == 2
    assert by_sub["total_all"] == 4
    assert all(p["subcategory"] == "nlp" for p in by_sub["papers"])


def test_year_multi_select(libdb):
    """年份支持多选：2022,2021 → p.year IN (...)；非法值被丢弃。"""
    _add("y22a", "cs", year=2022)
    _add("y22b", "cs", year=2022)
    _add("y21a", "cs", year=2021)
    _add("y20a", "cs", year=2020)

    one = store.list_papers_page(UID, per_category=9, year=2022)
    assert one["total"] == 2
    assert {p["year"] for p in one["papers"]} == {2022}

    two = store.list_papers_page(UID, per_category=9, year="2022,2021")
    assert two["total"] == 3
    assert {p["year"] for p in two["papers"]} == {2021, 2022}

    # 顺序不同、含重复 → 同一结果（缓存桶键也要归一化）
    three = store.list_papers_page(UID, per_category=9, year="2021,2022,2021")
    assert three["total"] == 3

    # 非法值被丢弃：不能把整条查询变成空集，也不能被当成"已筛选"
    bad = store.list_papers_page(UID, per_category=9, year="abc")
    assert bad["total"] == 4 and bad["per_category"] == 9


def test_available_years_ignores_current_filter(libdb):
    """available_years 是全库年份，不被当前筛选掏空。"""
    _add("a", "cs", year=2022)
    _add("b", "cs", year=2019)
    _add("c", "math", year=2021)

    r = store.list_papers_page(UID, per_category=5)
    assert r["available_years"] == [2022, 2021, 2019]

    # 选了 2022 之后，可选年份仍是全库的 —— 否则下拉会被自己筛空
    r2 = store.list_papers_page(UID, per_category=5, year=2022)
    assert r2["available_years"] == [2022, 2021, 2019]
    assert r2["total"] == 1


def test_status_and_scanned_filters(libdb):
    _add("a", "cs", status="ready", scanned=0)
    _add("b", "cs", status="failed", scanned=1)
    _add("c", "cs", status="ready", scanned=1)

    failed = store.list_papers_page(UID, per_category=5, status="failed")
    assert failed["total"] == 1 and failed["papers"][0]["id"] == "b"
    scanned = store.list_papers_page(UID, per_category=5, is_scanned=True)
    assert scanned["total"] == 2
    plain = store.list_papers_page(UID, per_category=5, is_scanned=False)
    assert plain["total"] == 1 and plain["papers"][0]["id"] == "a"


def test_pagination_over_capped_results(libdb):
    for i in range(9):
        _add(f"cs{i:02d}", "cs")
    first = store.list_papers_page(UID, per_category=5, limit=3)
    assert first["total"] == 5 and first["total_all"] == 9
    assert len(first["papers"]) == 3 and first["next_cursor"] == "3"
    second = store.list_papers_page(UID, per_category=5, limit=3, cursor="3")
    assert len(second["papers"]) == 2 and second["next_cursor"] is None
    assert {p["id"] for p in first["papers"]}.isdisjoint(p["id"] for p in second["papers"])
