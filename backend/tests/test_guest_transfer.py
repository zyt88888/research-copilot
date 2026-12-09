"""游客 → 注册的数据接管（4.7 加分项）。

只测「转过去了」不够，还要测三件容易漏的：
1. 游客行会被删掉——否则 24 小时后定时清理会把刚转走的数据再删一遍；
2. 文件目录跟着搬，不能只改数据库；
3. 游客没有论文时注册仍然成功（迁移是 0 行，不是报错）。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.settings import user_dir

# SQLite 下的用例之间不会自动隔离（conftest 的 `_clean_pg_tables` 只清 PG），
# 不清就会撞两类东西：同一账号 60s 内重复发码被 429、固定 paper_id 主键冲突。
_TABLES = ("verification_codes", "chunks", "refs", "translations", "papers",
           "runs", "jobs", "arxiv_tracks", "track_runs", "feedback",
           "graph_cache", "sessions", "users")


@pytest.fixture(autouse=True)
def _clean_tables():
    # TestClient 在测试里不是 context manager，app 的 startup 事件不触发，
    # 于是 init_db() 从来不会在这个临时库上跑——老库缺的 user_id 列补不上，
    # 迁移时直接 no such column。显式跑一次（幂等，已存在的列会跳过）。
    db.init_db()
    for t in _TABLES:
        db.execute(f"DELETE FROM {t}", ())
    yield


def _guest(client: TestClient) -> str:
    r = client.post("/api/auth/guest")
    assert r.status_code == 200, r.text
    return r.json()["user"]["id"]


def _seed_paper(uid: str) -> None:
    db.execute(
        "INSERT INTO papers (id,user_id,title,filename,status,created_at) "
        "VALUES (?,?,?,?,?,?)",
        ("p_guest", uid, "游客的论文", "guest.pdf", "ready", "2026-01-01T00:00:00+00:00"),
    )
    db.execute(
        "INSERT INTO chunks (id,user_id,paper_id,seq,text) VALUES (?,?,?,?,?)",
        ("c_guest", uid, "p_guest", 0, "游客上传的正文"),
    )
    d = user_dir(uid) / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    (d / "guest.pdf").write_bytes(b"%PDF-1.4 guest")


def _register(client: TestClient, account: str, captured: dict) -> dict:
    r = client.post("/api/auth/verify/send",
                    json={"account": account, "purpose": "register"})
    assert r.status_code == 200, r.text
    code = captured[account]
    r = client.post("/api/auth/register", json={
        "account": account, "code": code, "password": "abc12345",
        "role": "student", "display_name": "新账号",
    })
    assert r.status_code == 200, r.text
    return r.json()


def test_guest_register_moves_papers_and_files(captured_codes):
    c = TestClient(app)
    gid = _guest(c)
    _seed_paper(gid)

    body = _register(c, "adopt@test.local", captured_codes)
    uid = body["user"]["id"]

    assert body["adopted"]["papers"] == 1
    assert body["adopted"]["chunks"] == 1

    row = dict(db.query("SELECT user_id FROM papers WHERE id=?", ("p_guest",))[0])
    assert row["user_id"] == uid, "论文没有挂到新账号"
    row = dict(db.query("SELECT user_id FROM chunks WHERE id=?", ("c_guest",))[0])
    assert row["user_id"] == uid

    # 游客行必须消失，否则 24h 后的兜底清理会把转走的数据再删一次
    assert not db.query("SELECT 1 FROM users WHERE id=?", (gid,))

    assert (user_dir(uid) / "uploads" / "guest.pdf").exists()
    assert not user_dir(gid).exists()


def test_register_without_guest_data_still_works(captured_codes):
    c = TestClient(app)
    _guest(c)  # 有游客会话，但名下没有任何论文

    body = _register(c, "empty@test.local", captured_codes)
    assert body["user"]["account"] == "empty@test.local"
    assert body["adopted"]["papers"] == 0


def test_anonymous_register_has_no_adopted_field(captured_codes):
    c = TestClient(app)  # 没有游客会话
    body = _register(c, "anon@test.local", captured_codes)
    assert "adopted" not in body


def test_transfer_keeps_other_guests_data(captured_codes):
    """两个游客互不影响：A 迁移不该动 B 的任何一行。"""
    ca = TestClient(app)
    ga = _guest(ca)
    _seed_paper(ga)

    cb = TestClient(app)
    gb = _guest(cb)
    db.execute(
        "INSERT INTO papers (id,user_id,title,filename,status,created_at) "
        "VALUES (?,?,?,?,?,?)",
        ("p_other", gb, "另一个游客", "b.pdf", "ready", "2026-01-01T00:00:00+00:00"),
    )

    body = _register(ca, "adopt2@test.local", captured_codes)
    uid = body["user"]["id"]
    assert uid != gb
    assert db.query("SELECT 1 FROM papers WHERE id=?", ("p_other",))
    row = dict(db.query("SELECT user_id FROM papers WHERE id=?", ("p_other",))[0])
    assert row["user_id"] == gb
