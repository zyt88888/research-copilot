"""阶段 3 验收：任务阶段细分、真实 ETA、单条 SQL、深度健康检查、SSE 首帧、on_phase 回调。

双后端都跑：
    cd backend && python -m pytest -q
    cd backend && DATABASE_URL=postgresql://research:research@localhost:5432/research python -m pytest -q
"""
from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.api import health as health_api  # noqa: E402
from app.api import jobs as jobs_api  # noqa: E402
from app.api import papers as papers_api  # noqa: E402
from app.services import jobs as jobs_svc  # noqa: E402
from app.services import store  # noqa: E402

# 阶段 A（用户体系与文库改造）在 dedup 与 embedding 之间插入了 "classifying"：
# 分类只读标题/摘要/章节，必须在 embedding 之前完成，否则入库后还要再跑一遍。
EXPECTED_STAGES = (
    "uploaded", "hashing", "parsing:layout", "parsing:text", "parsing:ocr",
    "parsing:tables", "dedup", "classifying", "embedding", "indexing",
    "enriching", "done",
)


# 当前用例的测试用户 id（由 stage3db 夹具建好）
UID = ""


@pytest.fixture()
def stage3db(tmp_path, monkeypatch):
    """SQLite 指到临时库 + 一个真实用户；PG 模式下由 conftest 的 research_test 隔离。"""
    from conftest import new_user

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    monkeypatch.setattr(jobs_svc, "DATA_DIR", data)
    monkeypatch.setattr(jobs_svc, "UPLOAD_DIR", data / "uploads")
    monkeypatch.setattr(health_api, "DATA_DIR", data)
    db.init_db()
    global UID
    UID = new_user(account="stage3@test.local")["id"]
    store.forget_user(UID)
    return data


class _CountingConn:
    """只代理 execute，统计一次 get_conn 上下文里真正下发的 SQL 条数。"""

    def __init__(self, raw):
        self.raw = raw
        self.executes = 0

    def execute(self, *args, **kwargs):
        self.executes += 1
        return self.raw.execute(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.raw, name)


@pytest.fixture()
def sql_counter(monkeypatch):
    real_get_conn = store.get_conn
    seen: dict = {}

    @contextmanager
    def counting():
        with real_get_conn() as raw:
            conn = _CountingConn(raw)
            yield conn
            seen["n"] = conn.executes

    monkeypatch.setattr(store, "get_conn", counting)
    return seen


def _insert_paper(pid: str = "p-stage3", *, with_translation: bool = False) -> None:
    db.execute(
        "INSERT INTO papers (id,user_id,title,authors,year,venue,arxiv_id,filename,"
        "num_pages,created_at,status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, UID, "Stage3 Paper", json.dumps(["A"]), 2026, "Test", None,
         f"{pid}.pdf", 1, "2026-12-06T00:00:00", "ready"))
    if with_translation:
        db.execute(
            "INSERT INTO translations (user_id,paper_id,chunk_id,lang,text,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (UID, pid, f"{pid}:c1", "zh",
             "这是中文译文，用于验证单条 SQL 里的 EXISTS 子查询", "2026-12-06T00:00:00"))


def _insert_counts(pid: str = "p-stage3") -> None:
    db.execute("INSERT INTO chunks (id,paper_id,user_id,kind,text,seq) VALUES (?,?,?,?,?,?)",
               (f"{pid}:c0", pid, UID, "paragraph", "a sufficiently long chunk text", 0))
    db.execute("INSERT INTO chunks (id,paper_id,user_id,kind,text,seq) VALUES (?,?,?,?,?,?)",
               (f"{pid}:c1", pid, UID, "ocr", "a sufficiently long ocr chunk text", 1))
    db.execute("INSERT INTO refs (user_id,paper_id,raw,title) VALUES (?,?,?,?)",
               (UID, pid, "Ref raw", "Ref title"))
    db.execute(
        "INSERT INTO translations (user_id,paper_id,chunk_id,lang,text,created_at) "
        "VALUES (?,?,?,?,?,?)",
        (UID, pid, f"{pid}:c1", "zh", "中文译文", "2026-12-06T00:00:00"))


