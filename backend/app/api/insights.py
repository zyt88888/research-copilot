"""学术洞察接口：复现性评估与相关推荐。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import get_current_user
from ..services import insights

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.get("/reproducibility")
def reproducibility(paper_id: str, user: dict = Depends(get_current_user)):
    """抽取论文中的 GitHub 仓库并评估可复现性。非本人论文 → 404。"""
    res = insights.reproducibility(user["id"], paper_id)
    if res.get("error"):
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@router.get("/recommend")
def recommend(paper_id: str, top_k: int = 5,
              user: dict = Depends(get_current_user)):
    """按当前论文的标题+摘要推荐库内相似论文（只在该用户自己的库里找）。"""
    res = insights.recommend(user["id"], paper_id, top_k=max(1, min(top_k, 10)))
    if res.get("error"):
        raise HTTPException(status_code=404, detail=res["error"])
    return res
