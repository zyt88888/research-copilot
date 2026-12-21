"""4.11 阶段 B 端到端验收：账号隔离、越权 404、游客真删、密码与限流。

跑的是**真的 HTTP 接口**（不是 TestClient），所以要求后端已经起着，且脚本与
后端指向**同一个数据目录**——注册要用的验证码由脚本直接写进
`verification_codes` 表（走真实 register 接口，只绕过 SMTP 发信那一步）。

    # 1) 用一个独立数据目录起服务，避免污染演示库
    DATA_DIR=<repo>/data/accept_b python -m uvicorn app.main:app --port 8012

    # 2) 另一个终端跑验收
    DATA_DIR=<repo>/data/accept_b python scripts/accept_stage_b.py
    RC_BASE=http://127.0.0.1:8000 python scripts/accept_stage_b.py   # 换端口

覆盖 4.11 第 1-9 条；第 10 条「真实邮箱收码」需要 SMTP 凭据，见 README。
脚本用独立账号（带随机后缀），可以对着同一份数据反复跑。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
import uuid
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
BASE = os.getenv("RC_BASE", "http://127.0.0.1:8012")
DATA = Path(os.getenv("DATA_DIR", ROOT / "data" / "accept_b")).resolve()
DB = DATA / "app.db"
PDF_A = ROOT / "data" / "uploads" / "1706.03762v7.pdf"   # Attention
PDF_B = ROOT / "data" / "uploads" / "1907.11692.pdf"     # RoBERTa

FAIL: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> bool:
    tag = "PASS" if ok else "FAIL"
    print(f"  [{tag}] {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        FAIL.append(label)
    return ok


def head(n: str, title: str) -> None:
    print(f"\n=== 4.11-{n}  {title} ===")


# ---------- 直接写验证码行：绕开 SMTP，但仍然走真实 register 接口 ----------
def plant_code(account: str, code: str = "123456", purpose: str = "register") -> str:
    """写一条验证码记录，返回明文码。

    和后端进程写同一个 SQLite 文件，偶尔会撞上 `attempt to write a readonly
    database`——那是 WAL 侧瞬时不可写（句柄/防病毒/shm 映射），不是真的只读：
    稍后重试同一个写就成功。这里退避重试 5 次，避免验收脚本自己变成不稳定源。
    """
    import time
    from datetime import datetime, timedelta, timezone

    h = hashlib.sha256(f"{code}:{account}".encode()).hexdigest()
    now = datetime.now(timezone.utc)
    last: Exception | None = None
    for attempt in range(5):
        conn = sqlite3.connect(DB, timeout=30)
        try:
            conn.execute(
                "INSERT INTO verification_codes (id,account,purpose,code_hash,sent_at,"
                "expires_at,attempts,ip) VALUES (?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, account, purpose, h,
                 now.isoformat(timespec="seconds"),
                 (now + timedelta(seconds=300)).isoformat(timespec="seconds"), 0, ""))
            conn.commit()
            return code
        except sqlite3.OperationalError as exc:
            last = exc
            time.sleep(0.3 * (attempt + 1))
        finally:
            conn.close()
    raise SystemExit(f"写验证码失败（已重试 5 次）：{last}")


def register(account: str, password: str, role: str = "researcher"):
    s = requests.Session()
    plant_code(account)
    r = s.post(f"{BASE}/api/auth/register",
               json={"account": account, "code": "123456",
                     "password": password, "role": role,
                     "display_name": account.split("@")[0]})
    if r.status_code != 200:
        raise SystemExit(f"注册失败 {account}: {r.status_code} {r.text}")
    return s, r.json()["user"]


def upload(sess, pdf: Path) -> str:
    with pdf.open("rb") as f:
        r = sess.post(f"{BASE}/api/papers/upload",
                      files={"file": (pdf.name, f, "application/pdf")},
                      data={"sync": "true"}, timeout=300)
    j = r.json()
    pid = j.get("paper_id") or (j.get("paper") or {}).get("id")
    if not pid:
        raise SystemExit(f"上传失败 {pdf.name}: {r.status_code} {r.text[:300]}")
    return pid


def main() -> None:
    stamp = uuid.uuid4().hex[:6]
    acc_a = f"alice_{stamp}@example.com"
    acc_b = f"bob_{stamp}@example.com"
    pw = "abc12345"

    if not DB.exists():
        raise SystemExit(
            f"找不到 {DB}\n"
            "脚本要和后端指向同一个数据目录：请用相同的 DATA_DIR 启动后端，"
            "并在这里同样设置 DATA_DIR 后再跑。")
    try:
        requests.get(f"{BASE}/api/health", timeout=5)
    except requests.RequestException as exc:
        raise SystemExit(f"连不上 {BASE}：{exc}\n先起后端："
                         "DATA_DIR=... python -m uvicorn app.main:app --port 8012")

    print(f"服务 {BASE}    数据目录 {DATA}")
    a, ua = register(acc_a, pw)
    b, ub = register(acc_b, pw)
    print(f"A = {acc_a} ({ua['id']})")
    print(f"B = {acc_b} ({ub['id']})")

    pa = upload(a, PDF_A)
    pb = upload(b, PDF_B)

    # 1. 两用户各一篇，文库互不可见
    head(1, "两用户文库互相隔离")
    la = [p["id"] for p in a.get(f"{BASE}/api/papers").json()["papers"]]
    lb = [p["id"] for p in b.get(f"{BASE}/api/papers").json()["papers"]]
    print(f"  A 文库 {la}")
    print(f"  B 文库 {lb}")
    check("A 只看到自己那篇", la == [pa], str(la))
    check("B 只看到自己那篇", lb == [pb], str(lb))
    check("两边无交集", not (set(la) & set(lb)))

    # 2. A 请求 B 的 paper_id：全部 404（不是 403）
    head(2, "A 访问 B 的论文 → 全 404")
    cases = [
        ("GET", f"/api/papers/{pb}", None),
        ("GET", f"/api/papers/{pb}/chunks", None),
        ("GET", f"/api/papers/{pb}/pdf", None),
        ("GET", f"/api/papers/{pb}/summary", None),
        ("GET", f"/api/papers/{pb}/refs", None),
        ("GET", f"/api/papers/{pb}/refs/quality", None),
        ("GET", f"/api/papers/{pb}/export", None),
        ("GET", f"/api/papers/{pb}/figures", None),
        ("GET", f"/api/papers/{pb}/figures/1/image", None),
        ("GET", f"/api/figures/{pb}/1", None),
        ("GET", f"/api/thumbnails/{pb}", None),
        ("PATCH", f"/api/papers/{pb}/category", {"category": "大模型"}),
        ("POST", f"/api/papers/{pb}/drill", {"goal": "复现"}),
        ("DELETE", f"/api/papers/{pb}", None),
    ]
    bad = []
    for method, path, body in cases:
        r = a.request(method, f"{BASE}{path}", json=body)
        ok = r.status_code == 404
        print(f"  {method:6} {path:46} → {r.status_code}")
        if not ok:
            bad.append(f"{method} {path} → {r.status_code}")
    check(f"{len(cases)} 条论文接口全部 404", not bad, "; ".join(bad))

    # 3. A 请求 B 的 job（两条链：drill 走进程内字典，ingest 走 jobs 表）
    head(3, "A 访问 B 的任务 → 全 404")
    jb = b.post(f"{BASE}/api/papers/{pb}/drill",
                json={"goal": "复现实验"}).json()
    djid = jb.get("job_id") or (jb.get("job") or {}).get("id")
    print(f"  B 的 drill job = {djid}")
    drill_cases = [
        ("GET", f"/api/papers/drill-jobs/{djid}", None),
        ("DELETE", f"/api/papers/drill-jobs/{djid}", None),
        ("GET", f"/api/jobs/{djid}", None),
        ("DELETE", f"/api/jobs/{djid}", None),
    ]
    bad = []
    for method, path, body in drill_cases:
        r = a.request(method, f"{BASE}{path}", json=body)
        print(f"  {method:6} {path:44} → {r.status_code}")
        if r.status_code != 404:
            bad.append(f"{method} {path} → {r.status_code}")
    check("drill 任务对 A 全部 404", not bad, "; ".join(bad))
    check("B 自己仍能取到 drill 任务",
          b.get(f"{BASE}/api/papers/drill-jobs/{djid}").status_code == 200,
          str(b.get(f"{BASE}/api/papers/drill-jobs/{djid}").status_code))

    # ingest 任务：B 再上传一篇（sync=false 只建任务，立即返回 job_id）
    pdf_c = ROOT / "data" / "uploads" / "1409.0473.pdf"
    with pdf_c.open("rb") as f:
        rj = b.post(f"{BASE}/api/papers/upload",
                    files={"file": (pdf_c.name, f, "application/pdf")},
                    data={"sync": "false"})
    ij = rj.json()
    iid = ij.get("job_id") or (ij.get("job") or {}).get("id")
    print(f"  B 的 ingest job = {iid}（{rj.status_code}）")
    ingest_cases = [
        ("GET", f"/api/jobs/{iid}", None),
        ("GET", f"/api/jobs/{iid}/log", None),
        ("GET", f"/api/jobs/{iid}/events", None),
        ("GET", f"/api/papers/jobs/{iid}", None),
        ("POST", f"/api/papers/jobs/{iid}/commit", {}),
        ("DELETE", f"/api/papers/jobs/{iid}", None),
        ("DELETE", f"/api/jobs/{iid}", None),
    ]
    bad = []
    for method, path, body in ingest_cases:
        r = a.request(method, f"{BASE}{path}", json=body)
        print(f"  {method:6} {path:44} → {r.status_code}")
        if r.status_code != 404:
            bad.append(f"{method} {path} → {r.status_code}")
    check("ingest 任务对 A 全部 404", not bad, "; ".join(bad))
    check("B 自己仍能取到 ingest 任务",
          b.get(f"{BASE}/api/jobs/{iid}").status_code == 200,
          str(b.get(f"{BASE}/api/jobs/{iid}").status_code))

    # 4. A 搜 B 独有的词
    head(4, "A 检索 B 的独有正文 → 搜不到")
    r = a.post(f"{BASE}/api/chat",
               json={"question": "RoBERTa 的 dynamic masking 训练策略是什么？"})
    hits = r.json().get("sources") or r.json().get("citations") or []
    ids = {h.get("paper_id") for h in hits}
    print(f"  命中 paper_id 集合 = {ids}")
    check("没有一行来自 B 的论文", pb not in ids, str(ids))
    check("只可能命中 A 自己的", ids <= {pa}, str(ids))

    # 5. A 清空文库，B 不受影响
    head(5, "A 清空文库，B 数据完好")
    r = a.delete(f"{BASE}/api/papers")
    print(f"  A 清空 → {r.status_code} {r.json()}")
    la2 = [p["id"] for p in a.get(f"{BASE}/api/papers").json()["papers"]]
    lb2 = [p["id"] for p in b.get(f"{BASE}/api/papers").json()["papers"]]
    check("A 剩 0 篇", len(la2) == 0, str(la2))
    check("B 的那篇还在", pb in lb2, str(lb2))
    check("B 的上传目录还在", (DATA / "users" / ub["id"] / "uploads").exists())

    # 6. 六组密码样例
    head(6, "密码规则 6 组样例")
    samples = [("abc12345", True), ("abcdefg!", True), ("12345678", False),
               ("abc123@x", False), ("ab1!", False), ("password", False)]
    bad = []
    for i, (sample, should_pass) in enumerate(samples):
        acc = f"pw{i}_{stamp}@example.com"
        s = requests.Session()
        plant_code(acc)
        r = s.post(f"{BASE}/api/auth/register",
                   json={"account": acc, "code": "123456",
                         "password": sample, "role": "student"})
        got = r.status_code == 200
        mark = "✅" if got else "❌"
        print(f"  {sample:12} {mark}  {r.status_code} "
              f"{'' if got else r.json().get('detail', '')}")
        if got != should_pass:
            bad.append(sample)
    check("6 组全部符合预期", not bad, str(bad))

    # 7. 游客上传后退出 → DB 计数 0 + 目录不存在
    head(7, "游客退出后数据真删（DB + 磁盘）")
    g = requests.Session()
    gu = g.post(f"{BASE}/api/auth/guest").json()["user"]
    gid = gu["id"]
    gpdf = ROOT / "data" / "uploads" / "1810.04805.pdf"
    gpid = upload(g, gpdf)
    gdir = DATA / "users" / gid
    n_before = len(list(gdir.rglob("*")))
    print(f"  游客 {gid} 上传 {gpid}，目录内 {n_before} 个文件")
    out = g.post(f"{BASE}/api/auth/logout").json()
    print(f"  logout → {json.dumps(out, ensure_ascii=False)}")
    conn = sqlite3.connect(DB, timeout=30)
    try:
        p = conn.execute("SELECT COUNT(*) FROM papers WHERE user_id=?",
                         (gid,)).fetchone()[0]
        c = conn.execute("SELECT COUNT(*) FROM chunks WHERE user_id=?",
                         (gid,)).fetchone()[0]
        u = conn.execute("SELECT COUNT(*) FROM users WHERE id=?",
                         (gid,)).fetchone()[0]
    finally:
        conn.close()
    check("papers 行数 0", p == 0, str(p))
    check("chunks 行数 0", c == 0, str(c))
    check("用户行已删", u == 0, str(u))
    check("用户目录不存在", not gdir.exists(), str(gdir))
    check("退出后旧 cookie 失效",
          g.get(f"{BASE}/api/papers").status_code == 401)

    # 8. 并发注册同一账号：绝不能出现两个账号
    head(8, "并发注册同一账号 → 只有一个成功")
    acc_c = f"race_{stamp}@example.com"
    plant_code(acc_c)
    plant_code(acc_c)
    results: list[int] = []
    bodies: list[str] = []
    lock = threading.Lock()

    def one() -> None:
        r = requests.post(f"{BASE}/api/auth/register",
                          json={"account": acc_c, "code": "123456",
                                "password": pw, "role": "other"})
        with lock:
            results.append(r.status_code)
            bodies.append(r.json().get("detail", ""))

    ts = [threading.Thread(target=one) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    print(f"  两次结果 = {sorted(results)}  失败理由 = {bodies}")
    check("恰好一次 200", sorted(results).count(200) == 1, str(results))
    # 输的那次可能是「已注册」(对方已提交) 或「验证码已使用」(同一码只能消费一次)，
    # 都是明确的 4xx —— 不接受 5xx，更不接受两次都 200。
    check("另一次是 409 或 400",
          sorted(results)[1] in (400, 409), str(results))
    conn = sqlite3.connect(DB, timeout=30)
    try:
        n = conn.execute("SELECT COUNT(*) FROM users WHERE account=?",
                         (acc_c,)).fetchone()[0]
    finally:
        conn.close()
    check("库里只有 1 个该账号", n == 1, str(n))

    # 顺序重试（拿到新码）必须稳定给 409
    plant_code(acc_c)
    r = requests.post(f"{BASE}/api/auth/register",
                      json={"account": acc_c, "code": "123456",
                            "password": pw, "role": "other"})
    print(f"  重发新码再注册 → {r.status_code} {r.json().get('detail', '')}")
    check("已存在账号注册返回 409", r.status_code == 409, str(r.status_code))

    # 9. 连续 6 次失败后第 7 次提示 15 分钟
    head(9, "登录失败 6 次后锁定 15 分钟")
    acc_d = f"lock_{stamp}@example.com"
    register(acc_d, pw)
    codes = []
    for i in range(7):
        r = requests.post(f"{BASE}/api/auth/login",
                          json={"account": acc_d, "password": "wrongpass1!"})
        codes.append(r.status_code)
        print(f"  第 {i + 1} 次 → {r.status_code} "
              f"{r.json().get('detail', '') if r.status_code != 200 else ''}")
    check("前 6 次 401", codes[:6] == [401] * 6, str(codes[:6]))
    check("第 7 次 429", codes[6] == 429, str(codes[6]))
    r7 = requests.post(f"{BASE}/api/auth/login",
                       json={"account": acc_d, "password": pw})
    check("锁定期内正确密码也被拒", r7.status_code == 429, str(r7.status_code))
    check("提示含「15 分钟」", "15" in r7.json().get("detail", ""),
          r7.json().get("detail", ""))

    print("\n" + "=" * 60)
    if FAIL:
        print(f"❌ 失败 {len(FAIL)} 项：")
        for f in FAIL:
            print("   -", f)
        sys.exit(1)
    print(f"✅ 4.11 第 1-9 条全部通过（第 10 条需 SMTP 凭据，未跑）")


if __name__ == "__main__":
    main()
