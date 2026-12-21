"""越权（IDOR）验收：参数化遍历**所有**需要鉴权的接口。

两层防线分开测：
1. **未登录 / 伪造 cookie** —— 每个非公开接口都必须 401。接口清单从 OpenAPI
   路径表实时取，所以以后新增接口忘了加 `Depends(get_current_user)` 会直接红。
2. **已登录但访问别人的资源** —— 必须 404（提示词硬约束 2：越权返回 404 而不是
   403，避免暴露「这个 id 存在但不是你的」）。

对应 4.11 的 1-5 条与第 8、9 条。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import auth, db, settings  # noqa: E402
from app.main import app  # noqa: E402
from app.services import drill, jobs, store  # noqa: E402

# 公开接口：要么是登录前必须能调的，要么本身就是健康检查。
# 这份白名单是「显式声明」——新接口默认必须在鉴权侧，想公开就得改这里并说明理由。
PUBLIC = {
    "GET /api/health",              # 存活探针
    "GET /api/health/deep",         # 深度健康检查（只读诊断，无业务数据）
    "GET /api/auth/channels",       # 登录页要知道短信有没有开通
    "POST /api/auth/register",
    "POST /api/auth/login",
    "POST /api/auth/guest",         # 游客入口
    "POST /api/auth/reset/send",
    "POST /api/auth/reset",
    "POST /api/auth/logout",        # 用 optional_user：没登录也允许（幂等登出）
    # ---- 扫码登录：这六条必须是匿名的，理由不是"图方便" ----
    # start / callback 是浏览器直接跳转的目标（微信/QQ 授权页回来后落到这里），
    # 此刻用户还没有会话；ticket / peek / confirm / poll 是"电脑出码、手机确认"
    # 的两端握手，两端一开始都没有会话。
    # 它们的安全性不靠会话，而是靠：一次性 state、票据 180~600 秒过期、
    # 条件更新只能确认一次。任何一条加上鉴权，扫码流程会在第一步就断掉。
    "GET /api/auth/oauth/{provider}/start",
    "GET /api/auth/oauth/{provider}/callback",
    "POST /api/auth/oauth/demo/ticket",
    "GET /api/auth/oauth/demo/peek/{tid}",
    "POST /api/auth/oauth/demo/confirm",
    "POST /api/auth/oauth/demo/deny",
    "GET /api/auth/oauth/demo/poll",
}

# 每条受保护路由的「能让它走到业务逻辑」的最小请求体/参数。
# 目的不是测业务，而是确保 401 是**鉴权**给的，而不是被 422 挡住。
BODIES: dict[str, dict] = {
    "POST /api/chat": {"query": "x"},
    "POST /api/compare": {"paper_ids": ["a", "b"]},
    "POST /api/survey": {"topic": "x"},
    "POST /api/translate": {"text": "x", "target": "zh"},
    "POST /api/copilot/outline": {"topic": "x"},
    "POST /api/copilot/diagram": {"idea": "x"},
    "POST /api/copilot/csv": {"csv": "a,b\n1,2\n"},
    "POST /api/agent/plan": {"task": "x"},
    "POST /api/agent/run": {"task": "x"},
    "POST /api/compare/version-diff": {"old_id": "a", "new_id": "b"},
    "POST /api/code/run": {"code": "print(1)"},
    "POST /api/papers/batch-delete": {"ids": ["x"]},
    "POST /api/tracking/feedback": {"track_id": "x", "vote": 1},
    "POST /api/auth/password": {"old_password": "x", "new_password": "y"},
    "POST /api/auth/profile": {"display_name": "x"},
}


@pytest.fixture()
def adb(tmp_path, monkeypatch):
    """独立临时库 + 独立 users 目录，避免和别的用例互相看见。"""
    from conftest import new_user

    data = tmp_path / "data"
    (data / "users").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    store.reset_list_cache()
    return data


def _seed_paper(user_id: str, pid: str, title: str, text: str) -> None:
    """造一篇带 PDF / chunk / ref / 译文 / 图块 / 封面的论文。"""
    import numpy as np

    from app.settings import EMBEDDING_DIM

    up = settings.USERS_DIR / user_id / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    (up / f"{pid}_paper.pdf").write_bytes(b"%PDF-1.4 fake")
    thumb = settings.USERS_DIR / user_id / "thumbnails"
    thumb.mkdir(parents=True, exist_ok=True)
    (thumb / f"{pid}_cover.png").write_bytes(b"PNGfake")
    fig = settings.USERS_DIR / user_id / "figures"
    fig.mkdir(parents=True, exist_ok=True)
    (fig / f"{pid}_fig1.png").write_bytes(b"PNGfake")

    db.execute(
        "INSERT INTO papers (id,user_id,title,authors,year,num_pages,created_at,status,"
        "category) VALUES (?,?,?,?,?,?,?,?,?)",
        (pid, user_id, title, json.dumps(["A"]), 2026, 1,
         "2026-12-06T00:00:00", "ready", "other"))
    db.execute(
        "INSERT INTO chunks (id,paper_id,user_id,page,bbox,section,level,kind,text,"
        "embedding,seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (f"{pid}:c0", pid, user_id, 1, "[]", "Intro", 0, "paragraph", text,
         db.encode_vector(np.ones(EMBEDDING_DIM, dtype=np.float32)), 0))
    db.execute(
        "INSERT INTO chunks (id,paper_id,user_id,page,bbox,section,level,kind,text,seq) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (f"{pid}:f1", pid, user_id, 1, "[0,0,10,10]", "Results", 1, "figure",
         "Figure 1: a diagram", 1))
    db.execute("INSERT INTO refs (user_id,paper_id,raw,title) VALUES (?,?,?,?)",
               (user_id, pid, "[1] Vaswani. Attention.", "Attention Is All You Need"))
    db.execute("INSERT INTO translations (user_id,paper_id,chunk_id,lang,text) "
               "VALUES (?,?,?,?,?)", (user_id, pid, f"{pid}:c0", "zh", "中文译文"))
    store.bump_graph_version(user_id)


class Seed:
    """两个用户 + 各自的资源 id，供越权矩阵复用。"""

    def __init__(self):
        from conftest import login_as, new_user

        self.A = new_user(account="alice@test.local", role="student")
        self.B = new_user(account="bob@test.local", role="researcher")
        self.a = login_as(self.A)
        self.b = login_as(self.B)

        # A 的论文里放一个「独有词」，用于检索隔离断言
        _seed_paper(self.A["id"], "paper-a", "Alice Only First Paper",
                    "alphaunique topic about retrieval augmented generation "
                    "for scientific question answering pipelines")
        _seed_paper(self.B["id"], "paper-b", "Bob Braverystark Paper",
                    "braverystark exclusive findings on sparse attention "
                    "for long document modelling efficiency")

        self.b_job = jobs.create(self.B["id"], "b.pdf",
                                 str(settings.USERS_DIR / self.B["id"] / "uploads"
                                     / "paper-b_paper.pdf"), "paper-b")
        self.b_drill = drill.create_job(self.B["id"], "paper-b", 2)
        self.b_track = f"2501.00001@{self.B['id'][:8]}"
        db.execute(
            "INSERT INTO arxiv_tracks (id,user_id,arxiv_id,title,status) "
            "VALUES (?,?,?,?,?)",
            (self.b_track, self.B["id"], "2501.00001", "Bob Track", "new"))
        self.b_run = "runbob01"
        db.execute(
            "INSERT INTO runs (id,user_id,kind,payload,trace,final_text,created_at,status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (self.b_run, self.B["id"], "agent", json.dumps({"task": "bob secret"}),
             "[]", "bob's private answer", "2026-12-06T00:00:00", "done"))


@pytest.fixture()
def seed(adb):
    return Seed()


# ---------------------------------------------------------------- 路由清单
def _routes() -> list[tuple[str, str]]:
    out = []
    for path, ops in app.openapi()["paths"].items():
        for method in ops:
            out.append((method.upper(), path))
    return sorted(out)


def _concrete(path: str, value: str = "notmine") -> str:
    """把 {paper_id} 之类换成具体值，让请求能进到业务层。"""
    return re.sub(r"\{[^}]+\}", value, path)


def _request(client: TestClient, method: str, path: str):
    key = f"{method} {path}"
    kwargs: dict = {}
    if method in ("POST", "PATCH", "PUT"):
        kwargs["json"] = BODIES.get(key, {})
    return client.request(method, _concrete(path), **kwargs)


def test_route_inventory_is_not_empty():
    """先确认真拿到了路由表——否则下面两个参数化用例会「空跑通过」。"""
    routes = _routes()
    assert len(routes) > 60, f"接口数量异常：{len(routes)}"
    assert ("GET", "/api/papers") in routes


@pytest.mark.parametrize("method,path", _routes(), ids=lambda v: v)
def test_every_non_public_route_requires_login(adb, method, path):
    """没有 cookie → 401。新增接口忘加依赖会在这里直接红。"""
    if f"{method} {path}" in PUBLIC:
        pytest.skip("公开接口")
    client = TestClient(app)
    r = _request(client, method, path)
    assert r.status_code == 401, f"{method} {path} 未鉴权返回 {r.status_code}"


@pytest.mark.parametrize("method,path", _routes(), ids=lambda v: v)
def test_forged_cookie_is_rejected(adb, method, path):
    """伪造/过期 cookie 与没有 cookie 等价。"""
    if f"{method} {path}" in PUBLIC:
        pytest.skip("公开接口")
    client = TestClient(app)
    client.cookies.set("rc_session", "forged-token-should-not-work")
    r = _request(client, method, path)
    assert r.status_code == 401, f"{method} {path} 伪造 cookie 返回 {r.status_code}"


def test_unsafe_method_with_foreign_origin_is_blocked(seed):
    """CSRF 兜底：跨站发来的 POST 即使带着有效 cookie 也不认。"""
    r = seed.a.post("/api/papers/batch-delete",
                    json={"ids": ["x"]},
                    headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403
    assert "来源" in r.json()["detail"]


def test_safe_method_with_foreign_origin_is_allowed(seed):
    """GET 不做 Origin 校验：跨站读不到响应体（同源策略兜底），不必误伤。"""
    r = seed.a.get("/api/papers", headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 200


# ---------------------------------------------------------------- 越权矩阵
def _cross_user_cases():
    """(method, url, kwargs) —— 全部指向 B 的资源，用 A 的 cookie 打。"""
    return [
        ("GET", "/api/papers/paper-b", {}),
        ("GET", "/api/papers/paper-b/summary", {}),
        ("GET", "/api/papers/paper-b/chunks", {}),
        ("GET", "/api/papers/paper-b/refs", {}),
        ("GET", "/api/papers/paper-b/refs/quality", {}),
        ("GET", "/api/papers/paper-b/pdf", {}),
        ("GET", "/api/papers/paper-b/export", {}),
        ("GET", "/api/papers/paper-b/figures", {}),
        ("GET", "/api/papers/paper-b/figures/1/image", {}),
        ("DELETE", "/api/papers/paper-b", {}),
        ("PATCH", "/api/papers/paper-b/category", {"json": {"category": "ai"}}),
        ("POST", "/api/papers/paper-b/drill", {}),
        ("GET", "/api/thumbnails/paper-b", {}),
        ("GET", "/api/thumbnails/img/paper-b_cover.png", {}),
        ("GET", "/api/figures/paper-b/1", {}),
        ("GET", "/api/figures/img/paper-b_fig1.png", {}),
        ("GET", "/api/insights/reproducibility?paper_id=paper-b", {}),
        ("GET", "/api/insights/recommend?paper_id=paper-b", {}),
    ]


@pytest.mark.parametrize("method,url,kwargs", _cross_user_cases(),
                         ids=lambda v: v if isinstance(v, str) else "")
def test_cross_user_paper_returns_404(seed, method, url, kwargs):
    r = seed.a.request(method, url, **kwargs)
    assert r.status_code == 404, f"{method} {url} 越权返回 {r.status_code}：{r.text[:200]}"


def _cross_user_job_cases(seed):
    return [
        ("GET", f"/api/jobs/{seed.b_job}", {}),
        ("GET", f"/api/jobs/{seed.b_job}/log", {}),
        ("GET", f"/api/jobs/{seed.b_job}/events", {}),
        ("DELETE", f"/api/jobs/{seed.b_job}", {}),
        ("GET", f"/api/papers/jobs/{seed.b_job}", {}),
        ("POST", f"/api/papers/jobs/{seed.b_job}/commit", {}),
        ("DELETE", f"/api/papers/jobs/{seed.b_job}", {}),
        ("GET", f"/api/papers/drill-jobs/{seed.b_drill}", {}),
        ("DELETE", f"/api/papers/drill-jobs/{seed.b_drill}", {}),
        ("GET", f"/api/agent/runs/{seed.b_run}", {}),
        ("DELETE", f"/api/agent/runs/{seed.b_run}", {}),
        ("DELETE", f"/api/tracking/{seed.b_track}", {}),
        ("POST", f"/api/tracking/{seed.b_track}/add", {}),
    ]


def test_cross_user_job_404(seed):
    """任务 / 下钻任务 / 执行记录 / 追踪记录：别人的 id 一律 404。

    这几类资源是「内存任务表 + DB 行」的混合，最容易漏归属校验，
    因此逐条断言并保留 url 便于定位。
    """
    bad = []
    for method, url, kwargs in _cross_user_job_cases(seed):
        r = seed.a.request(method, url, **kwargs)
        if r.status_code != 404:
            bad.append(f"{method} {url} → {r.status_code} {r.text[:120]}")
    assert not bad, "以下接口越权未返回 404：\n" + "\n".join(bad)


def test_cross_user_job_events_does_not_stream(seed):
    """SSE 建流前就要挡掉，不能先 200 再推别人的进度。"""
    r = seed.a.get(f"/api/jobs/{seed.b_job}/events")
    assert r.status_code == 404
    assert "text/event-stream" not in r.headers.get("content-type", "")


# ---------------------------------------------------------------- 4.11 1-5
def test_libraries_are_separated(seed):
    """第 1 条：A 的文库只有 A 那一篇，B 同理。"""
    a_ids = [p["id"] for p in seed.a.get("/api/papers").json()["papers"]]
    b_ids = [p["id"] for p in seed.b.get("/api/papers").json()["papers"]]
    assert a_ids == ["paper-a"], a_ids
    assert b_ids == ["paper-b"], b_ids
    # 统计也不许串
    assert seed.a.get("/api/papers/stats").json()["papers"] == 1
    assert seed.b.get("/api/papers/stats").json()["papers"] == 1


def test_search_cannot_see_other_users_text(seed):
    """第 4 条：A 搜 B 论文里的独有词，结果为空。"""
    hit_a = store.hybrid_search(seed.A["id"], "braverystark")
    hit_b = store.hybrid_search(seed.B["id"], "braverystark")
    assert hit_b, "B 自己必须能搜到自己的内容（否则这条断言没有意义）"
    # 只断言「结果里不含 B 的论文」而不是「结果为空」：A 自己那篇也可能被
    # 稠密通道以低分召回（测试数据里向量都是全 1），那不算越权。
    assert all(h["paper_id"] == "paper-a" for h in hit_a), \
        f"A 的检索结果里出现了别人的论文：{[(h['paper_id'], h['chunk_id']) for h in hit_a]}"

    # 走接口再来一次：/api/chat 的检索分支
    r = seed.a.post("/api/chat", json={"query": "braverystark"})
    assert r.status_code == 200, r.text
    assert "braverystark" not in r.text.lower(), "问答接口把别人的正文带出来了"


def test_clear_library_does_not_touch_other_user(seed):
    """第 5 条：A 清空文库，B 的数据完好（含磁盘文件）。"""
    r = seed.a.delete("/api/papers")
    assert r.status_code == 200
    assert r.json()["deleted"] == 1

    assert seed.a.get("/api/papers").json()["papers"] == []
    assert [p["id"] for p in seed.b.get("/api/papers").json()["papers"]] == ["paper-b"]
    assert (settings.USERS_DIR / seed.B["id"] / "uploads" / "paper-b_paper.pdf").exists()
    assert store.paper_meta(seed.B["id"], "paper-b", columns="id")


def test_clear_library_invalidates_cache_before_returning(seed, monkeypatch):
    """清空文库必须在**返回前**就让缓存失效，且不能挪到后台线程。

    真实用户的操作顺序是：打开文库 → 点「清空」→ 页面刷新。原来 `DELETE /api/papers`
    把版本号递增交给后台线程（async_cleanup），DELETE 已经返回 200 之后紧接着的 GET
    仍可能命中旧缓存桶，把那篇已删的论文又列出来——用户只会认为没删掉，再点一次。

    为什么不用「删完再 GET 是空的」来判定：这条在旧代码上也几乎总是通过，后台线程
    往往在下一个请求之前就跑完了（实测 20 次里 0 次复现），只有真实 uvicorn + 并发
    下才会撞上。所以这里直接断言**执行线程**：失效动作必须发生在处理请求的那个线程上。
    """
    import threading

    real_del = store.delete_all_papers
    threads: dict[str, int] = {}

    def del_spy(user_id, async_cleanup=False):
        threads["request"] = threading.get_ident()
        return real_del(user_id, async_cleanup=async_cleanup)

    real_bump = store.bump_graph_version

    def bump_spy(user_id):
        threads.setdefault("bump", threading.get_ident())
        return real_bump(user_id)

    monkeypatch.setattr(store, "delete_all_papers", del_spy)
    monkeypatch.setattr(store, "bump_graph_version", bump_spy)

    assert seed.a.delete("/api/papers").json()["deleted"] == 1
    assert "bump" in threads, "清空文库没有让缓存失效"
    assert threads["bump"] == threads["request"], (
        "版本号递增跑到了后台线程，DELETE 返回后紧接着的 GET 会命中旧缓存桶")

    assert seed.a.get("/api/papers").json()["papers"] == []


def test_delete_others_paper_does_not_delete(seed):
    """DELETE 别人的论文返回 404，且对方数据仍在。"""
    assert seed.a.delete("/api/papers/paper-b").status_code == 404
    assert store.paper_meta(seed.B["id"], "paper-b", columns="id")


def test_batch_delete_ignores_foreign_ids(seed):
    """批量删除混入别人的 id 时，只删自己的。"""
    r = seed.a.post("/api/papers/batch-delete",
                    json={"ids": ["paper-a", "paper-b"]})
    assert r.status_code == 200, r.text
    assert seed.a.get("/api/papers").json()["papers"] == []
    assert store.paper_meta(seed.B["id"], "paper-b", columns="id")


def test_graph_and_future_scoped_to_user(seed):
    """图谱 / 未来工作按用户限定：传别人的 paper_ids 也拿不到节点。"""
    g = seed.a.get("/api/graph?paper_ids=paper-b").json()
    assert g["stats"]["papers"] == 0 or all(
        n["id"] != "paper-b" for n in g.get("nodes", []))
    f = seed.a.get("/api/future?paper_ids=paper-b").json()
    assert f.get("items") == [] or all(
        i.get("paper_id") != "paper-b" for i in f.get("items") or [])


# ---------------------------------------------------------------- 4.11 8-9
def test_phone_register_and_login_without_verification(adb, captured_codes):
    client = TestClient(app)
    account = "13800001001"
    payload = {"account": account, "password": "abc12345"}
    created = client.post("/api/auth/register", json=payload)
    assert created.status_code == 200, created.text
    user = created.json()["user"]
    assert user["account"] == account
    assert user["account_type"] == "phone"
    assert not user["phone_verified"]
    assert "password_hash" not in user
    assert not captured_codes
    assert not db.query("SELECT 1 FROM verification_codes WHERE account=?", (account,))
    assert client.get("/api/auth/me").json()["user"]["id"] == user["id"]
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    failed = client.post("/api/auth/login", json={**payload, "password": "wrongpass1"})
    assert failed.status_code == 401
    signed_in = client.post("/api/auth/login", json=payload)
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()["user"]["id"] == user["id"]


def test_duplicate_phone_cannot_replace_the_password(adb):
    client = TestClient(app)
    payload = {"account": "13800001002", "password": "abc12345"}
    first = client.post("/api/auth/register", json=payload)
    assert first.status_code == 200, first.text
    replacement = {**payload, "password": "otherpass1"}
    outsider = TestClient(app)
    assert outsider.post("/api/auth/register", json=replacement).status_code == 409
    assert outsider.get("/api/auth/me").status_code == 401
    assert outsider.post("/api/auth/login", json=replacement).status_code == 401
    assert outsider.post("/api/auth/login", json=payload).status_code == 200


@pytest.mark.parametrize("account,password", [
    ("fresh@test.local", "abc12345"),
    ("12345678901", "abc12345"),
    ("13800001003", "12345678"),
])
def test_register_rejects_invalid_credentials(adb, account, password):
    response = TestClient(app).post("/api/auth/register", json={
        "account": account, "password": password,
    })
    assert response.status_code == 400, response.text
    assert not db.query("SELECT 1 FROM users WHERE account=?", (account,))


def test_phone_registration_does_not_adopt_an_existing_accounts_contact_number(adb):
    phone = "13800001004"
    legacy = auth.create_user("legacy@test.local", "legacy42!", phone=phone)
    client = TestClient(app)
    registered = client.post("/api/auth/register", json={"account": phone, "password": "abc12345"})
    assert registered.status_code == 200, registered.text
    assert registered.json()["user"]["id"] != legacy["id"]
    signed_in = client.post("/api/auth/login", json={
        "account": "legacy@test.local", "password": "legacy42!",
    })
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()["user"]["id"] == legacy["id"]


def test_six_failed_logins_lock_the_account(adb):
    """第 9 条：连错 6 次，第 7 次直接 429「15 分钟后再试」。"""
    auth.create_user("lock@test.local", "abc12345")
    client = TestClient(app)
    for i in range(6):
        r = client.post("/api/auth/login",
                        json={"account": "lock@test.local", "password": "wrongpass1"})
        assert r.status_code == 401, f"第 {i + 1} 次应 401，实际 {r.status_code}"

    r = client.post("/api/auth/login",
                    json={"account": "lock@test.local", "password": "abc12345"})
    assert r.status_code == 429
    assert "15 分钟" in r.json()["detail"]

    # 锁定期间正确密码也进不来（否则限流可被绕过）
    r2 = client.post("/api/auth/login",
                     json={"account": "lock@test.local", "password": "abc12345"})
    assert r2.status_code == 429


def test_login_does_not_reveal_whether_account_exists(adb):
    """两种失败提示必须完全一致，否则等于给撞库送了账号枚举接口。"""
    auth.create_user("exists@test.local", "abc12345")
    client = TestClient(app)
    a = client.post("/api/auth/login",
                    json={"account": "exists@test.local", "password": "wrongpass1"})
    b = client.post("/api/auth/login",
                    json={"account": "ghost@test.local", "password": "wrongpass1"})
    assert a.status_code == b.status_code == 401
    assert a.json()["detail"] == b.json()["detail"] == "账号或密码错误"


def test_logout_invalidates_cookie(seed):
    """登出后旧 cookie 立刻失效（不能只清浏览器端）。"""
    token = seed.a.cookies.get("rc_session")
    assert seed.a.post("/api/auth/logout").status_code == 200
    replay = TestClient(app)
    replay.cookies.set("rc_session", token)
    assert replay.get("/api/papers").status_code == 401


def test_me_returns_own_profile_only(seed):
    me = seed.a.get("/api/auth/me").json()["user"]
    assert me["id"] == seed.A["id"]
    assert me["account"] == "alice@test.local"
    assert "password_hash" not in me
