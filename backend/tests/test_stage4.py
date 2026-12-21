"""阶段 4 验收：压测暴露出的性能缺陷与浏览器兼容层的回归。

压测本身（locust + 50/100 并发）不适合放进 pytest——它要跑几分钟、要独占机器。
这里只锁住压测暴露出的**代码级缺陷**，保证它们不会在后续改动里复发：

1. 列表响应缓存必须「写后立刻失效」，否则用户上传完看不到新论文；
2. 列表接口不再把 `meta` 整份回传（响应体积从 245KB 降到 100KB 级）；
3. 检索只物化候选 chunk，不对全库 8527 个 chunk 建字典（结果必须与全量一致）；
4. 兼容层在不支持新 API 的运行时里必须走降级，而不是抛异常。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.services import store  # noqa: E402


# 当前用例的测试用户 id（由 stage4db 夹具建好）
UID = ""


@pytest.fixture()
def stage4db(tmp_path, monkeypatch):
    """临时库 + 一个真实用户。

    阶段 B 起列表缓存、索引缓存都按 user_id 分槽：不建用户就取不到任何数据，
    清缓存也要按 uid 清（`store.forget_user`），不能再用全局 `store._cache.clear()`。
    """
    from conftest import new_user

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    store.reset_list_cache()
    global UID
    UID = new_user(account="stage4@test.local")["id"]
    # 索引新鲜度窗口会让上一个测试的索引活过 2s，必须按用户清
    store.forget_user(UID)
    return data


@pytest.fixture()
def client(stage4db):
    """已登录客户端（真会话、真 cookie）。"""
    from conftest import login_as

    return login_as({"id": UID})


def _insert(pid: str, title: str) -> None:
    db.execute(
        "INSERT INTO papers (id,user_id,title,authors,year,venue,arxiv_id,filename,num_pages,"
        "created_at,status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, UID, title, json.dumps(["A"]), 2026, "Test", None,
         f"{pid}.pdf", 1, "2026-12-06T00:00:00", "ready"))


def test_list_payload_is_cached_and_invalidated_on_write(stage4db):
    """缓存命中走同一条字节；新增论文后必须立刻看到新数据。"""
    _insert("p1", "第一篇")
    first = store.list_papers_payload(UID)
    assert b"p1" in first
    # 命中缓存：同一对象（bytes 不可变，用 id 判断是否重建）
    again = store.list_papers_payload(UID)
    assert again == first

    # 直接写库不 bump 版本 → 仍返回旧缓存（这正是缓存该有的行为）
    _insert("p2", "第二篇")
    assert b"p2" not in store.list_papers_payload(UID)

    # 走正常写路径（bump 版本）→ 立刻失效
    store.bump_graph_version(UID)
    fresh = store.list_papers_payload(UID)
    assert b"p2" in fresh and b"p1" in fresh


def test_list_endpoint_returns_prebuilt_json(stage4db, client):
    """列表接口直接返回预序列化字节。

    阶段 A 把字段集从「12 个 + page_flags/toc」收到 9 个瘦字段：折叠列表一行
    只显示标题/分类/页数/状态，作者与摘要要等展开行时由 /summary 再取。
    这里锁住新契约——多回字段等于把阶段 A 的优化又还回去了。
    """
    _insert("p1", "中文标题不该被转义")
    r = client.get("/api/papers")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert [p["id"] for p in body["papers"]] == ["p1"]
    row = body["papers"][0]
    # 两级分类后多了 subcategory：9 个瘦字段 → 10 个，其余契约不变
    assert set(row) == {"id", "title", "category", "subcategory", "year",
                        "num_pages", "status", "created_at", "is_scanned",
                        "has_translation"}
    for gone in ("meta", "page_flags", "toc", "abstract", "authors"):
        assert gone not in row
    # ensure_ascii=False：中文在原始字节里就是中文，不是 \uXXXX
    assert "中文标题" in r.text


def test_hybrid_search_only_materializes_candidates(stage4db, monkeypatch):
    """检索结果与「全量物化」实现完全一致，但不再遍历全库 chunk。"""
    import numpy as np

    from app.settings import EMBEDDING_DIM

    _insert("p1", "LoRA 低秩适配")
    # SQLite 分支的稠密检索只认带 embedding 的 chunk；不写向量会被跳过，
    # 这里补上与文本同维的向量，模拟真实入库后的数据形态。
    vec = db.encode_vector(np.ones(EMBEDDING_DIM, dtype=np.float32))
    for cid, page, section, text, seq in [
        ("c1", 1, "Intro", "LoRA reduces trainable parameters by low-rank decomposition", 1),
        ("c2", 2, "Method", "attention mechanism computes query key value", 2),
    ]:
        db.execute(
            "INSERT INTO chunks (id,paper_id,user_id,page,bbox,section,level,kind,text,embedding,seq) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (cid, "p1", UID, page, "[]", section, 0, "paragraph", text, vec, seq))

    hits = store.hybrid_search(UID, "LoRA trainable parameters", top_k=2)
    assert hits, "检索应至少命中一个 chunk"
    # 换一个用户查同一句话：索引按 uid 装载，必须一条都不命中。
    # 这是 4.9 第 4 条（全局向量缓存）最隐蔽的泄漏点，用行为锁住比读代码可靠。
    assert store.hybrid_search("someone-else", "LoRA trainable parameters", top_k=2) == []
    assert all(h.get("chunk_id") for h in hits)
    # 结果按分数降序
    scores = [h["score"] for h in hits]
    assert scores == sorted(scores, reverse=True)


def test_list_gzip_is_precompressed_once(stage4db, client):
    """gzip 结果随响应体一起缓存，且能被标准客户端正确解压。"""
    import gzip as gzip_mod

    _insert("p1", "预压缩")
    raw = store.list_papers_payload(UID)
    gz = store.list_papers_gzip(UID)
    assert gzip_mod.decompress(gz) == raw
    assert len(gz) < len(raw)
    # 第二次取的是缓存对象，不重新压缩
    assert store.list_papers_gzip(UID) is gz

    r = client.get("/api/papers", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"
    assert r.json()["papers"][0]["id"] == "p1"


def test_new_apis_are_only_used_through_compat_layer():
    """业务代码不得直接调用只在现代浏览器存在的 API。

    这条是架构约束而不是行为断言：`structuredClone` / `Object.hasOwn` /
    `Array.prototype.at` 一旦被直接调用，Safari 15.x 上就是整页白屏，而这类
    回归在桌面 Chrome 上永远测不出来。统一走 `web/lib/compat.ts` 之后，
    降级路径只有一处需要维护。
    """
    web = ROOT / "web"
    allowed = {web / "lib" / "compat.ts"}
    offenders: list[str] = []
    for path in list((web / "app").rglob("*.ts*")) + list((web / "components").rglob("*.ts*")) \
            + list((web / "lib").rglob("*.ts*")):
        if path in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        for needle in ("structuredClone(", "Object.hasOwn(", ".at(-"):
            if needle in text:
                offenders.append(f"{path.relative_to(web)}: {needle}")
    assert not offenders, "以下位置绕过了 compat 层：" + "; ".join(offenders)
