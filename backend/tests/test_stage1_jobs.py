"""阶段 1 止血验收：任务落库、跨 worker 可见、取消与清除。"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.services import jobs  # noqa: E402


@pytest.fixture()
def jobdb(tmp_path, monkeypatch):
    """把 DB / DATA_DIR 重定向到临时目录，模拟独立的 uvicorn worker。"""
    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(jobs, "DATA_DIR", data)
    monkeypatch.setattr(jobs, "UPLOAD_DIR", data / "uploads")
    db.init_db()
    return data


def test_job_is_visible_to_another_worker(jobdb):
    """worker A 写进度，worker B 用新连接读，不应再出现 404。"""
    jid = jobs.create("a.pdf", str(jobdb / "uploads" / "a.pdf"), "p1")
    jobs.update(jid, status="running", stage="parsing:text", progress=42,
                stage_label="提取版式与章节", worker_id="worker-A")

    # 用独立连接读取（PG 模式走连接池，SQLite 模式新建连接），验证跨 worker 可见
    rows = db.query("SELECT status,stage,progress FROM jobs WHERE id=?", (jid,))
    assert len(rows) == 1
    row = tuple(rows[0][k] for k in ("status", "stage", "progress"))
    assert row == ("running", "parsing:text", 42)

    view = jobs.public(jobs.get(jid))
    assert view["status_url"] == f"/api/jobs/{jid}"
    assert view["progress"] == 42
    assert view["status"] == "running"


def test_two_workers_claim_different_jobs(jobdb):
    first = jobs.create("a.pdf", str(jobdb / "uploads" / "a.pdf"), "p1")
    second = jobs.create("b.pdf", str(jobdb / "uploads" / "b.pdf"), "p2")
    a = jobs.claim("worker-A")
    b = jobs.claim("worker-B")
    assert a and b and a["id"] != b["id"]
    assert {a["id"], b["id"]} == {first, second}
    assert a["status"] == "running" and a["attempts"] == 1


def test_cancel_then_purge_removes_job_and_temp_pdf(jobdb):
    pdf = jobdb / "uploads" / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    jid = jobs.create("x.pdf", str(pdf), "p3")

    canceled = jobs.cancel(jid)
    assert canceled["status"] == "canceled"
    assert canceled["error_code"] == "CANCELED"

    assert jobs.delete(jid) is not None
    assert jobs.get(jid) is None
    assert not pdf.exists(), "清除任务时应删除临时 PDF"


def test_error_code_mapping_covers_user_facing_cases():
    assert jobs.error_code_from(TimeoutError("timed out")) == "TIMEOUT"
    assert jobs.error_code_from(RuntimeError("encrypted pdf")) == "ENCRYPTED"
    assert jobs.error_code_from(ValueError("empty parse result")) == "PARSE_EMPTY"


def test_upload_receipt_then_status_has_no_404(jobdb, monkeypatch):
    """上传 202 受理后，另一个请求查 status_url 必须拿到任务而不是 404。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import jobs as jobs_api
    from app.api import papers as papers_api

    monkeypatch.setattr(papers_api, "UPLOAD_DIR", jobdb / "uploads")
    monkeypatch.setattr(papers_api, "_ensure_worker", lambda: None)

    app = FastAPI()
    app.include_router(papers_api.router)
    app.include_router(jobs_api.router)

    with TestClient(app) as client:
        r = client.post("/api/papers/upload",
                        files={"file": ("a.pdf", b"%PDF-1.4 fake", "application/pdf")})
        assert r.status_code == 202, r.text
        data = r.json()
        assert data["job_id"] and data["status_url"] == f"/api/jobs/{data['job_id']}"

        s = client.get(data["status_url"])
        assert s.status_code == 200, s.text
        assert s.json()["status"] == "queued"

        d = client.delete(f"/api/jobs/{data['job_id']}?purge=true")
        assert d.status_code == 200 and d.json()["ok"] is True
        assert client.get(data["status_url"]).status_code == 404
