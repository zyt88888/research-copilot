"""最小 SMTP 收信服务，只为把「发验证码」这条链路真跑一遍。

为什么自己写而不是装 aiosmtpd：项目刻意不引第三方包（提示词 4.6 的要求），
验收脚本也不该为了跑一次就往环境里塞依赖。这里只需要 EHLO / STARTTLS /
AUTH / DATA 四件事，一百多行够了。

它**不是**邮件服务器：只收不发、不校验收件人、不转发。收下的原始报文按
连接写成 `<n>.eml`，验收脚本从里面取验证码。

刻意做对的两个细节：
- STARTTLS 前不宣称 AUTH，逼客户端先加密再认证（跟真实服务商一致）；
- TLS 之后必须重建 rfile/wfile，否则还在用明文的文件对象，握手完就读不到
  后续命令——这是自己写 SMTP 最常见的一个坑。
"""
from __future__ import annotations

import argparse
import base64
import os
import socket
import socketserver
import ssl
import sys
import threading
from pathlib import Path

CONNECTIONS = 0
_LOCK = threading.Lock()


class Handler(socketserver.StreamRequestHandler):
    out_dir: Path
    tls_context: ssl.SSLContext | None = None

    # ------------------------------------------------------------- 小工具
    def say(self, text: str) -> None:
        self.wfile.write((text + "\r\n").encode())
        self.wfile.flush()

    def readline(self) -> str:
        raw = self.rfile.readline(65536)
        return raw.decode("utf-8", "replace").rstrip("\r\n")

    def auth_ok(self, payload_b64: str) -> bool:
        """AUTH PLAIN：base64(\\0user\\0pass)。这里不校验凭据，只看格式。"""
        try:
            raw = base64.b64decode(payload_b64).decode("utf-8", "replace")
            parts = raw.split("\x00")
            self.user = parts[1] if len(parts) > 1 else ""
            return len(parts) >= 3
        except Exception:
            return False

    # ------------------------------------------------------------- 主循环
    def handle(self) -> None:
        self.user = ""
        self.rcpt = ""
        self.is_tls = False
        self.say("220 fake-smtp ready")
        while True:
            try:
                line = self.readline()
            except (ConnectionError, socket.timeout):
                return
            if not line:
                return
            cmd, _, rest = line.partition(" ")
            verb = cmd.upper()

            if verb == "EHLO":
                # 明文阶段只公告 STARTTLS，加密后才公告 AUTH——跟真实服务商
                # 一个脾气，也顺手验证「先加密再认证」这条不能被绕开。
                # 多行响应的最后一行必须用 `250 `（空格）收尾，全用 `250-`
                # 客户端会一直等下一行，直到超时——这坑踩过一次。
                feats = ["fake-smtp", "SIZE 52428800", "8BITMIME"]
                if self.tls_context and not self.is_tls:
                    feats.append("STARTTLS")
                else:
                    feats.append("AUTH PLAIN LOGIN")
                for f in feats[:-1]:
                    self.say("250-" + f)
                self.say("250 " + feats[-1])
            elif verb == "HELO":
                self.say("250 fake-smtp")
            elif verb == "STARTTLS":
                if not self.tls_context:
                    self.say("454 TLS not available")
                    continue
                self.say("220 2.0.0 Ready to start TLS")
                try:
                    self.connection = self.tls_context.wrap_socket(
                        self.connection, server_side=True)
                except ssl.SSLError as exc:
                    sys.stderr.write(f"[fake-smtp] TLS 握手失败: {exc}\n")
                    return
                # 必须重建文件对象，否则还在读明文那一层
                self.rfile = self.connection.makefile("rb", self.rbufsize)
                self.wfile = self.connection.makefile("wb", self.wbufsize)
                self.is_tls = True
            elif verb == "AUTH":
                mech, _, payload = rest.partition(" ")
                mech = mech.upper()
                if mech == "PLAIN":
                    if not payload.strip():
                        self.say("334 ")
                        payload = self.readline()
                    self.say("235 2.7.0 Authentication successful"
                             if self.auth_ok(payload.strip())
                             else "535 5.7.8 Authentication failed")
                elif mech == "LOGIN":
                    self.say("334 VXNlcm5hbWU6")          # "Username:"
                    user = base64.b64decode(self.readline() or "").decode("utf-8", "replace")
                    self.say("334 UGFzc3dvcmQ6")          # "Password:"
                    pwd = base64.b64decode(self.readline() or "").decode("utf-8", "replace")
                    self.user = user
                    self.say("235 2.7.0 Authentication successful"
                             if user and pwd else "535 5.7.8 Authentication failed")
                else:
                    self.say("504 5.5.4 Unrecognized authentication type")
            elif verb == "MAIL":
                self.say("250 2.1.0 Ok")
            elif verb == "RCPT":
                self.rcpt = rest.split(":", 1)[-1].strip(" <>")
                self.say("250 2.1.5 Ok")
            elif verb == "DATA":
                self.say("354 End data with <CR><LF>.<CR><LF>")
                chunks: list[str] = []
                while True:
                    ln = self.readline()
                    if ln == ".":
                        break
                    # 透明传输：行首的 .. 还原成 .
                    chunks.append(ln[1:] if ln.startswith("..") else ln)
                self.save("\r\n".join(chunks))
                self.say("250 2.0.0 Ok: queued")
            elif verb == "RSET":
                self.say("250 2.0.0 Ok")
            elif verb == "NOOP":
                self.say("250 2.0.0 Ok")
            elif verb == "QUIT":
                self.say("221 2.0.0 Bye")
                return
            else:
                self.say("502 5.5.2 Command not implemented")

    def save(self, message: str) -> None:
        global CONNECTIONS
        with _LOCK:
            CONNECTIONS += 1
            idx = CONNECTIONS
        path = self.out_dir / f"{idx:03d}.eml"
        # newline="" 保留原样的 CRLF：默认的通用换行转换会把已有 "\r\n"
        # 里的 "\n" 再翻一次，落成 "\r\r\n"，.eml 拿邮件客户端打开就乱行
        with path.open("w", encoding="utf-8", newline="") as fp:
            fp.write(message)
        sys.stderr.write(f"[fake-smtp] 收到第 {idx} 封 -> {path.name} "
                         f"({len(message)} 字节, rcpt={self.rcpt})\n")
        sys.stderr.flush()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(host: str, port: int, out_dir: Path, cert: Path | None, key: Path | None) -> Server:
    out_dir.mkdir(parents=True, exist_ok=True)
    Handler.out_dir = out_dir
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        Handler.tls_context = ctx
    srv = Server((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main() -> int:
    ap = argparse.ArgumentParser(description="最小 SMTP 收信服务（验收用）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=2525)
    ap.add_argument("--out", default="data/smtp_e2e/mail")
    ap.add_argument("--cert")
    ap.add_argument("--key")
    args = ap.parse_args()
    cert = Path(args.cert) if args.cert else None
    key = Path(args.key) if args.key else None
    srv = serve(args.host, args.port, Path(args.out), cert, key)
    scheme = "STARTTLS" if cert else "明文"
    print(f"fake-smtp 监听 {args.host}:{args.port}（{scheme}），收件目录 {args.out}",
          flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    os.makedirs("data", exist_ok=True)
    raise SystemExit(main())
