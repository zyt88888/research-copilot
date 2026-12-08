"""论文封面缩略图 API：生成封面 / 直出图片。

两个接口都必须过鉴权（提示词 4.9 第 8 条）：阶段 B 前 `/img/{name}` 只要知道
文件名就能拿到任意用户的封面——文件名是 `{paper_id}_cover.png`，而 paper_id
会出现在 URL、日志、截图里，等于半个公开值。

现在图片落在 `data/users/{user_id}/thumbnails/`，且 `/img/{name}` 只在
**当前用户自己的目录**里找。拿了 A 的 cookie 请求 B 的文件名 → 404。
"""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from ..deps import get_current_user
from ..services import store, thumbnails
from ..settings import DATA_DIR

router = APIRouter(prefix="/api/thumbnails", tags=["thumbnails"])

IMG_NAME_RE = re.compile(r"^[\w\-]+_cover\.png$")


@router.get("/{paper_id}")
def get_cover(paper_id: str, force: bool = False,
              user: dict = Depends(get_current_user)):
    """触发封面生成（如已生成直接返回路径）。非本人论文一律 404。"""
    if not re.match(r"^[\w\-]{1,40}$", paper_id):
        raise HTTPException(400, "paper_id 格式不合法")
    if not store.paper_meta(user["id"], paper_id, columns="id"):
        raise HTTPException(404, "论文不存在")
    out = thumbnails.generate(user["id"], paper_id, force=force)
    if not out:
        raise HTTPException(404, "封面生成失败（原始 PDF 不在本地或解析异常）")
    return {"ok": True, "image_url": f"/api/thumbnails/img/{out.name}"}


@router.get("/img/{name}")
def serve_cover(name: str, user: dict = Depends(get_current_user)):
    """直出封面图片：只查当前用户目录，文件名白名单防目录穿越。"""
    if not IMG_NAME_RE.match(name):
        raise HTTPException(400, "文件名不合法")
    p = thumbnails.thumb_dir(user["id"]) / name
    if not p.is_file():
        # 存量封面还在老的全局目录里：仅当文件名对应的论文属于当前用户时才回源
        legacy = Path(DATA_DIR) / "thumbnails" / name
        paper_id = name[: -len("_cover.png")]
        if legacy.is_file() and store.paper_meta(user["id"], paper_id, columns="id"):
            return FileResponse(legacy, media_type="image/png")
        raise HTTPException(404, "封面不存在，请先 GET /api/thumbnails/{paper_id}")
    return FileResponse(p, media_type="image/png")
