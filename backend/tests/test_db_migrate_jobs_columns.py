"""老库升级：任务表从上传专用换成通用队列后必须自动补齐新列。"""
import sqlite3

from app import db


def test_old_jobs_table_gains_queue_columns(tmp_path, monkeypatch):
    old = tmp_path / "old.db"
    with sqlite3.connect(old) as conn:
        # 旧版本 jobs 表：只有 message，没有 attempts / heartbeat_at。
        conn.execute(
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT, stage TEXT, "
            "progress REAL, message TEXT, result TEXT, created_at TEXT, updated_at TEXT)")
    monkeypatch.setattr(db, "DB_PATH", str(old))
    db.init_db()

    with sqlite3.connect(old) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    assert {"user_id", "type", "payload", "error_code", "error_message",
            "worker_id", "attempts", "started_at", "heartbeat_at",
            "finished_at"} <= cols
