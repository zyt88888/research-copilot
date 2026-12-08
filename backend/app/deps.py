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

from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request

from . import auth
from .settings import CORS_ORIGINS, SESSION_COOKIE

# 状态变更方法：这些请求必须过 Origin/Referer 校验（提示词 4.2 的 CSRF 要求）
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# 与 CORS 白名单同源，避免「能跨域读」但「写被 CSRF 拦」的自相矛盾
_ALLOWED_ORIGINS = {o.rstrip("/") for o in CORS_ORIGINS}


def client_ip(request: Request) -> str:
    """取真实客户端 IP：反向代理场景优先 X-Forwarded-For 的第一跳。"""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def origin_allowed(request: Request) -> bool:
    """Origin/Referer 是否在白名单内。

    两个头都没有时放行：非浏览器客户端（curl、脚本、TestClient）不会带 Origin，
    而能被第三方页面伪造的请求一定带 Origin——这正是要拦的那一类。
    """
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        return origin.rstrip("/") in _ALLOWED_ORIGINS
    referer = (request.headers.get("referer") or "").strip()
    if referer:
        parts = urlsplit(referer)
        if not parts.scheme or not parts.netloc:
            return False
        return f"{parts.scheme}://{parts.netloc}" in _ALLOWED_ORIGINS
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
