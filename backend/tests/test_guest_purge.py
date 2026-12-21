"""游客数据清理验收（提示词 4.7 与硬约束 7：游客数据必须真删）。

覆盖 4.11 第 7 条的完整链路：`POST /api/auth/guest` → 上传 1 篇 → 退出 →
库里 papers/chunks 归零、`data/users/guest_*` 目录不存在、会话失效。

另外锁住两条「不该删」的边界：
- 正常注册用户退出登录只清会话，数据完好；
- 未过期的游客被后台扫描扫到也不该被清（只有 `expires_at` 过了才清）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import auth, db, settings  # noqa: E402
from app.main import app  # noqa: E402
from app.services import purge, store  # noqa: E402


@pytest.fixture()
def gdb(tmp_path, monkeypatch):
    """独立临时库 + 独立 users 目录。"""
    data = tmp_path / "data"
    (data / "users").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    store.reset_list_cache()
    return data


def _login_guest() -> tuple[TestClient, dict]:
    client = TestClient(app)
    r = client.post("/api/auth/guest")
    assert r.status_code == 200, r.text
    return client, r.json()["user"]


def _seed_paper(user_id: str, pid: str = "gp1") -> Path:
    """在该用户名下造一篇论文：库行 + chunk + ref + 磁盘 PDF + 缩略图。"""
    up = settings.USERS_DIR / user_id / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    pdf = up / f"{pid}_paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    thumb = settings.USERS_DIR / user_id / "thumbnails"
    thumb.mkdir(parents=True, exist_ok=True)
    (thumb / f"{pid}.webp").write_bytes(b"RIFFfake")

    db.execute(
        "INSERT INTO papers (id,user_id,title,authors,year,num_pages,created_at,status) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (pid, user_id, "游客的论文", json.dumps(["A"]), 2026, 1,
         "2026-12-06T00:00:00", "ready"))
    import numpy as np

    from app.settings import EMBEDDING_DIM

    db.execute(
        "INSERT INTO chunks (id,paper_id,user_id,page,bbox,section,level,kind,text,"
        "embedding,seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (f"{pid}:c0", pid, user_id, 1, "[]", "Intro", 0, "paragraph",
         # 文本给足长度（过短会触发低置信度分支），并写入向量：
         # SQLite 分支的稠密检索只认带 embedding 的 chunk
         "Retrieval augmented generation improves question answering accuracy by "
         "grounding the decoder in passages retrieved from an external corpus.",
         db.encode_vector(np.ones(EMBEDDING_DIM, dtype=np.float32)), 0))
    db.execute("INSERT INTO refs (user_id,paper_id,raw,title) VALUES (?,?,?,?)",
               (user_id, pid, "Ref", "Ref"))
    db.execute("INSERT INTO translations (user_id,paper_id,chunk_id,lang,text) "
               "VALUES (?,?,?,?,?)", (user_id, pid, f"{pid}:c0", "zh", "中文"))
    store.bump_graph_version(user_id)
    return pdf


def _count(table: str, user_id: str) -> int:
    return db.query(f"SELECT COUNT(*) AS n FROM {table} WHERE user_id=?",
                    (user_id,))[0]["n"]


def test_guest_logout_deletes_everything(gdb):
    client, user = _login_guest()
    uid = user["id"]
    assert uid.startswith("guest_"), "游客 id 必须有可识别前缀"
    pdf = _seed_paper(uid)
    assert _count("papers", uid) == 1 and _count("chunks", uid) == 1
    assert pdf.exists()

    r = client.post("/api/auth/logout")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    # 返回值里如实报告删了多少，便于运维核对（0 就是 bug）
    assert body["purged"]["papers"] == 1
    assert body["purged"]["chunks"] == 1
    assert body["purged"]["files"] is True

    for table in ("papers", "chunks", "refs", "translations", "graph_cache",
                  "sessions"):
        assert _count(table, uid) == 0, f"{table} 里还留着游客数据"
    # users 表的主键是 id，不是 user_id
    assert db.query("SELECT 1 FROM users WHERE id=?", (uid,)) == [], "用户行必须删掉"
    assert not (settings.USERS_DIR / uid).exists(), "data/users/guest_* 目录必须真删"

    # 退出后同一浏览器再访问文库 → 401（前端会跳登录页）
    assert client.get("/api/papers").status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_purge_clears_in_process_caches(gdb):
    """泄漏点 4/5：删完还能搜到就是缓存没失效。"""
    _, user = _login_guest()
    uid = user["id"]
    _seed_paper(uid)
    # 触发一次索引装配，把该用户的数据装进内存缓存
    assert store.hybrid_search(uid, "retrieval augmented generation")
    assert uid in store._caches

    purge.purge_user(uid)
    assert uid not in store._caches, "purge 后必须忘掉该用户的索引缓存"
    assert store.hybrid_search(uid, "retrieval augmented generation") == []


def test_regular_user_logout_keeps_data(gdb):
    """正常用户退出只清会话，数据一条都不能少。"""
    from conftest import login_as, new_user

    user = new_user(account="keep@test.local")
    _seed_paper(user["id"], "kp1")
    client = login_as(user)

    assert client.post("/api/auth/logout").status_code == 200
    assert _count("papers", user["id"]) == 1
    assert _count("chunks", user["id"]) == 1
    assert (settings.USERS_DIR / user["id"]).exists()
    # 会话没了，数据还在 → 重新登录能看到
    assert client.get("/api/papers").status_code == 401


def test_sweeper_only_removes_expired_guests(gdb):
    _, fresh = _login_guest()
    _, stale = _login_guest()
    _seed_paper(fresh["id"], "gp-fresh")
    _seed_paper(stale["id"], "gp-stale")

    # 只把其中一个设为过期
    db.execute("UPDATE users SET expires_at=? WHERE id=?",
               ("2020-01-01T00:00:00+00:00", stale["id"]))

    assert purge.purge_expired_guests() == 1
    assert _count("papers", stale["id"]) == 0
    assert not (settings.USERS_DIR / stale["id"]).exists()
    # 未过期的游客继续存在
    assert _count("papers", fresh["id"]) == 1
    assert (settings.USERS_DIR / fresh["id"]).exists()


def test_sweeper_ignores_regular_users_with_past_expiry(gdb):
    """非游客即使 expires_at 有值（理论上不该有）也不该被扫掉。"""
    from conftest import new_user

    user = new_user(account="notguest@test.local")
    _seed_paper(user["id"], "ng1")
    db.execute("UPDATE users SET expires_at=? WHERE id=?",
               ("2020-01-01T00:00:00+00:00", user["id"]))
    assert purge.purge_expired_guests() == 0
    assert _count("papers", user["id"]) == 1


def test_expired_guest_session_is_rejected_before_sweep(gdb):
    """后台线程 10 分钟才扫一次；超时游客在扫描前也不能继续用。"""
    client, user = _login_guest()
    token = client.cookies.get("rc_session")
    db.execute("UPDATE users SET expires_at=? WHERE id=?",
               ("2020-01-01T00:00:00+00:00", user["id"]))
    assert auth.resolve_session(token) is None
    assert client.get("/api/papers").status_code == 401


def test_guest_cannot_change_password(gdb):
    client, _ = _login_guest()
    r = client.patch("/api/auth/password",
                     json={"old_password": "abc12345", "new_password": "abc12345"})
    assert r.status_code == 403
    assert "游客" in r.json()["detail"]


def test_purge_retries_transient_file_lock(gdb, monkeypatch):
    """Windows 上句柄没释放时 rmtree 会失败——必须重试，而不是留下 PDF。

    实测来源：演示脚本里游客退出时 3 个 PDF 全部删除失败（ProcessPool 的常驻
    worker 还开着文件），几秒后手动删又能成功。若直接 ignore_errors 收工，
    磁盘上就会长期残留游客上传的原件。
    """
    import shutil as shutil_mod

    from app.services import purge as purge_mod

    _, user = _login_guest()
    uid = user["id"]
    _seed_paper(uid)
    real_rmtree = shutil_mod.rmtree
    attempts = {"n": 0}

    def flaky(path, ignore_errors=False, **kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return  # 第一次「失败」：什么都不做，模拟句柄占用
        return real_rmtree(path, ignore_errors=ignore_errors, **kw)

    monkeypatch.setattr(purge_mod.shutil, "rmtree", flaky)
    out = purge.purge_user(uid)
    assert attempts["n"] >= 2, "第一次删除失败后必须重试"
    assert out["files"] is True
    assert not (settings.USERS_DIR / uid).exists()


def test_purge_keeps_user_row_when_files_cannot_be_removed(gdb, monkeypatch):
    """删不干净时不能把用户行删掉：否则目录成了孤儿，后台扫描再也找不到它。"""
    from app.services import purge as purge_mod

    _, user = _login_guest()
    uid = user["id"]
    _seed_paper(uid)

    real = purge_mod._rmtree_with_retry
    monkeypatch.setattr(purge_mod, "_rmtree_with_retry", lambda d, **kw: False)
    out = purge.purge_user(uid)
    assert out["files"] is False
    # 业务数据已清，目录还在
    assert _count("papers", uid) == 0
    assert (settings.USERS_DIR / uid).exists()
    rows = db.query("SELECT is_guest, expires_at FROM users WHERE id=?", (uid,))
    assert rows, "用户行不能删，否则目录无人认领"

    # 句柄释放后（恢复真实删除）下一轮扫描应当把它收干净
    monkeypatch.setattr(purge_mod, "_rmtree_with_retry", real)
    assert purge.purge_expired_guests() == 1
    assert not (settings.USERS_DIR / uid).exists()
    assert db.query("SELECT 1 FROM users WHERE id=?", (uid,)) == []


def test_guest_notice_mentions_retention(gdb):
    client = TestClient(app)
    r = client.post("/api/auth/guest")
    assert "小时" in r.json()["notice"]
    assert r.json()["user"]["is_guest"] is True
