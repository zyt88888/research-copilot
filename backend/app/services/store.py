"""论文存储与混合检索（BM25 + 稠密向量 + RRF 融合）。

索引在进程内缓存，写操作递增 version，检索端按 version 懒重建。
"""
from __future__ import annotations

import gzip
import json
import math
import re
import threading
import time
from collections import Counter
from datetime import datetime, timezone

import numpy as np

from ..db import (HAS_CJK_SQL, HAS_CJK_SQL_T, IS_PG, decode_vector,
                  encode_vector, execute, get_conn, loads, query)
from ..settings import EMBEDDING_DIM, RETRIEVE_TOP_K
from ..utils import CJK, expand_greek, tokenize
from . import llm
from .embeddings import embed_query, embed_texts

_index_lock = threading.Lock()
# 索引新鲜度窗口：窗口内不再查库核对版本（见 _load_index 注释）
_INDEX_TTL_S = 2.0
# 全量重建的最小间隔：上传狂写时避免每个 worker 每 2s 重算一遍全库 BM25
_INDEX_MIN_REBUILD_S = 3.0
_cache: dict = {"version": -1, "meta": [], "vectors": None, "bm25": None,
                "doc_len": [], "avgdl": 0.0, "checked_at": 0.0, "rebuilt_at": 0.0}
_version = 0
_rewrite_cache: dict[str, str] = {}
# 列表接口的已序列化响应缓存（见 list_papers_payload）。
# 阶段 A 起列表支持 q/category/cursor/limit，缓存按「参数组合」分桶：
# `buckets[(q, category, limit, cursor)] = {stamp, body, gz, at}`。
# 不按参数分桶会让「筛了 NLP」的响应被「全部」复用，是典型的分页缓存串味。
_list_cache: dict = {"buckets": {}, "stamp": None}
_list_lock = threading.Lock()
_LIST_TTL_S = 30.0
_LIST_BUCKET_MAX = 64          # 参数组合上限，防止任意 q 把内存撑爆


def rewrite_query(query: str) -> str:
    """中文问题改写成英文检索关键词（语料以英文论文为主）。

    无 LLM 或改写失败时返回空串，检索退化为原始查询。结果做进程内缓存。
    """
    if not CJK.search(query or ""):
        return ""
    if query in _rewrite_cache:
        return _rewrite_cache[query]
    rewritten = ""
    if llm.is_available():
        try:
            out = llm.chat(
                [{"role": "system", "content":
                  "你是检索助手。把用户问题改写成 5-10 个具体的英文技术检索关键词"
                  "（空格分隔）。优先选择有区分度的术语（如具体模块名、方法名、"
                  "符号），避免泛词。只输出关键词，不要解释。"},
                 {"role": "user", "content": query}],
                temperature=0, max_tokens=64)
            rewritten = re.sub(r"\s+", " ", out).strip()[:200]
        except Exception:
            rewritten = ""
    _rewrite_cache[query] = rewritten
    return rewritten


def bump_version() -> None:
    global _version
    with _index_lock:
        _version += 1


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def bump_graph_version() -> None:
    """图谱版本号递增，使 graph_cache 失效；每次 papers/refs 写操作调用。"""
    # data 列是 NOT NULL，用 'null' 作为“无缓存”哨兵：
    # json.loads('null') 得到 None，graph_cache_get 调用方按未命中处理
    execute("INSERT INTO graph_cache(version,data,updated_at) "
            "VALUES((SELECT COALESCE(MAX(version),0)+1 FROM graph_cache), 'null', ?) "
            "ON CONFLICT(version) DO UPDATE SET updated_at=excluded.updated_at",
            (now(),))
    # 清掉旧缓存（只保留最新 version 的数据）
    execute("DELETE FROM graph_cache WHERE version != (SELECT MAX(version) FROM graph_cache)")


def graph_version() -> int:
    rows = query("SELECT COALESCE(MAX(version),0) as v FROM graph_cache")
    return rows[0]["v"] if rows else 0


def graph_cache_get(version: int) -> dict | None:
    rows = query("SELECT data FROM graph_cache WHERE version=? AND data IS NOT NULL",
                 (version,))
    if not rows:
        return None
    try:
        return json.loads(rows[0]["data"])
    except (TypeError, json.JSONDecodeError):
        return None


def graph_cache_put(version: int, data: dict) -> None:
    execute("INSERT INTO graph_cache(version,data,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(version) DO UPDATE SET data=excluded.data, "
            "updated_at=excluded.updated_at",
            (version, json.dumps(data, ensure_ascii=False, default=str), now()))


