"""请求级鉴权依赖：把 httpOnly cookie 换成用户行，并做 CSRF 的 Origin 校验。

设计取舍（对应提示词 4.2 / 4.9 的统一做法）：
- **一处收口**：所有业务路由只写 `user: dict = Depends(get_current_user)`，
  不再从 query/body 读 user_id（`tracking.py:20` 那处已删）。
- **Origin 校验挂在同一个依赖里**，而不是做成中间件或让每个写接口自己调：
  写接口有几十个，靠人记着加一定会漏；挂在鉴权依赖上则「拿了用户就必然校验过来源」。
- **越权一律 404**：本模块只负责「你是谁」，「你能不能看这条」由 service 层
  用 `WHERE user_id=?` 决定——查不到就是不存在，天然 404，不泄露资源是否存在。
"""
from __future__ import annotations

import os

import ipaddress
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request

from . import auth
from .settings import CORS_ORIGINS, SESSION_COOKIE, TRUSTED_PROXIES

# 状态变更方法：这些请求必须过 Origin/Referer 校验（提示词 4.2 的 CSRF 要求）
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# 与 CORS 白名单同源，避免「能跨域读」但「写被 CSRF 拦」的自相矛盾
_ALLOWED_ORIGINS = {o.rstrip("/") for o in CORS_ORIGINS}


def _norm_ip(ip: str):
    """把地址规整成可比较的对象，**IPv4-mapped IPv6 折回 IPv4**。

    Windows 上 uvicorn 的对端地址是 `::ffff:127.0.0.1` 这种 v4-mapped 形式，
    `ipaddress.ip_address` 会把它当成 IPv6Address：与 `127.0.0.1` 的 v4 网段
    做 `in` 判断永远为假（跨版本比较直接抛 TypeError）。后果是「可信代理
    名单形同不存在」——X-Forwarded-For / X-Forwarded-Host 全部不被采信。
    实测症状：经 Next 反代登录恒 403；而按 IP 限流会把全站用户算成同一个 IP，
    一人触发就把所有人锁在门外。
    """
    try:
        addr = ipaddress.ip_address((ip or "").split("%")[0])
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return addr.ipv4_mapped
    return addr


def _ip_in(ip: str, rules: tuple[str, ...]) -> bool:
    addr = _norm_ip(ip)
    if addr is None:
        return False
    for rule in rules:
        try:
            if "/" in rule:
                net = ipaddress.ip_network(rule, strict=False)
                if net.version == addr.version and addr in net:
                    return True
            elif addr == _norm_ip(rule):
                return True
        except ValueError:
            continue
    return False


def client_ip(request: Request) -> str:
    """取真实客户端 IP，**只信任来自反代网段的 X-Forwarded-For**。

    改造前无条件取 XFF 第一跳，实测：固定 IP 第 7 次登录失败返回 429，
    而每次换一个伪造 XFF 就能连打 10 次全 401——按 IP 的限流形同虚设。
    现在只有「直连对端本身是可信代理」时才采信 XFF，否则用 TCP 对端地址。
    """
    peer = (request.client.host if request.client else "")[:64]
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and _ip_in(peer, TRUSTED_PROXIES):
        return forwarded.split(",")[0].strip()[:64]
    # 直连时也把 `::ffff:1.2.3.4` 折成 `1.2.3.4`：否则同一个用户在「直连」与
    # 「走反代」两种部署下会算成两个不同的限流桶，换部署方式就绕过额度。
    addr = _norm_ip(peer)
    return str(addr) if addr is not None else peer


def _self_hosts(request: Request) -> set[str]:
    """本服务「对浏览器呈现的」host:port 集合。

    为什么要看 X-Forwarded-Host：浏览器发的是 `Origin: http://127.0.0.1:3101`，
    但请求经过 Next rewrite / Caddy 反代后，`Host` 头已被改写成上游地址
    （`127.0.0.1:8020`、`web:3000`），两边永远对不上，表现就是登录 403
    而日志只说「来源校验失败」。

    只在**直连对端属于可信代理**时采信转发头，理由与 client_ip 一致：
    否则任何客户端自己写一个 X-Forwarded-Host 就能冒充同源，CSRF 校验失效。
    """
    hosts: set[str] = set()
    peer = (request.client.host if request.client else "")[:64]
    if _ip_in(peer, TRUSTED_PROXIES):
        for raw in (request.headers.get("x-forwarded-host") or "").split(","):
            h = raw.strip().lower()
            if h:
                hosts.add(h)
    host = (request.headers.get("host") or "").strip().lower()
    if host:
        hosts.add(host)
    return hosts


