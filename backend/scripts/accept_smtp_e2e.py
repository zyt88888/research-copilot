"""4.11 第 10 条的端到端验收：真发信 → 真收信 → 用信里的码注册成功。

为什么要这套：提示词要求「用真实邮箱收一次验证码完成注册」。在没有真实
SMTP 授权码的环境里，能证明的东西和不能证明的东西必须分清楚——

  能证明：进程真的发起了 STARTTLS 握手、做了 AUTH 认证、投递了完整 MIME
          （text + html 双版、主题、发件人、收件人），服务器真的收到了这
          封信，并且从信里取出的 6 位码能通过校验、错码会被拒。
  不能证明：公网投递（QQ/163 能不能收、会不会进垃圾箱）。
          这一段需要真实授权码，见 --real 模式与 README。

用法：
    python scripts/accept_smtp_e2e.py            # 本地加密 SMTP，全自动
    SMTP_HOST=... USER=... PASS=... python scripts/accept_smtp_e2e.py --real
"""
from __future__ import annotations

import argparse
import email
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from email.header import decode_header, make_header
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
REPO = BACKEND.parent
WORK = REPO / "data" / "smtp_e2e"
CERTS = WORK / "certs"
MAILDIR = WORK / "mail"
DBDIR = WORK / "db"
PORT = int(os.getenv("ACCEPT_PORT", "8055"))

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  PASS  {label}" + (f"  [{detail}]" if detail else ""))
    else:
        FAILED += 1
        print(f"  FAIL  {label}" + (f"  [{detail}]" if detail else ""))


def step(n: int, title: str) -> None:
    print(f"\n[{n}] {title}")


# --------------------------------------------------------------------- HTTP
def call(path: str, method: str = "GET", body: dict | None = None,
         cookie: str | None = None) -> tuple[int, object]:
    url = f"http://127.0.0.1:{PORT}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, raw


def wait_up(timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            code, _ = call("/api/health")
            if code == 200:
                return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


# --------------------------------------------------------------------- 证书
def ensure_cert() -> tuple[Path, Path]:
    CERTS.mkdir(parents=True, exist_ok=True)
    cert, key = CERTS / "cert.pem", CERTS / "key.pem"
    if cert.exists() and key.exists():
        return cert, key
    # SAN 必须带 127.0.0.1：客户端用 ssl.create_default_context() 校验证书，
    # 只写 CN=localhost 而没有 SAN 的证书过不了现代 OpenSSL 的主机名校验
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert), "-days", "3",
        "-subj", "//CN=localhost",
        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
    ], check=True, capture_output=True)
    return cert, key


# --------------------------------------------------------------------- 解析
def pick_code(raw: str) -> tuple[str, str, str, list[str]]:
    """从原始 MIME 里取：主题、发件人、纯文本正文、备选部分类型。"""
    msg = email.message_from_string(raw)
    subject = str(make_header(decode_header(msg.get("Subject", ""))))
    sender = str(msg.get("From", ""))
    parts = [p.get_content_type() for p in msg.walk() if p.get_content_maintype() != "multipart"]
    text = ""
    for part in msg.walk():
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", "replace")
            break
    m = re.search(r"(?<!\d)(\d{6})(?!\d)", subject) or re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    return (m.group(1) if m else ""), subject, sender, parts


def find_mail(deadline: float = 20.0) -> Path | None:
    end = time.time() + deadline
    while time.time() < end:
        files = sorted(MAILDIR.glob("*.eml"))
        if files:
            return files[-1]
        time.sleep(0.3)
    return None


