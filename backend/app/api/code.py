"""代码执行沙箱接口：/api/code/run 与产物下载。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..deps import get_current_user, require_onboarded
from ..services import codeexec, ratelimit
from ..settings import CODE_RUNS_PER_HOUR

router = APIRouter(prefix="/api/code", tags=["code"])


class CodeReq(BaseModel):
    code: str
    timeout: int = 20


@router.post("/run")
def run(req: CodeReq, user: dict = Depends(require_onboarded)):
    """执行一段 Python（pandas/numpy/scipy/matplotlib 可用），返回 stdout 与图片产物。

    每人每小时限次：沙箱是**真起子进程**跑 numpy/pandas，一次几十到几百 MB
    内存，不限额的话一个脚本循环就能把机器打满（游客尤其危险）。
    """
    ok, retry = ratelimit.hit(f"code:{user['id']}", CODE_RUNS_PER_HOUR, 3600)
    if not ok:
        raise HTTPException(status_code=429,
                            detail=f"代码执行次数已达上限，请 {retry} 秒后再试")
    res = codeexec.run_code(user["id"], req.code,
                            timeout=max(3, min(req.timeout, 30)))
    return res


@router.get("/artifact/{name}")
def artifact(name: str, user: dict = Depends(get_current_user)):
    p = codeexec.artifact_path(user["id"], name)
    if not p:
        raise HTTPException(status_code=404, detail="产物不存在")
    return FileResponse(p)
