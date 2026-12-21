"""SQLite → PostgreSQL 16 + pgvector 迁移（阶段 2）。

用法：
    python backend/scripts/migrate_sqlite_to_pg.py                 # 预演：打印计划，不写目标库
    python backend/scripts/migrate_sqlite_to_pg.py --run           # 实际迁移
    python backend/scripts/migrate_sqlite_to_pg.py --run --truncate  # 清空目标表后重跑

安全约束：
- 默认 dry-run；迁移前自动 SQLite .backup 到 data/backup/（PG 端 pg_dump 如可用也备份）。
- 逐表事务 + 进度记录；失败不写半截数据。
- 迁移后校验：每表 count、papers.content_hash 集合、随机 20 条 chunk 文本 md5。
- 输出 data/reports/migration_YYYYMMDD.md。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))

from app.settings import DATA_DIR, EMBEDDING_DIM  # noqa: E402

SRC_DB = Path(os.getenv("DB_PATH", DATA_DIR / "app.db"))
DST_URL = os.getenv("DATABASE_URL", "postgresql://research:research@localhost:5432/research")
BACKUP_DIR = DATA_DIR / "backup"
REPORT_DIR = DATA_DIR / "reports"

# 迁移顺序（外键无关的拓扑：先主表后依赖表）
TABLES = [
    "papers", "chunks", "refs", "translations", "runs", "graph_cache",
    "arxiv_tracks", "feedback", "track_runs", "scheduler_lease", "jobs",
]
# 需要把 JSON 文本列转成 PG jsonb 的列
JSONB_COLS = {
    "papers": {"meta"},
    "runs": {"payload", "trace"},
    "arxiv_tracks": {"reasons", "topics"},
    "jobs": {"payload", "result"},
}
# 向量列（float32 BLOB → vector 字面量）
VEC_COLS = {"chunks": {"embedding"}, "arxiv_tracks": {"embedding"}}
# 自增主键列：迁移时显式写 id，PG 的 IDENTITY 允许显式插入
ID_COLS = {"refs", "translations", "feedback", "track_runs"}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def vector_literal(blob) -> str | None:
    if blob is None:
        return None
    arr = np.frombuffer(blob, dtype=np.float32)
    if arr.size != EMBEDDING_DIM:
        fixed = np.zeros(EMBEDDING_DIM, dtype=np.float32)
        fixed[:min(EMBEDDING_DIM, arr.size)] = arr[:EMBEDDING_DIM]
        arr = fixed
    return "[" + ",".join(f"{float(x):.9g}" for x in arr.tolist()) + "]"


def src_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]


def pg_columns(conn, table: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position",
            (table,))
        return [r[0] for r in cur.fetchall()]


def backup_sqlite() -> str:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_DIR / f"app_pre_migration_{stamp}.db"
    src = sqlite3.connect(str(SRC_DB))
    dst = sqlite3.connect(str(dest))
    src.backup(dst)
    dst.close()
    src.close()
    log(f"SQLite 备份：{dest}（{dest.stat().st_size} 字节）")
    return str(dest)


def backup_pg() -> str | None:
    """pg_dump 在宿主机不可用时跳过（容器内的备份由 docker exec 另行说明）。"""
    exe = shutil.which("pg_dump")
    if not exe:
        log("宿主机无 pg_dump，跳过 PG 端备份（可用 docker exec 在 db 容器内执行）")
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_DIR / f"pg_pre_migration_{stamp}.sql"
    import subprocess
    with dest.open("wb") as f:
        subprocess.run([exe, DST_URL, "-Fc"], stdout=f, check=True)
    log(f"PG 备份：{dest}")
    return str(dest)


def migrate_one(sqlite_conn, pg_conn, table: str, truncate: bool) -> dict:
    t0 = time.time()
    src_cols = src_columns(sqlite_conn, table)
    dst_cols = pg_columns(pg_conn, table)
    common = [c for c in src_cols if c in dst_cols]
    assert common, f"{table}: 无共同列"
    src_total = sqlite_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    if truncate:
        with pg_conn.cursor() as cur:
            cur.execute(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE")
        pg_conn.commit()

    placeholders = ",".join(["%s"] * len(common))
    sql = f"INSERT INTO {table} ({','.join(common)}) VALUES ({placeholders})"
    vec_idx = {c: common.index(c) for c in VEC_COLS.get(table, set()) if c in common}
    json_idx = {c: common.index(c) for c in JSONB_COLS.get(table, set()) if c in common}

    rows = []
    nul_cleaned = 0
    for r in sqlite_conn.execute(f"SELECT {','.join(common)} FROM {table}"):
        vals = list(r)
        # PG text 不接受 NUL 字节；SQLite 允许。清洗并记录数量（不改变文本语义）
        for i, v in enumerate(vals):
            if isinstance(v, str) and "\x00" in v:
                vals[i] = v.replace("\x00", "")
                nul_cleaned += 1
        for c, i in vec_idx.items():
            vals[i] = vector_literal(vals[i])
        for c, i in json_idx.items():
            v = vals[i]
            if v not in (None, ""):
                try:
                    json.loads(v)  # 确保是合法 JSON，避免污染 jsonb
                except (TypeError, json.JSONDecodeError):
                    vals[i] = "{}" if c != "trace" else "[]"
            else:
                vals[i] = None if c != "meta" else "{}"
        rows.append(vals)

    done = 0
    with pg_conn.cursor() as cur:
        for start in range(0, len(rows), 500):
            cur.executemany(sql, rows[start:start + 500])
            done += min(500, len(rows) - start)
    pg_conn.commit()

    with pg_conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        dst_total = cur.fetchone()[0]
    ok = dst_total == src_total
    log(f"  {table}: {src_total} → {dst_total} 行 {'OK' if ok else '不一致'} "
        f"({time.time() - t0:.2f}s)")
    return {"table": table, "source": src_total, "target": dst_total,
            "ok": ok, "seconds": round(time.time() - t0, 3),
            "nul_cleaned": nul_cleaned}


def verify(sqlite_conn, pg_conn) -> dict:
    checks = []
    with pg_conn.cursor() as cur:
        # 1) content_hash 集合一致
        src_hashes = {r[0] for r in sqlite_conn.execute(
            "SELECT content_hash FROM papers WHERE content_hash IS NOT NULL")}
        cur.execute("SELECT content_hash FROM papers WHERE content_hash IS NOT NULL")
        dst_hashes = {r[0] for r in cur.fetchall()}
        checks.append({"name": "papers.content_hash 集合", "ok": src_hashes == dst_hashes,
                       "source": len(src_hashes), "target": len(dst_hashes)})

        # 2) 随机 20 条 chunk 文本 md5 一致（按 id 配对）
        src_chunks = {r[0]: r[1] for r in sqlite_conn.execute(
            "SELECT id, text FROM chunks ORDER BY RANDOM() LIMIT 20")}
        md5s = []
        for cid, text in src_chunks.items():
            cur.execute("SELECT text FROM chunks WHERE id=%s", (cid,))
            row = cur.fetchone()
            got = hashlib.md5((row[0] or "").encode("utf-8")).hexdigest() if row else "MISSING"
            want = hashlib.md5((text or "").replace("\x00", "").encode("utf-8")).hexdigest()
            md5s.append(got == want)
        checks.append({"name": "随机 20 条 chunk 文本 md5", "ok": all(md5s),
                       "matched": sum(md5s), "total": len(md5s)})

        # 3) 向量维度与数量
        cur.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL")
        nv = cur.fetchone()[0]
        cur.execute("SELECT vector_dims(embedding) FROM chunks "
                    "WHERE embedding IS NOT NULL LIMIT 1")
        dim = cur.fetchone()[0] if nv else None
        checks.append({"name": "向量维度/数量", "ok": dim == EMBEDDING_DIM and nv > 0,
                       "dim": dim, "vectors": nv, "expected_dim": EMBEDDING_DIM})
    return checks


def write_report(rows: list[dict], checks: list[dict], backups: dict,
                 elapsed: float, applied: bool) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"migration_{datetime.now():%Y%m%d}.md"
    lines = [
        "# SQLite → PostgreSQL 迁移报告",
        "",
        f"- 时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 源库：`{SRC_DB}`",
        f"- 目标：`{DST_URL.split('@')[-1]}`",
        f"- 模式：{'实际执行' if applied else '预演（dry-run）'}",
        f"- 总耗时：{elapsed:.2f}s",
        f"- 备份：SQLite `{backups.get('sqlite') or '无'}` / PG `{backups.get('pg') or '无'}`",
        "",
        "## 逐表迁移结果",
        "",
        "| 表 | 源行数 | 目标行数 | 一致 | 耗时(s) | NUL 清洗字段 |",
        "|---|---:|---:|:---:|---:|---:|",
    ]
    for r in rows:
        lines.append(f"| {r['table']} | {r['source']} | {r['target']} | "
                     f"{'✓' if r['ok'] else '✗'} | {r['seconds']} | "
                     f"{r.get('nul_cleaned', 0)} |")
    lines += ["", "## 数据校验", "", "| 校验项 | 结果 | 详情 |", "|---|---|---|"]
    for c in checks:
        lines.append(f"| {c['name']} | {'✓' if c['ok'] else '✗'} | "
                     f"{json.dumps(c, ensure_ascii=False)} |")
    lines += ["", "## 回滚", "",
              "1. 停掉 backend，删除 `data/pg` 数据目录（或 `DROP SCHEMA public CASCADE;`）。",
              "2. 用备份恢复：`cp data/backup/app_pre_migration_*.db data/app.db`。",
              "3. 取消 `DATABASE_URL` 环境变量，backend 自动回退 SQLite。", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    log(f"报告：{path}")
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="实际执行（默认 dry-run）")
    ap.add_argument("--truncate", action="store_true", help="先清空目标表")
    args = ap.parse_args()

    if not SRC_DB.exists():
        log(f"源库不存在：{SRC_DB}")
        return 2

    import psycopg
    from app import db
    init_db = db.init_db

    sqlite_conn = sqlite3.connect(str(SRC_DB))
    sqlite_conn.row_factory = sqlite3.Row
    # 旧源库可能缺阶段 1 新增的 jobs 表：幂等建表，不动既有数据
    from app.db import SCHEMA_SQLITE
    sqlite_conn.executescript(SCHEMA_SQLITE)
    sqlite_conn.commit()
    pg_conn = psycopg.connect(DST_URL, autocommit=False)
    t0 = time.time()
    backups: dict = {}

    if args.run:
        log("创建目标 schema（含 vector 扩展 / HNSW / 索引）")
        init_db()
        # 源库若存在重复 content_hash（阶段1报告中的历史重复），先移除唯一索引，
        # 否则批量插入会被约束拒绝；迁移完成后再按实际数据自适应重建。
        dup = sqlite_conn.execute(
            "SELECT COUNT(*) FROM (SELECT content_hash FROM papers "
            "WHERE content_hash IS NOT NULL AND content_hash <> '' "
            "GROUP BY content_hash HAVING COUNT(*) > 1)").fetchone()[0]
        if dup:
            log(f"源库有 {dup} 组重复 content_hash，迁移期间暂用普通索引（不删数据）")
            with pg_conn.cursor() as cur:
                cur.execute("DROP INDEX IF EXISTS uq_papers_content_hash")
            pg_conn.commit()
        backups["sqlite"] = backup_sqlite()
        backups["pg"] = backup_pg()

    log(f"{'执行' if args.run else '预演'}迁移：{SRC_DB} → {DST_URL.split('@')[-1]}")
    # dry-run 读取目标表结构需要连接，但不写
    rows = []
    for table in TABLES:
        log(f"迁移表 {table} ...")
        if args.run:
            rows.append(migrate_one(sqlite_conn, pg_conn, table, args.truncate))
        else:
            n = sqlite_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            cols = src_columns(sqlite_conn, table)
            rows.append({"table": table, "source": n, "target": n,
                         "ok": True, "seconds": 0.0})

    if args.run:
        # 按迁移后的真实数据自适应重建 content_hash 索引：
        # 有重复 → 普通索引；无重复 → 唯一索引（防止后续再污染）
        init_db()
    checks = verify(sqlite_conn, pg_conn) if args.run else [
        {"name": "dry-run 未写目标库", "ok": True}]
    report = write_report(rows, checks, backups, time.time() - t0, args.run)

    sqlite_conn.close()
    pg_conn.close()
    db.close_pool()
    log(f"完成：{'全部一致' if all(r['ok'] for r in rows) and all(c['ok'] for c in checks) else '存在不一致'}"
        f" | 报告 {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
