"""arXiv 动态追踪与个性化推荐接口（赛题模块四）。

阶段 B 的改动集中在「归属从会话取」：`user_id` 不再出现在 query string 与
请求体里（提示词 4.2 硬约束 4）。阶段 B 前这里是 `user_id: str = "default"`
和 `user_id: str = "default"` 出现在 FeedbackBody —— 任何人都能靠改请求体
读写别人的点赞记录，推荐的个性化画像也会串到别人身上。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..deps import get_current_user
from ..services import tracking

router = APIRouter(prefix="/api/tracking", tags=["tracking"])


class RefreshBody(BaseModel):
    queries: list[str] | None = None
    limit: int = 12


class FeedbackBody(BaseModel):
    track_id: str
    vote: int
    # 刻意不接受 user_id：归属只从会话取，传了也会被忽略


@router.get("")
def list_(limit: int = 30, user: dict = Depends(get_current_user)):
    """按相关度 + 代码可用性 + 个人反馈排序的推荐列表。"""
    return tracking.list_tracks(user["id"], limit=max(1, min(limit, 100)))


@router.get("/status")
def status(user: dict = Depends(get_current_user)):
    return tracking.status(user["id"])


@router.post("/refresh")
def refresh(body: RefreshBody | None = None,
            user: dict = Depends(get_current_user)):
    """立即抓取 arXiv 最新论文；queries 为空时按本地文献库自动提炼主题。"""
    body = body or RefreshBody()
    res = tracking.refresh(user["id"], queries=body.queries,
                           limit_per_query=max(1, min(body.limit, 30)))
    if res.get("status") == "error":
        raise HTTPException(status_code=502, detail=res.get("message"))
    return res


@router.post("/feedback")
def feedback(body: FeedbackBody, user: dict = Depends(get_current_user)):
    """点赞 / 踩 / 取消（vote=1 / -1 / 0）。"""
    return tracking.set_feedback(user["id"], body.track_id, body.vote)


@router.delete("")
def clear(user: dict = Depends(get_current_user)):
    """清空该用户的 arXiv 追踪记录（含点赞/踩反馈）。"""
    return {"ok": True, "deleted": tracking.clear_tracks(user["id"])}


@router.delete("/{track_id}")
def delete(track_id: str, user: dict = Depends(get_current_user)):
    if not tracking.delete_track(user["id"], track_id):
        raise HTTPException(status_code=404, detail="追踪记录不存在或已删除")
    return {"ok": True, "track_id": track_id}


@router.post("/{track_id}/add")
def add(track_id: str, user: dict = Depends(get_current_user)):
    """把追踪到的 arXiv 论文下载并入库到当前用户。"""
    res = tracking.add_to_library(user["id"], track_id)
    if res.get("error"):
        raise HTTPException(status_code=404, detail=res["error"])
    if res.get("status") == "duplicate":
        raise HTTPException(status_code=409, detail=res.get("suggestion") or "内容重复")
    return res
