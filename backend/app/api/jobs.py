"""统一任务接口：任意 worker 都能查到同一份进度（替代进程内字典）。"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse, StreamingResponse

from ..deps import get_current_user
from ..services import jobs

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("")
def list_jobs(limit: int = 50, status: str | None = None,
              user: dict = Depends(get_current_user)):
    return {"jobs": [jobs.public(j) for j in jobs.list_jobs(user["id"], limit, status)]}


@router.get("/{job_id}")
def status(job_id: str, user: dict = Depends(get_current_user)):
    job = jobs.get_owned(user["id"], job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return jobs.public(job)


@router.get("/{job_id}/events")
def events(job_id: str, user: dict = Depends(get_current_user)):
    """SSE 进度；SSE 不可用时前端自动退化为轮询（见 web/lib/http.ts）。

    归属在建立流之前校验一次：非本人直接 404，不会开出一条「一直推别人进度」的流。
    """
    if not jobs.get_owned(user["id"], job_id):
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    uid = user["id"]

    def stream():
        last = None
        ticks = 0
        for _ in range(1800):  # 上限 30 分钟；解析本身可能较慢，但不伪造进度
            job = jobs.get_owned(uid, job_id)
            if not job:
                yield ("event: error\ndata: "
                       + json.dumps({"detail": "任务不存在或已过期"}, ensure_ascii=False)
                       + "\n\n")
                return
            view = jobs.public(job)
            payload = json.dumps(view, ensure_ascii=False)
            if payload != last:
                yield f"event: progress\ndata: {payload}\n\n"
                last = payload
            if view["status"] in jobs.TERMINAL:
                yield f"event: done\ndata: {payload}\n\n"
                return
            time.sleep(1)
            ticks += 1
            if ticks % 15 == 0:
                # 注释帧：进度长时间不变时维持连接，前端无 data 行会安全忽略
                yield ": keep-alive\n\n"
        yield ("event: error\ndata: "
               + json.dumps({"detail": "进度订阅超时，请稍后刷新查看"}, ensure_ascii=False)
               + "\n\n")

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform",
                                      "X-Accel-Buffering": "no"})


@router.get("/{job_id}/log")
def log(job_id: str, user: dict = Depends(get_current_user)):
    job = jobs.get_owned(user["id"], job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    path = jobs.log_path(job_id)
    if not path.is_file():
        return PlainTextResponse("暂无错误日志（任务未失败）")
    return PlainTextResponse(path.read_text(encoding="utf-8", errors="replace"))


@router.delete("/{job_id}")
def remove(job_id: str, purge: bool = False,
           user: dict = Depends(get_current_user)):
    """cancel（保留记录）/ purge（清除记录并删除临时 PDF）。"""
    old = jobs.get_owned(user["id"], job_id)
    if not old:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    job = (jobs.delete(user["id"], job_id, remove_file=True) if purge
           else jobs.cancel(user["id"], job_id))
    return {"ok": True, "job": jobs.public(job) if job else None}
