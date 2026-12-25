"""后台任务持久化：任务状态存在 SQLite 的 jobs 表里。

为什么不再用进程内字典：Dockerfile.backend 用 2 个 uvicorn worker，上传请求
由 worker A 受理、进度查询打到 worker B 时字典里没有该 job_id，前端就看到
404「任务不存在或已过期」。落库后任意 worker / 重启后都能查到同一份进度，
并且通过 BEGIN IMMEDIATE 原子抢任务，多个 worker 不会重复解析同一篇。

对外保留 create/get/update/public 签名，调用方（papers.py）改动最小。
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import db
from ..settings import DATA_DIR, UPLOAD_DIR

TERMINAL = {"done", "failed", "error", "duplicate", "canceled"}
ACTIVE = {"queued", "running", "parsing"}
_COLUMNS = {"status", "stage", "progress", "result", "error_code", "error_message",
            "worker_id", "attempts", "started_at", "heartbeat_at", "finished_at"}

# 阶段细分（改造提示词 5.1）：前端进度条按这个顺序显示，每个 stage 都对应
# 一次真实的后台动作，不是按时间伪造的假进度。解析期间的页内进度由
# parse_worker 逐页写出的 done/total 驱动，其余阶段在动作切换点上报。
STAGES = (
    "uploaded",            # 上传受理，已落盘
    "hashing",             # 校验文件头 + 计算 sha256
    "parsing:layout",      # 分析版式与字号
    "parsing:text",        # 提取正文与章节
    "parsing:ocr",         # OCR 识别扫描页
    "parsing:tables",      # 整理表格/公式块
    "dedup",               # 语义去重与版本比对
    "classifying",         # 自动归类到 7 个大类之一
    "embedding",           # 生成语义向量
    "indexing",            # 写入分块与向量索引
    "enriching",           # 补全论文元数据
    "done",                # 已入库
)
STAGE_LABELS = {
    "uploaded": "上传完成，等待解析",
    "hashing": "校验文件完整性",
    "parsing:layout": "分析版式与字号",
    "parsing:text": "提取正文与章节",
    "parsing:ocr": "OCR 识别扫描页",
    "parsing:tables": "整理表格与公式块",
    "dedup": "语义去重与版本比对",
    "classifying": "自动分类",
    "embedding": "生成语义向量",
    "indexing": "写入分块与向量索引",
    "enriching": "补全论文元数据",
    "done": "已入库",
    "duplicate": "检测到重复文献，等待确认",
    "canceled": "已取消",
    "failed": "解析失败",
}
# 每个阶段的进度基准（0-100）。解析阶段 8→78 由真实页数插值覆盖。
STAGE_PROGRESS = {
    "uploaded": 0, "hashing": 5, "parsing:layout": 8, "parsing:text": 10,
    "parsing:ocr": 10, "parsing:tables": 78, "dedup": 84,
    "classifying": 86, "embedding": 88,
    "indexing": 92, "enriching": 98, "done": 100,
}


def stage_label(stage: str) -> str:
    """阶段码 → 中文文案；自定义 stage_label 优先（旧任务兼容）。"""
    return STAGE_LABELS.get(stage, stage or "")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decode(row) -> dict:
    d = dict(row)
    payload = db.loads(d.get("payload"), {})
    d.update(payload)
    d["payload"] = payload
    d["result"] = db.loads(d.get("result"), None)
    d["created_epoch"] = _to_epoch(d.get("created_at"))
    return d


def _to_epoch(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def create(user_id: str, filename: str, save_path: str, paper_id: str,
           job_type: str = "upload", **extra) -> str:
    """上传受理：只写一条 queued 记录，不在这里做任何解析。"""
    job_id = uuid.uuid4().hex[:12]
    payload = {
        "filename": filename, "save_path": save_path, "paper_id": paper_id,
        "pages_done": 0, "pages_total": 0, "message": "",
        "dup": None, "version_diff": None, "stage_label": "上传成功，等待解析",
    }
    payload.update(extra)
    db.execute(
        "INSERT INTO jobs (id,user_id,type,status,stage,progress,payload,attempts,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (job_id, user_id, job_type, "queued", "uploaded", 0,
         json.dumps(payload, ensure_ascii=False), 0, _now(), _now()))
    return job_id


def get(job_id: str) -> dict | None:
    """按 id 取任务（内部用途：worker 领取、进度写入）。

    对外接口不要用它——它不校验归属。API 层用 `get_owned`。
    """
    rows = db.query("SELECT * FROM jobs WHERE id=?", (job_id,))
    return _decode(rows[0]) if rows else None


def get_owned(user_id: str, job_id: str) -> dict | None:
    """带归属的任务查询：非本人 → None → 接口 404（提示词 4.9 第 10 条）。"""
    rows = db.query("SELECT * FROM jobs WHERE id=? AND user_id=?", (job_id, user_id))
    return _decode(rows[0]) if rows else None


def update(job_id: str, **fields) -> None:
    """更新任务：已知字段写列，其余字段写 payload（保持旧调用方式）。"""
    sets: list[str] = []
    values: list = []
    for key, value in fields.items():
        if key in _COLUMNS:
            sets.append(f"{key}=?")
            values.append(json.dumps(value, ensure_ascii=False)
                          if key == "result" and value is not None else value)
    with db.get_conn() as conn:
        row = conn.execute("SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            return
        payload = db.loads(row["payload"], {})
        extra = {k: v for k, v in fields.items() if k not in _COLUMNS}
        if extra:
            payload.update(extra)
            sets.append("payload=?")
            values.append(json.dumps(payload, ensure_ascii=False))
        sets.append("updated_at=?")
        values.append(_now())
        conn.execute(f"UPDATE jobs SET {','.join(sets)} WHERE id=?", (*values, job_id))


def list_jobs(user_id: str, limit: int = 50,
              status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM jobs WHERE user_id=?"
    params: list = [user_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(max(1, min(limit, 200)))
    return [_decode(row) for row in db.query(sql, params)]


def claim(worker_id: str, job_type: str = "upload") -> dict | None:
    """原子领取一个任务；优先新任务，其次接管心跳超时的任务（最多重试 1 次）。"""
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        if not db.IS_PG:
            conn.execute("BEGIN IMMEDIATE")  # SQLite 写锁；PG 用 FOR UPDATE SKIP LOCKED
        lock = " FOR UPDATE SKIP LOCKED" if db.IS_PG else ""
        row = conn.execute(
            f"SELECT * FROM jobs WHERE type=? AND status='queued' "
            f"ORDER BY created_at, id LIMIT 1{lock}", (job_type,)).fetchone()
        recovered = False
        if not row:
            row = conn.execute(
                f"SELECT * FROM jobs WHERE type=? AND status IN ('running','parsing') "
                f"AND (heartbeat_at IS NULL OR heartbeat_at < ?) AND attempts < 2 "
                f"ORDER BY created_at, id LIMIT 1{lock}", (job_type, cutoff)).fetchone()
            recovered = row is not None
        if not row:
            return None
        now = _now()
        conn.execute(
            "UPDATE jobs SET status='running', worker_id=?, attempts=attempts+1, "
            "started_at=COALESCE(started_at,?), heartbeat_at=?, error_code=?, "
            "updated_at=? WHERE id=?",
            (worker_id, now, now, "WORKER_LOST" if recovered else None, now, row["id"]))
        fresh = conn.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
        return _decode(fresh)


def heartbeat(job_id: str) -> None:
    db.execute("UPDATE jobs SET heartbeat_at=?, updated_at=? WHERE id=?",
               (_now(), _now(), job_id))


def cancel(user_id: str, job_id: str) -> dict | None:
    """取消排队/运行中的任务；终态任务原样返回。非本人 → None。"""
    job = get_owned(user_id, job_id)
    if not job:
        return None
    if job["status"] in ACTIVE:
        update(job_id, status="canceled", stage="canceled", progress=0,
               error_code="CANCELED", error_message="用户取消了任务", finished_at=_now())
    return get(job_id)


def delete(user_id: str, job_id: str, remove_file: bool = True) -> dict | None:
    """清除任务记录（取消 + 删除）；同时清理已落盘的临时 PDF。非本人 → None。"""
    job = get_owned(user_id, job_id)
    if not job:
        return None
    update(job_id, status="canceled", error_code="CANCELED", finished_at=_now())
    if remove_file:
        path = job.get("save_path")
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass
    db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
    return job


def recover_lost() -> int:
    """进程启动时把上次遗留的 running 任务重排一次，超过次数则标记失败。"""
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT id, attempts FROM jobs WHERE status IN ('running','parsing') "
        "AND (heartbeat_at IS NULL OR heartbeat_at < ?)", (cutoff,))
    n = 0
    for row in rows:
        if row["attempts"] < 2:
            db.execute("UPDATE jobs SET status='queued', updated_at=? WHERE id=?",
                       (_now(), row["id"]))
        else:
            db.execute("UPDATE jobs SET status='failed', error_code='WORKER_LOST', "
                       "error_message='工作进程失联且重试次数已用完', finished_at=?, "
                       "updated_at=? WHERE id=?", (_now(), _now(), row["id"]))
        n += 1
    return n


def _eta(job: dict, elapsed: float, progress: float) -> int | None:
    """剩余时间估算（秒），不是假进度：仅用真实已耗时 + 真实页数/阶段进度外推。

    解析阶段优先按逐页速率估算；其余阶段按已完成进度线性外推。终态、
    刚受理（无进度）或无可观测进度时返回 None，不编造数字。
    """
    if job.get("status") in TERMINAL or progress >= 100:
        return None
    done = job.get("pages_done") or 0
    total = job.get("pages_total") or 0
    if 0 < done < total and elapsed > 0:
        rate = elapsed / done                      # 已观测到的每页耗时
        return max(1, min(3600, round(rate * (total - done))))
    if 5 <= progress < 100 and elapsed > 0:
        return max(1, min(3600, round(elapsed * (100 - progress) / progress)))
    return None


def public(job: dict) -> dict:
    """给前端的安全视图：隐藏服务器路径与整篇解析结果细节。"""
    created = job.get("created_epoch") or _to_epoch(job.get("created_at"))
    finished = _to_epoch(job.get("finished_at"))
    elapsed = round((finished or time.time()) - created, 1) if created else 0.0
    progress = job.get("progress")
    if progress is None:
        progress = 100 if job.get("status") in TERMINAL else 0
    stage_code = job.get("stage") or ""
    try:
        stage_index = STAGES.index(stage_code) + 1
    except ValueError:
        stage_index = 0
    return {
        "job_id": job["id"],
        "filename": job.get("filename"),
        "type": job.get("type", "upload"),
        "status": job["status"],
        "stage": job.get("stage_label") or stage_label(stage_code),
        "stage_code": stage_code,
        "stage_index": stage_index,
        "stage_total": len(STAGES),
        "stages": list(STAGES),
        "progress": round(float(progress), 1),
        "pages_done": job.get("pages_done") or 0,
        "pages_total": job.get("pages_total") or 0,
        "message": job.get("message") or job.get("error_message") or "",
        "error_code": job.get("error_code"),
        "result": job.get("result"),
        "duplicate": job.get("dup"),
        "version_diff": job.get("version_diff"),
        "elapsed": elapsed,
        "eta_seconds": _eta(job, elapsed, float(progress)),
        "created_at": job.get("created_at"),
        "finished_at": job.get("finished_at"),
        "attempts": job.get("attempts") or 0,
        "status_url": f"/api/jobs/{job['id']}",
    }


def error_code_from(exc: BaseException) -> str:
    """按异常文本归类错误码，前端据此给中文建议。"""
    text = f"{exc.__class__.__name__} {exc}".lower()
    if "cancel" in text:
        return "CANCELED"
    if "duplicate" in text:
        return "DUPLICATE"
    if "encrypt" in text:
        return "ENCRYPTED"
    if "memory" in text or "oom" in text:
        return "OOM"
    if "timeout" in text or "timed out" in text:
        return "TIMEOUT"
    if "invalid" in text or "not a pdf" in text or "cannot open" in text:
        return "INVALID_PDF"
    if "empty" in text or "no chunk" in text:
        return "PARSE_EMPTY"
    return "PARSE_ERROR"


def write_log(job_id: str, text: str) -> None:
    """保留失败原因尾部 200 行，便于用户自证而不是只看到一句「解析失败」。"""
    try:
        log_dir = Path(DATA_DIR) / "logs" / "jobs"
        log_dir.mkdir(parents=True, exist_ok=True)
        lines = (text or "").splitlines()[-200:]
        (log_dir / f"{job_id}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def log_path(job_id: str) -> Path:
    return Path(DATA_DIR) / "logs" / "jobs" / f"{job_id}.log"


# 待确认（duplicate）任务的最长保留时间：超过后自动清理临时 PDF。
# 为什么需要：重复任务的临时文件要留着，用户才可能选「并存入库」——
# 但用户也可能永远不选（关页面走人）。不清理的话，这些文件会永久占着
# 磁盘，而且没有任何机制会回收它们。
DUP_TTL_HOURS = 24


def cleanup_stale_duplicates() -> int:
    """清理过期的「待确认重复」任务的临时文件（任务记录本身保留）。

    只删文件、不删任务记录：任务记录是用户能看到的操作历史，清掉会让人
    以为自己传过的东西凭空消失。文件删掉后，用户再点「并存入库」会明确
    失败并提示重新上传，而不是静默地入库一份已经被删的论文。
    """
    cutoff = (datetime.now(timezone.utc)
              - timedelta(hours=DUP_TTL_HOURS)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT id, payload FROM jobs WHERE status='duplicate' AND created_at < ?",
        (cutoff,))
    n = 0
    for row in rows:
        payload = db.loads(row["payload"], {})
        path = payload.get("save_path")
        if not path:
            continue
        try:
            p = Path(path)
            if p.is_file():
                p.unlink(missing_ok=True)
                n += 1
        except OSError:
            continue
    return n