def save_paper(parsed: dict, path: str, paper_id: str,
               overwrite_id: str | None = None, on_phase=None,
               category: dict | None = None) -> str:
    """写入论文与分块；overwrite 时替换同一 id 的旧内容。

    on_phase(stage) 可选回调：在「生成向量」「写入索引」两个真实动作开始前
    上报，供上传任务显示细分阶段；不传时行为与原来完全一致。

    category 是分类结果（见 services/classify.py）。由调用方算好再传进来，
    而不是在这里算：上传流程要单独上报 `classifying` 阶段，分类必须发生在
    embedding 之前，放在 save_paper 里就没法用同一个 job 记录阶段了。
    """
    pid = overwrite_id or paper_id
    cat = category or {"category": "other", "source": "rule", "confidence": 0.0}
    if overwrite_id:
        # 重新解析同一篇时，用户手工改过的分类不能被机器覆盖
        prev_rows = query("SELECT category, category_source FROM papers WHERE id=?",
                          (pid,))
        if prev_rows and (prev_rows[0]["category_source"] or "") == "manual":
            cat = {"category": prev_rows[0]["category"], "source": "manual",
                   "confidence": 1.0}
    scanned = bool(parsed.get("page_flags"))
    chunks = [c for c in parsed["chunks"]]
    keep = [c for c in chunks
            if c["kind"] in ("paragraph", "table", "ocr", "caption", "formula")
            and len(c["text"]) >= 20]
    texts = [c["text"] for c in keep]
    if on_phase:
        on_phase("embedding")
    vectors = embed_texts(texts) if texts else np.zeros((0, EMBEDDING_DIM), np.float32)
    if vectors.shape[1] != EMBEDDING_DIM:
        vectors = vectors[:, :EMBEDDING_DIM]

    if on_phase:
        on_phase("indexing")
    with get_conn() as conn:
        if overwrite_id:
            conn.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
            conn.execute("DELETE FROM refs WHERE paper_id=?", (pid,))
            conn.execute("DELETE FROM translations WHERE paper_id=?", (pid,))
        conn.execute(
            "INSERT OR REPLACE INTO papers (id,title,authors,year,venue,abstract,doi,"
            "arxiv_id,filename,path,num_pages,content_hash,minhash,status,meta,"
            "category,category_source,category_confidence,is_scanned,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, parsed["title"], json.dumps(parsed.get("authors") or [],
                                              ensure_ascii=False),
             parsed.get("year"), parsed.get("venue"), parsed.get("abstract"),
             parsed.get("doi"), parsed.get("arxiv_id"), parsed.get("filename"),
             path, parsed.get("num_pages"), parsed.get("content_hash"),
             json.dumps(parsed.get("minhash") or []), "ready",
             json.dumps({"pages": parsed.get("pages"),
                         "page_flags": parsed.get("page_flags", {}),
                         "toc": parsed.get("toc", []),
                         "file_sha256": parsed.get("file_sha256"),
                         "full_text_chars": parsed.get("full_text_chars")},
                        ensure_ascii=False),
             cat["category"], cat["source"], float(cat.get("confidence") or 0),
             1 if scanned else 0, now()))
        conn.executemany(
            "INSERT OR REPLACE INTO chunks (id,paper_id,page,bbox,section,level,kind,text,seq,embedding) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(f"{pid}:{c['id']}", pid, c["page"], json.dumps(c["bbox"]),
             c.get("section"), c.get("level", 0), c["kind"], c["text"], c["seq"],
             encode_vector(vectors[i]) if i < len(vectors) else None)
             for i, c in enumerate(keep)])
        refs = parsed.get("refs") or []
        conn.executemany(
            "INSERT INTO refs (paper_id,raw,title,doi,arxiv_id,year) VALUES (?,?,?,?,?,?)",
            [(pid, r.get("raw"), r.get("title"), r.get("doi"),
              r.get("arxiv_id"), r.get("year")) for r in refs])
    bump_version()
    bump_graph_version()
    return pid


def _remove_assets(meta: dict | None) -> None:
    """删除论文对应的 PDF 与封面缩略图（尽力而为，文件不存在就跳过）。"""
    if not meta:
        return
    from pathlib import Path as _P
    from ..settings import DATA_DIR as _DD
    targets = [resolve_pdf_path(meta),
               str(_P(_DD) / "thumbnails" / f"{meta.get('id')}_cover.png")]
    for f in targets:
        if not f:
            continue
        try:
            _P(f).unlink(missing_ok=True)
        except OSError:
            pass


def delete_paper(paper_id: str, async_cleanup: bool = False) -> None:
    """删除单篇论文的 DB 记录；async_cleanup=True 时 bump_version/删文件放后台线程。"""
    import threading as _th
    meta = paper_meta(paper_id)
    with get_conn() as conn:
        conn.execute("DELETE FROM papers WHERE id=?", (paper_id,))
        conn.execute("DELETE FROM chunks WHERE paper_id=?", (paper_id,))
        conn.execute("DELETE FROM refs WHERE paper_id=?", (paper_id,))
        conn.execute("DELETE FROM translations WHERE paper_id=?", (paper_id,))
    if async_cleanup:
        _th.Thread(target=_cleanup_after_delete, args=(meta,), daemon=True).start()
    else:
        _cleanup_after_delete(meta)


def _cleanup_after_delete(meta: dict | None) -> None:
    """删论文后的收尾：文件清理 + 版本号递增（可在后台执行）。"""
    _remove_assets(meta)
    bump_version()
    bump_graph_version()


def delete_all_papers(async_cleanup: bool = False) -> int:
    """清空文库；async_cleanup=True 时版本 bump 放后台。"""
    import threading as _th
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM papers").fetchall()
        metas = []
        for r in rows:
            m = dict(r)
            m["meta"] = loads(m.get("meta"), {})
            metas.append(m)
        count = len(metas)
        for table in ("papers", "chunks", "refs", "translations"):
            conn.execute(f"DELETE FROM {table}")
    for m in metas:
        _remove_assets(m)
    if async_cleanup:
        _th.Thread(target=_bump_versions_only, daemon=True).start()
    else:
        _bump_versions_only()
    return count


def _bump_versions_only() -> None:
    bump_version()
    bump_graph_version()


def batch_delete_papers(ids: list[str]) -> list[dict]:
    """单事务批量删除，返回逐条结果（含删除的 chunk / ref 数）。"""
    results: list[dict] = []
    metas: list[dict] = []
    with get_conn() as conn:
        for pid in ids:
            row = conn.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not row:
                results.append({"id": pid, "ok": False, "error": "论文不存在或已被删除",
                                "deleted_chunks": 0, "deleted_refs": 0})
                continue
            n_chunks = conn.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE paper_id=?", (pid,)).fetchone()["n"]
            n_refs = conn.execute(
                "SELECT COUNT(*) AS n FROM refs WHERE paper_id=?", (pid,)).fetchone()["n"]
            conn.execute("DELETE FROM papers WHERE id=?", (pid,))
            for table in ("chunks", "refs", "translations"):
                conn.execute(f"DELETE FROM {table} WHERE paper_id=?", (pid,))
            meta = dict(row)
            meta["meta"] = loads(meta.get("meta"), {})
            metas.append(meta)
            results.append({"id": pid, "ok": True, "deleted_chunks": n_chunks,
                            "deleted_refs": n_refs})
    for meta in metas:
        _cleanup_after_delete(meta)
    return results