# --------------------------------------------------------------------- 主流程
def main() -> int:
    global PORT
    ap = argparse.ArgumentParser(description="4.11 第 10 条 SMTP 端到端验收")
    ap.add_argument("--real", action="store_true",
                    help="用环境里的真实 SMTP 凭据（SMTP_HOST/USER/PASSWORD），不启本地收信服务")
    ap.add_argument("--port", type=int, default=int(os.getenv("ACCEPT_PORT", "8055")))
    args = ap.parse_args()
    PORT = args.port

    for d in (MAILDIR, DBDIR):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)

    sys.path.insert(0, str(BACKEND / "scripts"))
    srv = None
    proc = None
    env = dict(os.environ)

    if args.real:
        need = ["SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"]
        missing = [k for k in need if not os.getenv(k)]
        if missing:
            print("--real 需要这些环境变量：" + ", ".join(missing))
            return 2
        print(f"真实 SMTP 模式：{os.getenv('SMTP_HOST')}:{os.getenv('SMTP_PORT', '465')}"
              f" 发件人 {os.getenv('SMTP_USER')}")
    else:
        import fake_smtp
        cert, key = ensure_cert()
        # 端口交给系统分配：写死端口最容易被上一次没退干净的进程占住，
        # 而 Windows 的 SO_REUSEADDR 会让新服务「绑定成功」但连接仍落到旧
        # 进程上——现象是每次都在 SMTP_TIMEOUT 秒后超时，极难看出来
        srv = fake_smtp.serve("127.0.0.1", 0, MAILDIR, cert, key)
        smtp_port = srv.server_address[1]
        # SSL_CERT_FILE 让 Python 的 create_default_context() 信任自签证书，
        # 这样 mailer.py 一个字都不用改就能跑真 TLS
        env.update({
            "SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(smtp_port),
            "SMTP_USER": "no-reply@local.test", "SMTP_PASSWORD": "fake-auth-code",
            "SSL_CERT_FILE": str(cert),
        })
        print(f"本地加密 SMTP：127.0.0.1:{smtp_port}（自签证书 STARTTLS，密钥仅本次用）")

    env.update({
        "DATA_DIR": str(DBDIR),
        "SMTP_FROM_NAME": "科研小助手",
        "SMTP_TIMEOUT": "15",
        "PYTHONIOENCODING": "utf-8",
    })

    log = (WORK / "backend.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "info"],
        cwd=str(BACKEND), env=env, stdout=log, stderr=subprocess.STDOUT)

    account = f"smtp.e2e.{int(time.time())}@qq.com"
    password = "abc12345"
    try:
        if not wait_up():
            print("后端没起来，日志尾部：")
            print((WORK / "backend.log").read_text(encoding="utf-8", errors="replace")[-2000:])
            return 3

        step(1, "通道探测：邮件可用、短信未配")
        code, ch = call("/api/auth/channels")
        assert isinstance(ch, dict)
        print(f"     {ch}")
        check("GET /api/auth/channels 返回 200", code == 200)
        check("email = true", ch.get("email") is True)
        check("sms = false（手机号必须置灰）", ch.get("sms") is False)
        check("sms_provider 为空", not ch.get("sms_provider"))

        step(2, f"请求验证码 → {account}")
        t0 = time.time()
        code, res = call("/api/auth/verify/send", "POST",
                         {"account": account, "purpose": "register"})
        cost = time.time() - t0
        print(f"     {code} {res}  ({cost:.2f}s)")
        check("POST /api/auth/verify/send 返回 200", code == 200, str(code))
        check("通道判定为 email", isinstance(res, dict) and res.get("channel") == "email")

        step(3, "SMTP 服务器真的收到了一封信")
        mail = find_mail()
        check("收件目录出现 .eml", mail is not None)
        if mail is None:
            print("     —— 没有邮件，后面的步骤无意义，提前结束")
            return 1
        raw = mail.read_text(encoding="utf-8")
        code_in_mail, subject, sender, parts = pick_code(raw)
        print(f"     文件 {mail.name}，{len(raw.encode())} 字节")
        print(f"     主题 {subject}")
        print(f"     发件人 {sender}")
        print(f"     收件人 {raw.split('To:', 1)[-1].splitlines()[0].strip() if 'To:' in raw else '?'}")
        print(f"     组成 {parts}")
        check("邮件主题含「科研小助手」", "科研小助手" in subject, subject)
        check("主题里带验证码", bool(code_in_mail), code_in_mail)
        expect_sender = os.getenv("SMTP_USER", "") if args.real else "no-reply@local.test"
        check("发件人是配置的账号", expect_sender in sender, sender)
        check("同时有 text/plain 与 text/html", "text/plain" in parts and "text/html" in parts)

        step(4, "反证：错验证码必须被拒（证明注册真的在校验这封信里的码）")
        wrong = "000000" if code_in_mail != "000000" else "111111"
        code, res = call("/api/auth/register", "POST",
                         {"account": account, "code": wrong,
                          "password": password, "role": "teacher"})
        print(f"     {code} {res}")
        check("错码注册被拒", code >= 400, f"HTTP {code}")

        step(5, "用信里取出的码完成注册")
        code, res = call("/api/auth/register", "POST",
                         {"account": account, "code": code_in_mail,
                          "password": password, "role": "teacher",
                          "display_name": "SMTP 实测"})
        print(f"     {code} {str(res)[:200]}")
        check("注册成功 200", code == 200, f"HTTP {code}")
        check("返回的用户账号一致",
              isinstance(res, dict) and (res.get("user") or {}).get("account") == account)

        step(6, "新账号能直接登录")
        code, res = call("/api/auth/login", "POST",
                         {"account": account, "password": password})
        print(f"     {code} {str(res)[:160]}")
        check("登录成功 200", code == 200, f"HTTP {code}")
        user = (res or {}).get("user") if isinstance(res, dict) else None
        check("身份是 teacher", (user or {}).get("role") == "teacher")

        step(7, "同一封邮件的码不能再用第二次")
        code, res = call("/api/auth/register", "POST",
                         {"account": f"another.{account}", "code": code_in_mail,
                          "password": password, "role": "teacher"})
        check("换账号复用同一个码被拒", code >= 400, f"HTTP {code}")

        step(8, "邮件原文（text/plain 部分）")
        body = ""
        msg = email.message_from_string(raw)
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                body = (part.get_payload(decode=True) or b"").decode(
                    part.get_content_charset() or "utf-8", "replace")
                break
        for line in body.strip().splitlines():
            print("     | " + line)

        print(f"\n{'=' * 60}")
        print(f"结果：{PASSED} passed / {FAILED} failed")
        if not args.real:
            print("说明：本次为本地加密 SMTP，覆盖 STARTTLS/AUTH/MIME/取码/注册全链路；")
            print("      公网投递（QQ·163 能否真实收到）仍需真实授权码，用 --real 补跑。")
        return 0 if FAILED == 0 else 1
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        if srv:
            srv.shutdown()
        log.close()


if __name__ == "__main__":
    raise SystemExit(main())
