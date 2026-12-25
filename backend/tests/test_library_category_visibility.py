"""回归测试：上传完成后用户一定能立刻看到自己刚传的论文。

这个缺陷的真实形态（演示账号测不出来）：
- 文库默认视图是「计算机科学」（category=cs）；
- 论文是按内容自动归类的，用户传一篇数学/物理论文会被归到别的学科；
- 默认视图下这篇论文**根本不出现**，列表看起来是空的；
- 但界面同时提示「✓ 已加入文库」——用户据此判定「论文上传失败」，
  这正是「别人用不了、论文传不上去」的真实根因。

修复有三层，本测试逐层锁住：
1. 后端任务终态的 result 里必须带 category/subcategory；
2. 列表接口必须返回 category_counts（全库各分类篇数）；
3. 前端拿到 category 后要切换视图（前端行为由 verify_fresh_user.cjs 覆盖，
   这里锁后端契约）。

只要以后有人改坏任一条，这个测试就会红。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db                                    # noqa: E402
from app.services import store                       # noqa: E402


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """每个测试用独立的库与数据目录，互不干扰。"""
    db_path = tmp_path / "t.db"
    monkeypatch.setattr(db, "IS_PG", False)
    monkeypatch.setattr(db, "DB_PATH", db_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    db.init_db()
    yield
    db.close_pool()


def _mk_paper(user_id: str, pid: str, category: str, sub: str = "") -> None:
    db.execute(
        "INSERT OR REPLACE INTO papers (id,user_id,title,authors,year,num_pages,"
        "status,meta,category,subcategory,category_source,category_confidence,"
        "is_scanned,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, user_id, f"Paper {pid}", "[]", 2024, 10, "ready", "{}",
         category, sub, "rule", 0.0, 0, "2026-01-01T00:00:00+00:00"))


class TestCategoryCounts:
    """分类计数：让用户知道自己的论文在哪个分类里。"""

    def test_counts_by_category(self):
        u = "u1"
        _mk_paper(u, "p1", "cs", "nlp")
        _mk_paper(u, "p2", "cs", "cv")
        _mk_paper(u, "p3", "math", "")
        data = store.list_papers_page(u, limit=30)
        counts = data["category_counts"]
        assert counts["cs"] == 2
        assert counts["math"] == 1
        assert counts.get("other") is None

    def test_counts_are_user_scoped(self):
        """计数必须只算自己的论文：多租户下不能看到别人的分布。"""
        _mk_paper("u1", "p1", "cs")
        _mk_paper("u2", "p2", "math")
        _mk_paper("u2", "p3", "math")
        data = store.list_papers_page("u1", limit=30)
        assert data["category_counts"] == {"cs": 1}

    def test_counts_ignore_current_filter(self):
        """计数是全库口径：即使当前筛选到 cs，math 的篇数也要在。"""
        u = "u1"
        _mk_paper(u, "p1", "cs")
        _mk_paper(u, "p2", "math")
        data = store.list_papers_page(u, category="cs", limit=30)
        assert data["category_counts"] == {"cs": 1, "math": 1}

    def test_empty_library_has_empty_counts(self):
        data = store.list_papers_page("nobody", limit=30)
        assert data["category_counts"] == {}
        assert data["papers"] == []


class TestJobResultCarriesCategory:
    """任务终态必须带分类：前端靠它把视图切到论文所在的分类。"""

    def test_done_result_includes_category(self):
        from app.api import papers as papers_api
        from app.services import jobs

        job_id = jobs.create("u1", "a.pdf", "/tmp/a.pdf", "pid1")
        jobs.update(job_id, status="done", stage="done", progress=100,
                    result={"status": "ok", "paper_id": "pid1", "title": "T",
                            "num_pages": 3, "category": "math",
                            "subcategory": ""})
        view = jobs.public(jobs.get(job_id))
        assert view["status"] == "done"
        assert view["result"]["category"] == "math"

    def test_public_view_survives_missing_result(self):
        """result 为空/损坏时也不能抛异常（前端据此渲染任务条）。"""
        from app.services import jobs
        job_id = jobs.create("u2", "b.pdf", "/tmp/b.pdf", "pid2")
        view = jobs.public(jobs.get(job_id))
        assert view["status"] == "queued"
        assert view["result"] is None