# 详情接口只取必要列：papers 主键索引命中，避免读取 path/content_hash/minhash
# 等内部列与大字段（阶段 3 的 GET /api/papers/{id} ≤500ms 预算）。
_DETAIL_COLUMNS = ("id,title,authors,year,venue,abstract,doi,arxiv_id,filename,"
                   "num_pages,created_at,status,meta")


def paper_meta(paper_id: str, columns: str | None = None) -> dict | None:
    """主键查询论文元数据；columns 给定时只取指定列（详情页用）。"""
    cols = columns or "*"
    with get_conn() as conn:
        row = conn.execute(f"SELECT {cols} FROM papers WHERE id=?",
                           (paper_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["authors"] = loads(data.get("authors"), [])
    data["meta"] = loads(data.get("meta"), {})
    return data


def resolve_pdf_path(meta: dict) -> str | None:
    """把论文的 PDF 路径解析到当前环境。

    DB 中可能保存入库时的绝对路径，在其他机器或容器中不一定存在；
    按「原路径 → DATA_DIR 相对 → uploads/filename → uploads/{paper_id}_filename」逐个探测。
    """
    from ..settings import DATA_DIR as _DD  # 延迟导入防循环
    from pathlib import Path as _P
    raw = meta.get("path") or ""
    fname = meta.get("filename") or ""
    pid = meta.get("id") or ""
    cands = [raw,
             str(_P(_DD) / raw) if raw and not _P(raw).is_absolute() else "",
             str(_P(_DD) / "uploads" / fname) if fname else "",
             str(_P(_DD) / "uploads" / f"{pid}_{fname}") if fname and pid else ""]
    for c in cands:
        if c and _P(c).is_file():
            return c
    # 最后兜底：uploads 下按文件名后缀匹配
    up = _P(_DD) / "uploads"
    if fname and up.is_dir():
        for p in up.iterdir():
            if p.name.endswith(fname):
                return str(p)
    return None


# 列表接口只回这些列。刻意不含 abstract / authors / meta / toc：
# 折叠列表一行只显示「标题 + 分类 + 页数 + 状态」，展开才调 /summary 取其余字段。
# 阶段 A 前列表把 meta 的 page_flags/toc 一起算出来（每篇都要读整份页面几何），
# 541 页那篇光解析 json 就要几十毫秒，23 篇合起来响应体到 100KB 以上。
_LIST_FIELDS = ("p.id,p.title,p.category,p.year,p.num_pages,p.status,"
                "p.created_at,p.is_scanned")


def list_papers_page(q: str | None = None, category: str | None = None,
                     limit: int = 30, cursor: str | None = None) -> dict:
    """文库列表分页（阶段 A）：瘦字段 + 关键词/分类过滤 + 游标。

    游标用「已展示条数」的十进制串而不是 (created_at, id) 复合游标：
    文库量级是几十到几百篇，翻页深度很浅，offset 的可读性和调试成本远低于
    复合游标；真到几万篇再换（那时也该上搜索引擎了）。

    `total` 用 `COUNT(*) OVER()` 跟数据一起取，省一次往返——但要注意：
    过滤后为空时窗口函数没有行可依附，此时单独查一次 COUNT。
    """
    limit = max(1, min(int(limit or 30), 100))
    try:
        offset = max(0, int(cursor or 0))
    except ValueError:
        offset = 0
    where: list[str] = []
    params: list = []
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        where.append("(LOWER(p.title) LIKE ? OR LOWER(p.authors) LIKE ?)")
        params += [like, like]
    # 只有合法 key 才过滤：前端传个乱码进来不该变成「空文库」
    from .classify import CATEGORY_LABELS
    if category and category in CATEGORY_LABELS and category != "all":
        where.append("p.category = ?")
        params.append(category)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    sql = (f"SELECT {_LIST_FIELDS},"
           f"EXISTS(SELECT 1 FROM translations t WHERE t.paper_id=p.id "
           f"       AND t.lang='zh' AND {HAS_CJK_SQL_T}) AS has_translation, "
           f"COUNT(*) OVER() AS total_count "
           f"FROM papers p {clause} "
           f"ORDER BY p.created_at DESC, p.id DESC LIMIT ? OFFSET ?")
    with get_conn() as conn:
        rows = conn.execute(sql, params + [limit, offset]).fetchall()
        if rows:
            total = int(rows[0]["total_count"])
        elif offset == 0:
            total = 0
        else:
            cnt_sql = f"SELECT COUNT(*) AS n FROM papers p {clause}"
            total = int(conn.execute(cnt_sql, params).fetchone()["n"])
    papers = []
    for row in rows:
        d = dict(row)
        d.pop("total_count", None)
        d["is_scanned"] = bool(int(d.get("is_scanned") or 0))
        d["has_translation"] = bool(d.get("has_translation"))
        d["category"] = d.get("category") or "other"
        papers.append(d)
    nxt = offset + len(papers)
    return {"papers": papers, "total": total, "limit": limit,
            "next_cursor": str(nxt) if nxt < total else None}


def paper_summary(paper_id: str) -> dict | None:
    """折叠行展开时才调：摘要、作者、venue、封面、TOC 前 10 条、分类来源。

    单独做一个接口而不是把字段并回列表，是因为这些字段只有「被展开的那一篇」
    需要；23 篇里同时最多 1 篇展开（accordion），合进列表等于为 22 篇白算。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id,title,abstract,authors,year,venue,arxiv_id,num_pages,"
            "created_at,status,category,category_source,category_confidence,"
            "meta FROM papers WHERE id=?", (paper_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    meta = loads(d.pop("meta", None), {})
    d["authors"] = loads(d.get("authors"), [])
    d["abstract"] = d.get("abstract") or ""
    d["abstract_short"] = d["abstract"][:200]
    d["toc"] = [t for t in (meta.get("toc") or []) if isinstance(t, str)][:10]
    d["cover_url"] = f"/api/thumbnails/{paper_id}"
    d["category"] = d.get("category") or "other"
    d["category_source"] = d.get("category_source") or "rule"
    d["is_scanned"] = bool(meta.get("page_flags"))
    return d


def chunks_page(paper_id: str, from_page: int = 1, to_page: int = 20,
                kinds: tuple[str, ...] | None = None) -> dict | None:
    """按页区间取正文块（读者页懒加载）。

    一次拉全量在 541 页那篇上是 3248 个 paragraph + 295 个 caption，
    JSON 上兆、首屏解析卡死。按 20 页切片后，首屏只解析 ~20 页的量，
    滚动到下一页边界再拉下一片。
    """
    meta = paper_meta(paper_id, columns="id,num_pages")
    if not meta:
        return None
    total_pages = int(meta.get("num_pages") or 0)
    from_page = max(1, int(from_page or 1))
    to_page = max(from_page, int(to_page or from_page + 19))
    if total_pages:
        to_page = min(to_page, total_pages)
    sql = "SELECT * FROM chunks WHERE paper_id=? AND page>=? AND page<=?"
    params: list = [paper_id, from_page, to_page]
    if kinds:
        sql += f" AND kind IN ({','.join('?' * len(kinds))})"
        params += list(kinds)
    sql += " ORDER BY seq"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        d["bbox"] = loads(d.get("bbox"), [0, 0, 0, 0])
        d.pop("embedding", None)
        out.append(d)
    return {"paper_id": paper_id, "chunks": out, "from_page": from_page,
            "to_page": to_page, "total_pages": total_pages,
            "has_more": bool(total_pages) and to_page < total_pages}


def list_papers() -> list[dict]:
    """单条 SQL 返回文库列表：译文标记用 EXISTS 相关子查询，不再二次查表。

    阶段 3 前是「主表 + DISTINCT translations」两条 SQL，虽已避免 N+1，
    但列表接口预算 ≤800ms 要求一次往返；同时只取必要列，不取 path/content_hash
    等大字段（详情页按 id 单独取）。
    """
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT p.id,p.title,p.authors,p.year,p.venue,p.arxiv_id,p.filename,"
            "p.num_pages,p.created_at,p.status,p.meta,"
            "EXISTS(SELECT 1 FROM translations t WHERE t.paper_id=p.id "
            f"       AND t.lang='zh' AND {HAS_CJK_SQL_T}) AS has_translation "
            "FROM papers p ORDER BY p.created_at DESC").fetchall()
    out = []
    for row in rows:
        data = dict(row)
        data["authors"] = loads(data.get("authors"), [])
        meta = loads(data.get("meta"), {})
        data["page_flags"] = meta.get("page_flags", {})
        data["toc"] = meta.get("toc", [])
        data["is_scanned"] = bool(meta.get("page_flags"))
        data["has_translation"] = bool(data.get("has_translation"))
        # 不再回传原始 meta：它的内容已拆成 page_flags/toc/is_scanned 三个字段，
        # 整份塞回会让响应从 100KB 涨到 245KB（阶段 4 压测实测），而列表页一个
        # 字段都不用。详情接口 GET /api/papers/{id} 仍返回完整 meta。
        data.pop("meta", None)
        out.append(data)
    return out


def _list_bucket(q: str | None, category: str | None,
                 limit: int, cursor: str | None) -> tuple:
    return (q or "", category or "", int(limit or 30), str(cursor or ""))


def list_papers_payload(q: str | None = None, category: str | None = None,
                        limit: int = 30,
                        cursor: str | None = None) -> bytes:
    """返回列表接口的响应字节（已序列化），按「版本号 + 查询参数」缓存。

    为什么缓存整份响应而不是只缓存行数据：阶段 4 压测实测，单次
    `GET /api/papers` 的 CPU 成本约 55ms——SQL 取 23 行 24ms、FastAPI 的
    `jsonable_encoder` 22ms、`json.dumps` 3ms、gzip 6ms。uvicorn 单 worker
    受 GIL 限制只能跑满一个核，于是 2 worker 的吞吐被钉在 ~36 req/s，
    50 并发下列表 P95 直接冲到 1.7s，远超 800ms 预算。

    阶段 A 起列表带 q/category/limit/cursor，缓存按参数组合分桶（见 `_list_cache`
    注释）：不分桶会让「筛 NLP」的响应被「全部」复用，翻页时更会互相顶掉。

    失效口径与图谱缓存一致：`bump_graph_version()` 在每次 papers/refs 写操作
    时递增版本，跨进程可见（PG 多 worker 也不会各缓各的）。额外加 30s TTL 兜底，
    防止将来新增写路径漏掉 bump 时永久脏读。
    """
    key = _list_bucket(q, category, limit, cursor)
    stamp = graph_version()
    bucket = _list_cache["buckets"].get(key)
    if bucket and bucket["stamp"] == stamp and time.time() - bucket["at"] < _LIST_TTL_S:
        return bucket["body"]
    with _list_lock:
        bucket = _list_cache["buckets"].get(key)
        if bucket and bucket["stamp"] == stamp and time.time() - bucket["at"] < _LIST_TTL_S:
            return bucket["body"]
        data = list_papers_page(q, category, limit, cursor)
        # ensure_ascii=False 与 FastAPI 默认的 JSONResponse 保持一致，
        # 否则中文标题与分类名会变成 \uXXXX，响应体积翻倍。
        body = json.dumps(data, ensure_ascii=False,
                          default=str).encode("utf-8")
        if len(_list_cache["buckets"]) >= _LIST_BUCKET_MAX:
            oldest = min(_list_cache["buckets"].items(), key=lambda kv: kv[1]["at"])
            _list_cache["buckets"].pop(oldest[0], None)
        _list_cache["buckets"][key] = {"stamp": stamp, "body": body,
                                       "gz": b"", "at": time.time()}
        _list_cache["stamp"] = stamp
        return body


def list_papers_gzip(q: str | None = None, category: str | None = None,
                     limit: int = 30, cursor: str | None = None) -> bytes:
    """返回列表响应的 gzip 字节（与 payload 同一分桶缓存）。

    为什么要在缓存里预压缩：Starlette 的 GZipMiddleware 默认 `compresslevel=9`，
    且 128KB 以下的内联压缩会**阻塞事件循环**——100KB 的列表响应每次请求
    要占 5–7ms 单核时间，50 并发下列表 P95 因此被拉到 2s 以上（阶段 4 实测）。
    压缩结果只跟响应体有关，按同一版本号缓存后，热路径只剩一次内存拷贝。
    """
    body = list_papers_payload(q, category, limit, cursor)
    key = _list_bucket(q, category, limit, cursor)
    with _list_lock:
        bucket = _list_cache["buckets"].get(key)
        if bucket and bucket.get("gz"):
            return bucket["gz"]
        gz = gzip.compress(body, compresslevel=6, mtime=0)
        if bucket is not None:
            bucket["gz"] = gz
        return gz


def reset_list_cache() -> None:
    """清空列表响应缓存（测试用；正常运行只靠版本号失效）。"""
    with _list_lock:
        _list_cache["buckets"].clear()
        _list_cache["stamp"] = None


def library_stats() -> dict:
    """单条聚合 SQL 统计文库规模，替代逐篇 `chunks_of()` 的 Python 循环。

    阶段 3 前 `GET /api/papers/stats` 对每篇论文把全部 chunk 读进 Python
    再计数（23 篇 × 全表扫描），还额外触发 `_load_index()` 构建 BM25 索引；
    现在全部计数在数据库内用 COUNT/GROUP BY 完成，一次往返、零行读入内存。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT "
            "(SELECT COUNT(*) FROM papers) AS papers, "
            "(SELECT COUNT(*) FROM chunks) AS chunks, "
            "(SELECT COUNT(*) FROM refs) AS refs, "
            "(SELECT COUNT(*) FROM translations) AS translations, "
            "(SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL) AS vectors, "
            "(SELECT COUNT(*) FROM chunks WHERE kind='ocr') AS ocr_chunks, "
            "(SELECT COUNT(*) FROM papers WHERE status='ready') AS ready_papers"
        ).fetchone()
    d = dict(row)
    return {k: int(v or 0) for k, v in d.items()}


def chunks_of(paper_id: str, kinds: tuple[str, ...] | None = None) -> list[dict]:
    sql = "SELECT * FROM chunks WHERE paper_id=?"
    params: list = [paper_id]
    if kinds:
        placeholders = ",".join("?" * len(kinds))
        sql += f" AND kind IN ({placeholders})"
        params += list(kinds)
    sql += " ORDER BY seq"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        d["bbox"] = loads(d.get("bbox"), [0, 0, 0, 0])
        d.pop("embedding", None)
        out.append(d)
    return out


def refs_of(paper_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM refs WHERE paper_id=? ORDER BY id",
                            (paper_id,)).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# 索引
# --------------------------------------------------------------------------
class BM25:
    def __init__(self, docs: list[list[str]]):
        self.docs = docs
        self.doc_len = [len(d) for d in docs]
        self.avgdl = (sum(self.doc_len) / len(docs)) if docs else 0.0
        self.df = Counter()
        for d in docs:
            self.df.update(set(d))
        self.n = len(docs)

    def score(self, query: list[str]) -> np.ndarray:
        if not self.docs:
            return np.zeros(0)
        k1, b = 1.5, 0.75
        scores = np.zeros(self.n)
        for term in query:
            df = self.df.get(term, 0)
            if df == 0:
                continue
            idf = math.log(1 + (self.n - df + 0.5) / (df + 0.5))
            for i, doc in enumerate(self.docs):
                tf = doc.count(term)
                if not tf:
                    continue
                dl = self.doc_len[i] or 1
                scores[i] += idf * (tf * (k1 + 1)) / (
                    tf + k1 * (1 - b + b * dl / (self.avgdl or 1)))
        return scores


def _load_index():
    """加载 BM25 索引与块元信息。

    PG 模式：不拉 embedding（向量检索改走 SQL + HNSW），内存占用显著下降；
    SQLite 模式：保留原逻辑，embedding 仍在内存，供 _cosine 使用。

    热路径不加锁：早先每次检索都在 `_index_lock` 里做一次
    `COUNT(*) + MAX(seq)` 再判断缓存，50 并发下所有检索被这把锁串行化，
    单次 chat 的 p50 从 80ms 涨到 900ms（阶段 4 实测）。现在索引新鲜度
    用 2s 时间窗判断，窗口内直接返回缓存，既不加锁也不打 DB；窗口外才
    取锁核对版本。新论文最多晚 2s 进入检索，对交互无感。
    """
    global _cache
    now = time.time()
    if (_cache.get("bm25") is not None
            and now - float(_cache.get("checked_at") or 0) < _INDEX_TTL_S):
        return _cache

    # 窗口外：只让一个线程去核对/重建，其余线程立刻拿旧索引继续服务
    # （stale-while-revalidate）。压测期间上传会持续写 chunk，chunk 数一变就要
    # 重建（实测 190~770ms）；若让读请求排队等这把锁，50 并发下 chat 的 p50
    # 会从 60ms 涨到 1.8s，而 CPU 只有 188%——时间全花在等锁上。
    # 唯一例外是冷启动：还没有任何索引时必须等，否则无索引可用。
    got = _index_lock.acquire(blocking=False)
    if not got:
        if _cache.get("bm25") is not None:
            return _cache
        _index_lock.acquire()
        got = True
    try:
        if (_cache.get("bm25") is not None
                and time.time() - float(_cache.get("checked_at") or 0) < _INDEX_TTL_S):
            return _cache
        with get_conn() as conn:
            # rowid 在 PG 不存在，统一用 COUNT + MAX(seq) 作为失效判据
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(MAX(seq),0) AS m FROM chunks").fetchone()
            count, max_seq = row["n"], row["m"]
        key = (count, max_seq)
        if _cache.get("key") == key and _cache.get("bm25") is not None:
            _cache["checked_at"] = time.time()
            return _cache
        # 上传持续写入时 chunk 数每秒都在变，重建要 190~770ms。若一变就重建，
        # 每个 worker 每 2s 会烧掉一次全库分词，纯属浪费；限频到 3s 一次。
        # 稠密检索走 SQL，新论文立刻可被向量命中，这里只影响 BM25 关键词召回，
        # 最多晚 3s，交互上无感。
        if (_cache.get("bm25") is not None
                and time.time() - float(_cache.get("rebuilt_at") or 0)
                < _INDEX_MIN_REBUILD_S):
            _cache["checked_at"] = time.time()
            return _cache

        cols = "id,paper_id,page,bbox,section,kind,text,seq" if IS_PG else \
               "id,paper_id,page,bbox,section,kind,text,embedding,seq"
        with get_conn() as conn:
            rows = conn.execute(f"SELECT {cols} FROM chunks ORDER BY seq").fetchall()

        meta, vectors, docs = [], [], []
        for row in rows:
            d = dict(row)
            vec = d.pop("embedding", None)
            if IS_PG:
                # PG 模式不加载向量，meta 顺序即检索对齐依据（id 稳定）
                meta.append(d)
                docs.append(tokenize(d["text"]))
                continue
            if vec is None:
                continue
            try:
                arr = decode_vector(vec)
            except ValueError:
                continue
            if arr.size != EMBEDDING_DIM:
                fixed = np.zeros(EMBEDDING_DIM, dtype=np.float32)
                fixed[:min(EMBEDDING_DIM, arr.size)] = arr[:EMBEDDING_DIM]
                arr = fixed
            norm = np.linalg.norm(arr)
            meta.append(d)
            vectors.append(arr / norm if norm else arr)
            docs.append(tokenize(d["text"]))
        _cache = {
            "key": key,
            "meta": meta,
            "vectors": np.vstack(vectors) if vectors else np.zeros((0, EMBEDDING_DIM)),
            "bm25": BM25(docs),
            "docs": docs,
            "checked_at": time.time(),
            "rebuilt_at": time.time(),
        }
        return _cache
    finally:
        if got:
            _index_lock.release()


def _cosine(query_vec: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    if matrix.size == 0:
        return np.zeros(0)
    return matrix @ query_vec


def _dense_scores(query_vec: np.ndarray, meta: list[dict]) -> np.ndarray:
    """按 meta 顺序返回稠密相似度。

    PG：SQL + HNSW 计算 `1 - (embedding <=> vec)`，只取存在的向量行，再按 id 对齐；
    SQLite：沿用加载好的内存矩阵做点积。
    """
    if not IS_PG:
        matrix = _cache.get("vectors")
        if matrix is None:
            matrix = np.zeros((0, EMBEDDING_DIM))
        return _cosine(query_vec, matrix)
    if not meta:
        return np.zeros(0)
    vec = np.asarray(query_vec, dtype=np.float32)
    if vec.size != EMBEDDING_DIM:
        fixed = np.zeros(EMBEDDING_DIM, dtype=np.float32)
        fixed[:min(EMBEDDING_DIM, vec.size)] = vec[:EMBEDDING_DIM]
        vec = fixed
    literal = "[" + ",".join(f"{float(x):.9g}" for x in vec.tolist()) + "]"
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, 1 - (embedding <=> %s::vector) AS score "
            "FROM chunks WHERE embedding IS NOT NULL", (literal,)).fetchall()
    scores = {r["id"]: float(r["score"]) for r in rows}
    return np.asarray([scores.get(m["id"], 0.0) for m in meta], dtype=np.float64)


def hybrid_search(query: str, paper_ids: list[str] | None = None,
                  top_k: int = RETRIEVE_TOP_K, per_paper: int | None = None) -> list[dict]:
    """BM25 稀疏 + Dense 稠密，RRF 融合；返回带页码/bbox 的证据块。

    检索前做两类查询扩展：
    1. 希腊字母英文名 → 符号（beta1 → β1），匹配论文里的数学写法；
    2. 中文问题经 LLM 改写为英文关键词，解决中英文语料不匹配。
    """
    index = _load_index()
    meta = index["meta"]
    if not meta:
        return []
    greek = expand_greek(query)
    rewrite = rewrite_query(query)
    base = " ".join(x for x in (query, greek) if x)
    bm25 = index["bm25"].score(tokenize(base))
    dense = _dense_scores(embed_query(" ".join(x for x in (base, rewrite) if x)),
                          meta)
    bm25_norm = bm25 / (bm25.max() or 1)
    dense_norm = dense / (dense.max() or 1)
    rrf = 1 / (60 + _rank(bm25)) + 1 / (60 + _rank(dense))
    combined = rrf + 0.15 * bm25_norm + 0.25 * dense_norm
    if rewrite:
        # 改写后的英文关键词单独跑一遍 BM25 并参与融合：
        # 中文原查询的单字 token 在英文语料里无区分度，会稀释聚焦术语
        bm25_rw = index["bm25"].score(tokenize(
            " ".join(x for x in (rewrite, greek) if x)))
        rw_norm = bm25_rw / (bm25_rw.max() or 1)
        combined = combined + 1 / (60 + _rank(bm25_rw)) + 0.20 * rw_norm

    # 只物化「可能进入结果集」的候选，不再为全部 8527 个 chunk 构造字典。
    # 原来对每个 chunk 都做 json.loads(bbox) + 建 dict，单次检索要解析 8527 次
    # JSON（实测占 78ms 里的 40ms），而最终只返回 top_k 条。
    # 这里先按分数取前 N 个下标（N 远大于 top_k，保证过滤后仍够），再物化。
    order = np.argsort(-combined)
    want = top_k * (20 if per_paper else 4) + 64
    results = []
    for i in order:
        idx = int(i)
        if len(results) >= want:
            break
        m = meta[idx]
        if paper_ids and m["paper_id"] not in paper_ids:
            continue
        if m["kind"] in ("heading", "reference"):
            continue
        results.append({
            "chunk_id": m["id"],
            "paper_id": m["paper_id"],
            "page": m["page"],
            "bbox": json.loads(m["bbox"]) if isinstance(m["bbox"], str) else m["bbox"],
            "section": m["section"],
            "kind": m["kind"],
            "text": m["text"],
            "score": float(combined[idx]),
            "dense_score": float(dense[idx]),
            "bm25_score": float(bm25_norm[idx]),
        })
    results.sort(key=lambda r: r["score"], reverse=True)
    if per_paper:
        counts: Counter = Counter()
        filtered = []
        for r in results:
            if counts[r["paper_id"]] >= per_paper:
                continue
            counts[r["paper_id"]] += 1
            filtered.append(r)
        results = filtered
    return results[:top_k]


def _rank(scores: np.ndarray) -> np.ndarray:
    order = np.argsort(-scores)
    ranks = np.empty_like(order)
    ranks[order] = np.arange(len(scores))
    return ranks


# --------------------------------------------------------------------------
# 长文档分层检索：章节级粗索引 → 块级下钻
# --------------------------------------------------------------------------
_sec_cache: dict = {"key": None, "meta": [], "vectors": None, "bm25": None}


def _load_section_index() -> dict:
    """章节级粗索引：把每篇论文的同一章节（无章节信息时按 10 页分带）聚合为一个节点。

    面向 500+ 页长文档：全局 top_k 容易被少数长文的密集段落挤占，
    先在章节级定位相关区域再下钻块级，可以显著提高长文召回的覆盖度。
    索引与块级缓存同 key，随论文增删一起失效重建。
    """
    index = _load_index()
    key = index.get("key")
    if _sec_cache.get("key") == key and _sec_cache.get("vectors") is not None:
        return _sec_cache
    groups: dict[tuple, list[int]] = {}
    for i, m in enumerate(index["meta"]):
        if m["kind"] in ("heading", "reference"):
            continue
        sec = m.get("section") or f"pages {(int(m['page']) - 1) // 10 * 10 + 1}-" \
                                   f"{(int(m['page']) - 1) // 10 * 10 + 10}"
        groups.setdefault((m["paper_id"], sec), []).append(i)
    if IS_PG:
        # PG 模式：按需取向量（仅分层检索触发），按 id 对齐到 meta 顺序
        with get_conn() as conn:
            vrows = conn.execute(
                "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL").fetchall()
        by_id = {r["id"]: decode_vector(r["embedding"]) for r in vrows}
        V = np.asarray([by_id.get(m["id"], np.zeros(EMBEDDING_DIM, np.float32))
                        for m in index["meta"]], dtype=np.float32)
    else:
        V = index["vectors"]
    meta, vecs, docs = [], [], []
    for (pid, sec), idxs in groups.items():
        v = V[idxs].mean(axis=0)
        norm = float(np.linalg.norm(v)) or 1.0
        meta.append({"paper_id": pid, "section": sec, "idxs": idxs})
        vecs.append((v / norm).astype(np.float32))
        docs.append(tokenize(sec + " " + " ".join(
            index["meta"][i]["text"][:80] for i in idxs[:6])))
    _sec_cache.update({
        "key": key,
        "meta": meta,
        "vectors": np.vstack(vecs) if vecs else np.zeros((0, EMBEDDING_DIM), np.float32),
        "bm25": BM25(docs),
    })
    return _sec_cache


def hierarchical_search(query: str, paper_ids: list[str] | None = None,
                        top_k: int = RETRIEVE_TOP_K,
                        sections: int = 6, per_section: int = 3) -> list[dict]:
    """长文档分层检索：章节级定位 → 块级下钻 → 与全局检索 RRF 合并。

    返回结构与 hybrid_search 一致，额外带 `via` 标记命中路径。
    """
    index = _load_index()
    if not index["meta"]:
        return []
    sec = _load_section_index()
    if not sec["meta"]:
        return hybrid_search(query, paper_ids, top_k)

    greek = expand_greek(query)
    rewrite = rewrite_query(query)
    base = " ".join(x for x in (query, greek) if x)
    qv = embed_query(" ".join(x for x in (base, rewrite) if x))

    # 第一层：章节级粗排
    sec_dense = _cosine(qv, sec["vectors"])
    sec_bm25 = sec["bm25"].score(tokenize(base))
    sec_comb = 1 / (60 + _rank(sec_dense)) + 1 / (60 + _rank(sec_bm25))
    picked: list[int] = []
    chosen_secs: set[tuple] = set()
    for si in np.argsort(-sec_comb):
        sm = sec["meta"][si]
        if sec_comb[si] <= 0:
            break
        if paper_ids and sm["paper_id"] not in paper_ids:
            continue
        chosen_secs.add((sm["paper_id"], sm["section"]))
        picked.extend(sm["idxs"])
        if len(chosen_secs) >= sections:
            break
    if not picked:
        return hybrid_search(query, paper_ids, top_k)

    # 第二层：只在命中章节内做块级排序
    picked_arr = np.array(sorted(set(picked)))
    bm = index["bm25"].score(tokenize(base))[picked_arr]
    dn = _dense_scores(qv, index["meta"])[picked_arr]
    sub_comb = 1 / (60 + _rank(bm)) + 1 / (60 + _rank(dn))
    hier: list[dict] = []
    sec_count: Counter = Counter()
    for pos in np.argsort(-sub_comb):
        m = index["meta"][picked_arr[pos]]
        if m["kind"] in ("heading", "reference"):
            continue
        skey = (m["paper_id"], m.get("section") or "")
        if sec_count[skey] >= per_section:
            continue
        sec_count[skey] += 1
        hier.append({
            "chunk_id": m["id"], "paper_id": m["paper_id"], "page": m["page"],
            "bbox": json.loads(m["bbox"]) if isinstance(m["bbox"], str) else m["bbox"],
            "section": m["section"], "kind": m["kind"], "text": m["text"],
            "score": float(sub_comb[pos]),
            "dense_score": float(dn[pos]), "bm25_score": float(bm[pos]),
        })

    # 与全局检索结果 RRF 合并，两种路径互相兜底
    global_hits = hybrid_search(query, paper_ids, top_k=top_k * 3)
    rank_g = {h["chunk_id"]: r for r, h in enumerate(global_hits)}
    rank_h = {h["chunk_id"]: r for r, h in enumerate(hier)}
    byid = {h["chunk_id"]: h for h in global_hits + hier}
    merged = []
    for cid in set(rank_g) | set(rank_h):
        in_g, in_h = cid in rank_g, cid in rank_h
        s = 1 / (60 + rank_g.get(cid, 100_000)) + 1 / (60 + rank_h.get(cid, 100_000))
        h = dict(byid[cid])
        h["score"] = s
        h["via"] = ("hierarchical+global" if in_g and in_h
                    else "hierarchical" if in_h else "global")
        merged.append(h)
    merged.sort(key=lambda x: x["score"], reverse=True)
    return merged[:top_k]


def index_stats() -> dict:
    index = _load_index()
    if IS_PG:
        with get_conn() as conn:
            nv = conn.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE embedding IS NOT NULL").fetchone()["n"]
        vectors = int(nv)
    else:
        vectors = int(index["vectors"].shape[0]) if index["vectors"] is not None else 0
    return {
        "chunks": len(index["meta"]),
        "vectors": vectors,
        "dim": EMBEDDING_DIM,
    }


def enrich_paper(paper_id: str) -> None:
    """后台线程：用 arXiv 元数据补全 title/authors/year/abstract。失败不影响主流程。"""
    from .arxiv import base_id, metadata as arxiv_metadata

    meta = paper_meta(paper_id)
    if not meta:
        return
    aid = (meta.get("arxiv_id") or "").strip()
    if not aid:
        return
    bid = base_id(aid)
    if not bid:
        return
    try:
        result = arxiv_metadata([bid])
    except Exception as exc:
        # 网络/限流失败只记 meta，不打日志（后台线程）
        _mark_enrich_failed(paper_id, str(exc))
        return
    entry = result.get(bid)
    if not entry:
        _mark_enrich_failed(paper_id, "arXiv 未命中")
        return
    patch = {}
    if entry.get("title"):
        patch["title"] = entry["title"]
    if entry.get("authors"):
        patch["authors"] = json.dumps(entry["authors"], ensure_ascii=False)
    if entry.get("year"):
        patch["year"] = entry["year"]
    if entry.get("summary"):
        patch["abstract"] = entry["summary"]
    if patch:
        # 合成新 meta：保留原有 toc/page_flags，加 enriched=true
        old_meta = meta.get("meta") or {}
        new_meta = {**old_meta, "enriched": True, "enriched_at": now()}
        with get_conn() as conn:
            cols = ",".join(patch.keys()) + ",meta"
            placeholders = ",".join(["?"] * (len(patch) + 1))
            conn.execute(
                f"UPDATE papers SET {cols}=? WHERE id=?",
                tuple(list(patch.values()) + [json.dumps(new_meta, ensure_ascii=False),
                                               paper_id]))
        # 补全标题/作者也是一次 papers 写操作：不 bump 的话列表响应缓存
        # 会一直返回旧标题，直到下一次入库/删除把它顶掉。
        bump_graph_version()


def _mark_enrich_failed(paper_id: str, reason: str) -> None:
    with get_conn() as conn:
        row = conn.execute("SELECT meta FROM papers WHERE id=?", (paper_id,)).fetchone()
        if not row:
            return
        old = loads(row["meta"], {})
        if not isinstance(old, dict):
            old = {}
        old["enriched"] = False
        old["enriched_reason"] = reason[:200]
        conn.execute("UPDATE papers SET meta=? WHERE id=?",
                     (json.dumps(old, ensure_ascii=False), paper_id))


_AFFIL_RE = re.compile(
    r"(?i)(universit|institut|laborator|department|school of|college|academy|"
    r"google|microsoft|meta ai|deepmind|openai|nvidia|ibm|tencent|alibaba|"
    r"bytedance|baidu|huawei|research)")
_EMAIL_RE = re.compile(r"\S+@\S+")
_affil_cache: dict[str, list[str]] = {}


def affiliations_of(paper_id: str, limit: int = 6) -> list[str]:
    """从首页保守抽取作者机构：只认含机构关键词的行，去掉邮箱。

    优先用已解析切片；解析器丢弃作者块时，退回原始 PDF 首页文本（标题到
    Abstract 之间）。扫描件且无文本层时返回空列表，不用 LLM 猜测。
    """
    if paper_id in _affil_cache:
        return _affil_cache[paper_id]
    out: list[str] = []
    seen: set[str] = set()

    def take(text: str) -> bool:
        text = _EMAIL_RE.sub("", text or "").strip(" ,;*†‡")
        text = re.sub(r"\s+", " ", text)
        if not 6 <= len(text) <= 200 or not _AFFIL_RE.search(text):
            return False
        if re.match(r"(?i)^arxiv", text) or text in seen:
            return False
        seen.add(text)
        out.append(text)
        return len(out) >= limit

    # 原始 PDF 首页（标题→Abstract）最干净，优先使用
    meta = paper_meta(paper_id)
    path = resolve_pdf_path(meta) if meta else None
    if path:
        try:
            import pymupdf
            with pymupdf.open(path) as doc:
                if len(doc):
                    text = doc[0].get_text("text")
                    head = re.split(r"(?im)^\s*(abstract|摘要)\b", text)[0]
                    for line in head.splitlines():
                        if take(line):
                            break
        except Exception:
            pass

    if not out:
        # 扫描件走 OCR 切片兜底
        rows = query(
            "SELECT text,section FROM chunks WHERE paper_id=? AND page=1 "
            "AND kind IN ('paragraph','ocr','heading') ORDER BY seq LIMIT 60",
            (paper_id,))
        for r in rows:
            section = (r["section"] or "").lower()
            if section.startswith(("introduction", "1 introduction", "引言")):
                break
            if section.startswith(("abstract", "摘要")):
                continue  # 摘要里可能提到机构，但不算作者单位
            if take(r["text"] or ""):
                break

    _affil_cache[paper_id] = out
    return out
