"""深度健康检查：给运维/压测用的自证接口（改造提示词 5.3）。

与 `/api/health` 的区别：这里逐项探测依赖，任何单项失败都单独记 error，
不会让整个接口 500；探测全部是轻量的（OCR 只查可加载性，不实例化模型），
保证健康检查本身不成为慢接口。
"""
from __future__ import annotations

import importlib.util
import shutil
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter

from .. import db
from ..settings import DATA_DIR, EMBEDDING_DIM, OCR_ENABLED

router = APIRouter(prefix="/api/health", tags=["health"])


def _probe_db() -> dict:
    with db.get_conn() as conn:
        conn.execute("SELECT 1").fetchone()
    return {"ok": True, "backend": "postgresql" if db.IS_PG else "sqlite"}


def _probe_pgvector() -> dict:
    if not db.IS_PG:
        return {"ok": True, "version": None,
                "note": "SQLite 回退模式，向量在内存计算，不依赖 pgvector 扩展"}
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()
    return {"ok": bool(row), "version": row["extversion"] if row else None,
            "dim": EMBEDDING_DIM}


def _probe_disk() -> dict:
    u = shutil.disk_usage(DATA_DIR)
    return {"ok": True, "data_dir": str(DATA_DIR),
            "free_gb": round(u.free / (1024 ** 3), 2),
            "total_gb": round(u.total / (1024 ** 3), 2),
            "used_pct": round(u.used / u.total * 100, 1) if u.total else 0}


def _probe_ocr() -> dict:
    """只探测依赖是否可加载，不实例化 PaddleOCR（避免健康检查拖慢）。"""
    paddle = importlib.util.find_spec("paddleocr") is not None
    tess = importlib.util.find_spec("pytesseract") is not None
    rapid = importlib.util.find_spec("rapidocr_onnxruntime") is not None
    fitz_ok = importlib.util.find_spec("fitz") is not None or \
        importlib.util.find_spec("pymupdf") is not None
    return {"ok": OCR_ENABLED and (rapid or paddle or tess) and fitz_ok,
            "enabled": OCR_ENABLED, "rapidocr": rapid,
            "paddleocr": paddle, "pytesseract": tess,
            "pymupdf": fitz_ok,
            "note": "探测的是模块可加载性；实际识别时才加载权重，避免健康检查变慢"}


def _probe_workers() -> dict:
    """最近 5 分钟有心跳的任务数 + 当前活跃/排队任务数。"""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)) \
        .isoformat(timespec="seconds")
    with db.get_conn() as conn:
        heartbeats = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE heartbeat_at >= ?",
            (cutoff,)).fetchone()["n"]
        active = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE status IN "
            "('queued','running','parsing')").fetchone()["n"]
        lost = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE error_code='WORKER_LOST' "
            "AND status NOT IN ('done','failed','canceled')").fetchone()["n"]
    return {"ok": True, "heartbeats_5m": int(heartbeats),
            "active_jobs": int(active), "worker_lost": int(lost)}


@router.get("/deep")
def deep():
    """逐项自检：DB / pgvector / 磁盘 / OCR / worker 心跳。"""
    checks = {
        "db": _probe_db,
        "pgvector": _probe_pgvector,
        "disk": _probe_disk,
        "ocr": _probe_ocr,
        "workers": _probe_workers,
    }
    result: dict = {"ok": True, "checks": {},
                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    for name, fn in checks.items():
        try:
            item = fn()
        except Exception as exc:  # 单项失败不影响其余检查
            item = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
        result["checks"][name] = item
        if not item.get("ok"):
            result["ok"] = False
    return result
