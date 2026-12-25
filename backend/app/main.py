"""后端主入口。启动：python -m uvicorn app.main:app --reload --port 8000"""
from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from .api.auth import router as auth_router
from .api.cache import router as cache_router
from .api.chat import router as chat_router
from .api.code import router as code_router
from .api.config import router as config_router
from .api.figures import router as figures_router
from .api.health import router as health_router
from .api.insights import router as insights_router
from .api.jobs import router as jobs_router
from .api.papers import _ensure_worker, router as papers_router
from .api.thumbnails import router as thumbnails_router
from .api.tracking import router as tracking_router
from .db import init_db
from .deps import origin_allowed
from .settings import CORS_ORIGINS, OAUTH_DEMO_ENABLED
from .services import embeddings, jobs, llm, nmt, purge, tracking, verify

app = FastAPI(title="科研小助手 Agent", version="0.1.0")
log = logging.getLogger("app.main")
# 压缩：列表响应 100KB+、检索响应带原文引用，不压缩时这些 JSON 占满了
# 带宽与序列化时间（阶段 4 压测：245KB → gzip 后约 20KB）。
# SSE 走 StreamingResponse，GZipMiddleware 不会缓冲它，进度推送不受影响。
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS,
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def csrf_guard(request, call_next):
    """所有非 GET 的 /api 请求都校验 Origin/Referer。

    改造前这个校验挂在 `get_current_user` 里，看着「一处收口」，实际漏掉了
    所有**匿名写接口**：`POST /api/auth/guest`、`/register`、`/login`、
    `/verify/send` 都不经过鉴权依赖，于是 `Origin: https://evil.example.com`
    能直接创建游客、发验证码（实测全部 200）。中间件按方法收口，与路由是否
    需要登录无关，才不会因为「新加了一个公开写接口」而重新开洞。
    """
    if request.method in ("POST", "PUT", "PATCH", "DELETE") \
            and request.url.path.startswith("/api/") \
            and not origin_allowed(request):
        from fastapi.responses import JSONResponse
        # 线上排查必须能回答「拦的是谁」：只回 403 而不记录来源，会让人以为是
        # 登录逻辑坏了。origin/host 都是请求方自己带的，不涉及任何凭据。
        log.warning("来源校验失败 %s %s origin=%r host=%r xfh=%r",
                    request.method, request.url.path,
                    request.headers.get("origin"),
                    request.headers.get("host"),
                    request.headers.get("x-forwarded-host"))
        return JSONResponse({"detail": "请求来源校验失败"}, status_code=403)
    return await call_next(request)


@app.on_event("startup")
def _start():
    init_db()
    # 演示扫码通道打开 = 放开「扫码即可建号」入口。start.bat 本地默认开它，
    # 但生产部署如果忘了删那一行，用户不会知道，日志里得有人喊一嗓子。
    if OAUTH_DEMO_ENABLED:
        log.warning(
            "OAUTH_DEMO_ENABLED=1：演示扫码通道已开启（本站自签身份、扫码即可建号），"
            "仅限本地演示；生产部署请删除或覆盖该开关")
    # 上次进程遗留的运行中任务：心跳超时则重排一次，超过次数标记 WORKER_LOST
    jobs.recover_lost()
    # 每个 uvicorn worker 起消费线程；重启后遗留任务无需等新上传即可续跑
    _ensure_worker()
    # 后台预热离线翻译模型（模型已烘进镜像时秒级完成；不阻塞服务启动）
    threading.Thread(target=nmt.warmup, daemon=True).start()
    # arXiv 动态追踪：按 TRACKING_INTERVAL_HOURS 周期刷新（多 worker 用 SQLite 租约去重）
    tracking.start_scheduler()
    # 游客兜底清理：启动扫一次 + 每 10 分钟一次（用户直接关浏览器不发登出请求）
    purge.start_scheduler()
    # 过期的「待确认重复」任务：临时 PDF 留着用户才能选并存/覆盖，
    # 但用户也可能永远不选。超过 24 小时就把文件清掉，避免磁盘被占满。
    threading.Thread(target=_cleanup_stale_jobs_loop, name="job-gc",
                     daemon=True).start()
    # 验证码表清理（3 天前的行没用了，留着只会让按账号查最近一条变慢）
    verify.purge_old()


def _cleanup_stale_jobs_loop() -> None:
    """定期回收过期任务的临时文件（启动后先跑一次，之后每小时一次）。"""
    import time
    while True:
        try:
            n = jobs.cleanup_stale_duplicates()
            if n:
                log.info("已清理 %d 个过期重复任务的临时文件", n)
        except Exception:  # pragma: no cover - 清理失败不能拖垮服务
            log.exception("清理过期任务临时文件失败")
        time.sleep(3600)


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "llm": llm.is_available(),
        "embedding": embeddings.provider_name(),
        "offline": not llm.is_available(),
    }


app.include_router(auth_router)
app.include_router(papers_router)
app.include_router(jobs_router)
app.include_router(health_router)
app.include_router(chat_router)
app.include_router(code_router)
app.include_router(config_router)
app.include_router(figures_router)
app.include_router(insights_router)
app.include_router(thumbnails_router)
app.include_router(tracking_router)
app.include_router(cache_router)
