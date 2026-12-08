"""派生缓存清理：图表 / 中文译文 / 封面缩略图。

按用户清理（提示词 4.9 第 8 条的同一原则）：阶段 B 前 `POST /api/cache/clear`
会清掉**所有用户**的图与封面，还 `DELETE FROM translations` 全表删除。
现在只清当前用户目录下与自己名下的译文行。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from ..db import get_conn
from ..deps import get_current_user
from ..services import figures, thumbnails

router = APIRouter(prefix="/api/cache", tags=["cache"])

KINDS = {"figures", "translations", "thumbnails"}


def _clear_files(directory: Path) -> dict:
    directory = Path(directory)
    if not directory.is_dir():
        return {"files": 0, "bytes": 0}
    count = size = 0
    for f in directory.iterdir():
        if f.is_file():
            try:
                size += f.stat().st_size
                f.unlink()
                count += 1
            except OSError:
                pass
    return {"files": count, "bytes": size}


@router.post("/clear")
def clear(kind: str, user: dict = Depends(get_current_user)):
    kind = kind.strip().lower()
    if kind not in KINDS:
        raise HTTPException(
            status_code=400,
            detail=f"kind 必须是 figures / translations / thumbnails 之一，收到：{kind}")
    if kind == "translations":
        with get_conn() as conn:
            n = conn.execute("SELECT COUNT(*) AS n FROM translations WHERE user_id=?",
                             (user["id"],)).fetchone()["n"]
            conn.execute("DELETE FROM translations WHERE user_id=?", (user["id"],))
        return {"ok": True, "kind": kind, "deleted_rows": int(n)}
    directory = (figures.fig_dir(user["id"]) if kind == "figures"
                 else thumbnails.thumb_dir(user["id"]))
    stat = _clear_files(directory)
    return {"ok": True, "kind": kind, **stat}
