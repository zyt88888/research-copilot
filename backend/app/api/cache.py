"""派生缓存清理：图表 / 中文译文 / 封面缩略图。"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException

from ..db import get_conn
from ..services.figures import FIG_DIR
from ..services.thumbnails import THUMB_DIR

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
def clear(kind: str):
    kind = kind.strip().lower()
    if kind not in KINDS:
        raise HTTPException(status_code=400,
                            detail=f"kind 必须是 figures / translations / thumbnails 之一，收到：{kind}")
    if kind == "translations":
        with get_conn() as conn:
            n = conn.execute("SELECT COUNT(*) AS n FROM translations").fetchone()["n"]
            conn.execute("DELETE FROM translations")
        return {"ok": True, "kind": kind, "deleted_rows": int(n)}
    directory = FIG_DIR if kind == "figures" else THUMB_DIR
    stat = _clear_files(directory)
    return {"ok": True, "kind": kind, **stat}