def _parsed(pid: str) -> dict:
    return {
        "title": "Stage3 Phase Paper",
        "authors": ["A"],
        "year": 2026,
        "venue": "Test",
        "abstract": "phase callback test",
        "doi": None,
        "arxiv_id": None,
        "filename": "stage3.pdf",
        "num_pages": 1,
        "content_hash": f"hash-{pid}",
        "minhash": [],
        "pages": [1],
        "page_flags": {},
        "toc": [],
        "file_sha256": "sha256-placeholder",
        "full_text_chars": 100,
        "refs": [],
        "chunks": [{
            "id": "c1", "kind": "paragraph",
            "text": "This paragraph is long enough to be embedded and indexed.",
            "page": 1, "bbox": [0, 0, 0, 0], "section": "Intro",
            "level": 0, "seq": 0,
        }],
    }


def test_stage_constants_match_prompt():
    assert jobs_svc.STAGES == EXPECTED_STAGES
    assert set(jobs_svc.STAGE_PROGRESS) == set(EXPECTED_STAGES)
    assert all(0 <= p <= 100 for p in jobs_svc.STAGE_PROGRESS.values())
    assert jobs_svc.stage_label("parsing:tables") == "整理表格与公式块"
    assert jobs_svc.stage_label("unknown") == "unknown"


def test_eta_uses_real_page_rate_and_never_fakes():
    # 6 页里已完成 5 页用了 10 秒 → 剩 5 页约 10 秒
    assert jobs_svc._eta({"status": "running", "pages_done": 5, "pages_total": 10},
                         10.0, 50) == 10
    # 无页数时按真实进度线性外推：50% 用 10 秒 → 剩余约 10 秒
    assert jobs_svc._eta({"status": "running", "pages_done": 0, "pages_total": 0},
                         10.0, 50) == 10
    # 终态 / 已完成 / 刚受理（无可观测进度）不编造数字
    assert jobs_svc._eta({"status": "done"}, 10.0, 99) is None
    assert jobs_svc._eta({"status": "running", "pages_done": 0, "pages_total": 0},
                         10.0, 100) is None
    assert jobs_svc._eta({"status": "queued", "pages_done": 0, "pages_total": 0},
                         10.0, 0) is None