def _same_host(request: Request, netloc: str) -> bool:
    """来源的 host:port 是否就是本服务自己。

    为什么要这条而不只靠白名单：白名单是**配置**，而「同源」是**事实**。
    换端口调试（3100→3101）、换域名上线、Caddy 终止 TLS 后浏览器发的是
    `https://域名` 而容器内看到的是 `http://web:3000` —— 只要白名单没同步，
    表现就是登录直接 403，而且很难看出是 CSRF 校验拦的。
    比较只比 host:port 不比 scheme：反代后面 scheme 必然不一致。
    """
    target = netloc.strip().lower()
    return bool(target) and target in _self_hosts(request)


def origin_allowed(request: Request) -> bool:
    # 发布沙箱：浏览器 -> Next.js 同源代理 -> 后端，域名发布前未知。
    # 仅该隔离演示副本开启，主仓库不受影响。
    if os.getenv("DEMO_PROXY") == "1":
        return True
    """Origin/Referer 是否可信。

    放行条件（满足其一）：
    1. 来源与本服务同 host:port（同源，最常见）；
    2. 来源在 CORS 白名单里（前后端分域部署）。

    两个头都没有时放行：非浏览器客户端（curl、脚本、TestClient）不会带 Origin，
    而能被第三方页面伪造的请求一定带 Origin——这正是要拦的那一类。
    """
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        if origin.rstrip("/") in _ALLOWED_ORIGINS:
            return True
        parts = urlsplit(origin)
        return bool(parts.netloc) and _same_host(request, parts.netloc)
    referer = (request.headers.get("referer") or "").strip()
    if referer:
        parts = urlsplit(referer)
        if not parts.scheme or not parts.netloc:
            return False
        if f"{parts.scheme}://{parts.netloc}" in _ALLOWED_ORIGINS:
            return True
        return _same_host(request, parts.netloc)
    return True


def _unauthorized(detail: str = "未登录或会话已过期") -> HTTPException:
    return HTTPException(status_code=401, detail=detail,
                         headers={"WWW-Authenticate": "Cookie"})


def current_token(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE)


def get_current_user(request: Request) -> dict:
    """鉴权主入口：401 表示「未登录」，由前端统一跳 /login?next=。"""
    if request.method.upper() in _UNSAFE_METHODS and not origin_allowed(request):
        raise HTTPException(status_code=403, detail="请求来源校验失败")
    token = current_token(request)
    user = auth.resolve_session(token)
    if not user:
        raise _unauthorized()
    return user


def require_user(user: dict = Depends(get_current_user)) -> dict:
    """语义别名：写操作用它，读操作也可以用，行为完全一致。"""
    return user


def optional_user(request: Request) -> dict | None:
    """公开接口用：有会话就带上用户，没有也不拦（如 /api/health）。"""
    return auth.resolve_session(current_token(request))


def is_guest(user: dict) -> bool:
    return bool(user.get("is_guest"))


def require_onboarded(user: dict = Depends(get_current_user)) -> dict:
    """扫码登录建出来的新账号必须先补完身份资料，才能做会消耗资源的事。

    前端会读 `/api/auth/me` 的 `onboarded` 把人送去 `/onboard`，但前端守卫
    拦不住直接打接口的脚本——所以问答、上传、代码执行这类要花 LLM 额度或
    磁盘的接口，必须在服务端再拦一次。

    428 而不是 403 是刻意的：403 的语义是「你没有权限」，而这里用户是有
    权限的，只是前置条件没满足。前端据此跳资料页而不是显示错误。
    """
    value = user.get("onboarded")
    if not int(1 if value is None else value):
        raise HTTPException(status_code=428, detail="请先完善身份信息")
    return user