def test_public_view_exposes_stage_and_eta_fields(stage3db):
    jid = jobs_svc.create(UID, "a.pdf", str(stage3db / "uploads" / "a.pdf"), "p1")
    jobs_svc.update(jid, status="running", stage="parsing:tables", progress=60,
                    pages_done=6, pages_total=10)
    old = (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat(timespec="seconds")
    db.execute("UPDATE jobs SET created_at=? WHERE id=?", (old, jid))

    view = jobs_svc.public(jobs_svc.get(jid))
    assert view["stage_code"] == "parsing:tables"
    assert view["stage_index"] == 6
    assert view["stage_total"] == 12
    assert view["stages"] == list(EXPECTED_STAGES)
    assert isinstance(view["eta_seconds"], int) and view["eta_seconds"] > 0
    assert view["status_url"] == f"/api/jobs/{jid}"


def test_library_stats_is_single_sql_and_no_python_loop(stage3db, monkeypatch, sql_counter):
    _insert_paper()
    _insert_counts()

    def boom(*_a, **_kw):
        raise AssertionError("library_stats 不应触发 BM25 索引或逐篇 chunks_of")

    monkeypatch.setattr(store, "_load_index", boom)
    monkeypatch.setattr(store, "chunks_of", boom)
    s = store.library_stats(UID)
    assert sql_counter["n"] == 1
    assert s == {"papers": 1, "chunks": 2, "refs": 1, "translations": 1,
                 "vectors": 0, "ocr_chunks": 1, "ready_papers": 1}


def test_stats_endpoint_keeps_response_compatible(stage3db, sql_counter):
    _insert_paper()
    _insert_counts()
    r = papers_api.stats(user={"id": UID})
    assert r["papers"] == 1 and r["chunks"] == 2
    assert r["index"]["dim"] == settings.EMBEDDING_DIM
    assert r["refs"] == 1 and r["translations"] == 1
    assert sql_counter["n"] == 1


def test_list_papers_is_single_sql_and_detects_translation(stage3db, sql_counter):
    _insert_paper("p-list", with_translation=True)
    rows = store.list_papers(UID)
    assert sql_counter["n"] == 1
    assert len(rows) == 1
    assert rows[0]["has_translation"] is True
    assert rows[0]["page_flags"] == {} and rows[0]["toc"] == []


def test_paper_meta_reads_only_necessary_columns(stage3db, sql_counter):
    _insert_paper("p-detail")
    meta = store.paper_meta(UID, "p-detail", columns=store._DETAIL_COLUMNS)
    assert sql_counter["n"] == 1
    assert meta and meta["title"] == "Stage3 Paper"
    assert "path" not in meta and "content_hash" not in meta and "minhash" not in meta
    assert meta["authors"] == ["A"] and meta["meta"] == {}


def test_save_paper_reports_real_embedding_and_indexing_phases(stage3db, monkeypatch):
    monkeypatch.setattr(
        store, "embed_texts",
        lambda texts: np.zeros((len(texts), store.EMBEDDING_DIM), np.float32))
    monkeypatch.setattr(store, "bump_version", lambda *a, **k: None)
    # bump_graph_version 现在带 user_id 参数，假实现必须吃下位置参
    monkeypatch.setattr(store, "bump_graph_version", lambda *a, **k: None)

    seen: list[str] = []
    pid = store.save_paper(UID, _parsed("p-phase"),
                           str(stage3db / "uploads" / "stage3.pdf"),
                           "p-phase", on_phase=seen.append)
    assert seen == ["embedding", "indexing"]
    assert pid == "p-phase"
    assert db.query("SELECT COUNT(*) AS n FROM papers WHERE id=?", (pid,))[0]["n"] == 1
    assert db.query("SELECT COUNT(*) AS n FROM chunks WHERE paper_id=?", (pid,))[0]["n"] == 1


def _client(*routers, auth: bool = False) -> TestClient:
    """只挂指定 router 的迷你应用。

    阶段 B 起业务 router 上都有 `Depends(get_current_user)`，裸 TestClient 会是
    401；`auth=True` 时给这个客户端种一个真实会话 cookie（健康检查保持公开）。
    """
    from app import auth

    application = FastAPI()
    for router in routers:
        application.include_router(router)
    client = TestClient(application)
    if auth:
        client.cookies.set("rc_session", auth.create_session(UID))
    return client


def test_health_deep_reports_all_checks(stage3db):
    with _client(health_api.router) as client:
        r = client.get("/api/health/deep")
    assert r.status_code == 200
    body = r.json()
    assert set(body["checks"]) == {"db", "pgvector", "disk", "ocr", "workers"}
    assert body["checks"]["db"]["ok"] is True
    assert body["checks"]["workers"]["ok"] is True
    assert "heartbeats_5m" in body["checks"]["workers"]
    assert body["checks"]["disk"]["ok"] is True
    assert "version" in body["checks"]["pgvector"]
    assert isinstance(body["checks"]["ocr"]["enabled"], bool)
    assert "at" in body


def test_health_deep_isolates_single_failure(stage3db, monkeypatch):
    def boom():
        raise OSError("disk probe failed")

    monkeypatch.setattr(health_api, "_probe_disk", boom)
    with _client(health_api.router) as client:
        r = client.get("/api/health/deep")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert body["checks"]["disk"]["ok"] is False
    assert "OSError" in body["checks"]["disk"]["error"]
    assert body["checks"]["db"]["ok"] is True
    assert body["checks"]["workers"]["ok"] is True


def test_sse_first_frame_and_done_frame(stage3db):
    jid = jobs_svc.create(UID, "a.pdf", str(stage3db / "uploads" / "a.pdf"), "p1")
    jobs_svc.update(jid, status="done", stage="done", progress=100,
                    finished_at=jobs_svc._now(), result={"status": "ok"})
    with _client(jobs_api.router, auth=True) as client:
        r = client.get(f"/api/jobs/{jid}/events")
    assert r.status_code == 200, r.text
    assert "text/event-stream" in r.headers["content-type"]
    text = r.text
    assert "event: progress" in text
    assert "event: done" in text
    payloads = [json.loads(line[6:]) for line in text.splitlines()
                if line.startswith("data: ")]
    assert payloads and all(p["stage_code"] == "done" for p in payloads)
    assert all(p["status"] == "done" for p in payloads)


def test_deep_health_route_is_registered_in_main_app():
    from app.main import app as real_app

    # 新版 FastAPI 的 app.routes 里 include_router 是 _IncludedRouter 包装对象，
    # 直接读 route.path 拿不到前缀；用 OpenAPI 路径表核验注册结果。
    paths = real_app.openapi()["paths"]
    assert "/api/health/deep" in paths
