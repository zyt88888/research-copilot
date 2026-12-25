"""论文存储与混合检索（BM25 + 稠密向量 + RRF 融合）。

索引在进程内缓存，写操作递增 version，检索端按 version 懒重建。
"""
from __future__ import annotations

import gzip
import json
import os
import math
import re
import threading
import time
from collections import Counter
from datetime import datetime, timezone

import numpy as np

from ..db import (HAS_CJK_SQL_T, IS_PG, decode_vector,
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

# 索引缓存按用户隔离（提示词 4.9 泄漏点 4）。
# 阶段 B 前这里是单份 `_cache`，key 只有 (count, max_seq)——多租户下最隐蔽的
# 越权：A 的检索会命中 B 的论文，因为索引里装的是全表 chunk，过滤只发生在
# 返回结果之后（甚至根本没有过滤）。现在 key 是 user_id，装载 SQL 也带
# `WHERE user_id=?`，缓存与数据两层都收口。
_caches: dict[str, dict] = {}
_caches_lock = threading.Lock()
_version = 0
_rewrite_cache: dict[str, str] = {}
# 列表接口的已序列化响应缓存（见 list_papers_payload）。
# 阶段 A 起列表支持 q/category/cursor/limit，缓存按「参数组合」分桶：
# `buckets[(user_id, q, category, limit, cursor)] = {stamp, body, gz, at}`。
# 不按参数分桶会让「筛了 NLP」的响应被「全部」复用；不按用户分桶则更糟——
# A 会直接看到 B 的文库（响应体缓存是原样字节，没有任何二次过滤的机会）。
_list_cache: dict = {"buckets": {}, "stamp": None}
_list_lock = threading.Lock()
_LIST_TTL_S = 30.0
_LIST_BUCKET_MAX = 64          # 参数组合上限，防止任意 q 把内存撑爆


def _cache_for(user_id: str) -> dict:
    """取用户的索引缓存槽位；不存在则建一个空槽。"""
    with _caches_lock:
        cache = _caches.get(user_id)
        if cache is None:
            cache = {"version": -1, "meta": [], "vectors": None, "bm25": None,
                     "doc_len": [], "avgdl": 0.0, "checked_at": 0.0, "rebuilt_at": 0.0}
            _caches[user_id] = cache
        return cache


def forget_user(user_id: str) -> None:
    """清掉某个用户的全部进程内缓存（删库、游客清理、账号注销时调用）。

    不清理的话「删完还能搜到」——索引里存的是正文与向量，删表不会自动失效。
    """
    with _caches_lock:
        _caches.pop(user_id, None)
    with _sec_lock:
        _sec_caches.pop(user_id, None)
    with _list_lock:
        for key in [k for k in _list_cache["buckets"] if k and k[0] == user_id]:
            _list_cache["buckets"].pop(key, None)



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


def bump_graph_version(user_id: str) -> None:
    """图谱/列表缓存版本号递增，使该用户的 graph_cache 与列表响应失效。

    version 是全局单调的（表主键），但「当前版本」按用户取 MAX——这样既不用
    改主键（(user_id, version) 复合主键要重建表），又能保证 A 的写操作
    不会连带清掉 B 的列表缓存（那会让多用户场景下缓存命中率掉到 0）。
    """
    # data 列是 NOT NULL，用 'null' 作为“无缓存”哨兵：
    # json.loads('null') 得到 None，graph_cache_get 调用方按未命中处理
    execute("INSERT INTO graph_cache(user_id,version,data,updated_at) "
            "VALUES(?, (SELECT COALESCE(MAX(version),0)+1 FROM graph_cache), "
            "'null', ?) ON CONFLICT(version) DO UPDATE SET "
            "user_id=excluded.user_id, updated_at=excluded.updated_at",
            (user_id, now()))
    # 清掉该用户的旧缓存（每个用户只保留自己最新 version 的那一行）
    execute("DELETE FROM graph_cache WHERE user_id=? AND version != "
            "(SELECT MAX(version) FROM graph_cache WHERE user_id=?)",
            (user_id, user_id))


def graph_version(user_id: str) -> int:
    rows = query("SELECT COALESCE(MAX(version),0) as v FROM graph_cache WHERE user_id=?",
                 (user_id,))
    return rows[0]["v"] if rows else 0


def graph_cache_get(user_id: str, version: int) -> dict | None:
    rows = query("SELECT data FROM graph_cache WHERE user_id=? AND version=? "
                 "AND data IS NOT NULL", (user_id, version))
    if not rows:
        return None
    try:
        return json.loads(rows[0]["data"])
    except (TypeError, json.JSONDecodeError):
        return None


def graph_cache_put(user_id: str, version: int, data: dict) -> None:
    execute("INSERT INTO graph_cache(user_id,version,data,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(version) DO UPDATE SET user_id=excluded.user_id, "
            "data=excluded.data, updated_at=excluded.updated_at",
            (user_id, version, json.dumps(data, ensure_ascii=False, default=str), now()))



def save_paper(user_id: str, parsed: dict, path: str, paper_id: str,
               overwrite_id: str | None = None, on_phase=None,
               category: dict | None = None) -> str:
    """写入论文与分块；overwrite 时替换同一 user 下同一 id 的旧内容。

    on_phase(stage) 可选回调：在「生成向量」「写入索引」两个真实动作开始前
    上报，供上传任务显示细分阶段；不传时行为与原来完全一致。

    category 是分类结果（见 services/classify.py）。由调用方算好再传进来，
    而不是在这里算：上传流程要单独上报 `classifying` 阶段，分类必须发生在
    embedding 之前，放在 save_paper 里就没法用同一个 job 记录阶段了。

    user_id 是第一参数（提示词 4.9 的统一做法）：所有写路径都必须显式带上
    归属，绝不允许「忘了传就写成公共数据」——那正是跨租户泄漏的起点。
    """
    pid = overwrite_id or paper_id
    cat = category or {"category": "other", "subcategory": "",
                       "source": "rule", "confidence": 0.0}
    if overwrite_id:
        # 重新解析同一篇时，用户手工改过的分类不能被机器覆盖。
        # 这里带 user_id 过滤：拿别人的 id 来 overwrite 只会查不到，落到下方
        # 的普通插入分支，paper_id 冲突时由唯一约束失败——不会改到别人的行。
        prev_rows = query(
            "SELECT category, subcategory, category_source FROM papers "
            "WHERE id=? AND user_id=?", (pid, user_id))
        if prev_rows and (prev_rows[0]["category_source"] or "") == "manual":
            cat = {"category": prev_rows[0]["category"],
                   "subcategory": prev_rows[0]["subcategory"] or "",
                   "source": "manual", "confidence": 1.0}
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
            # 删除也带 user_id：万一传入的是别人的 paper_id，这里一条都删不掉
            conn.execute("DELETE FROM chunks WHERE paper_id=? AND user_id=?",
                         (pid, user_id))
            conn.execute("DELETE FROM refs WHERE paper_id=? AND user_id=?",
                         (pid, user_id))
            conn.execute("DELETE FROM translations WHERE paper_id=? AND user_id=?",
                         (pid, user_id))
        conn.execute(
            "INSERT OR REPLACE INTO papers (id,user_id,title,authors,year,venue,abstract,"
            "doi,arxiv_id,filename,path,num_pages,content_hash,minhash,status,meta,"
            "category,subcategory,category_source,category_confidence,is_scanned,"
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, user_id, parsed["title"],
             json.dumps(parsed.get("authors") or [], ensure_ascii=False),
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
             cat["category"], cat.get("subcategory") or "",
             cat["source"], float(cat.get("confidence") or 0),
             1 if scanned else 0, now()))
        conn.executemany(
            "INSERT OR REPLACE INTO chunks (id,user_id,paper_id,page,bbox,section,level,"
            "kind,text,seq,embedding) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(f"{pid}:{c['id']}", user_id, pid, c["page"], json.dumps(c["bbox"]),
             c.get("section"), c.get("level", 0), c["kind"], c["text"], c["seq"],
             encode_vector(vectors[i]) if i < len(vectors) else None)
             for i, c in enumerate(keep)])
        refs = parsed.get("refs") or []
        conn.executemany(
            "INSERT INTO refs (user_id,paper_id,raw,title,doi,arxiv_id,year) "
            "VALUES (?,?,?,?,?,?,?)",
            [(user_id, pid, r.get("raw"), r.get("title"), r.get("doi"),
              r.get("arxiv_id"), r.get("year")) for r in refs])
    bump_version()
    bump_graph_version(user_id)
    return pid


def _remove_assets(user_id: str, meta: dict | None) -> None:
    """删除论文对应的 PDF 与封面缩略图（尽力而为，文件不存在就跳过）。"""
    if not meta:
        return
    from pathlib import Path as _P
    from .thumbnails import cover_path
    # strict=True：删除只认 DB 记录的精确路径，绝不走 resolve_pdf_path 的目录
    # 扫描兜底——否则删「并存入库」的 {pid}_xxx.pdf 时，若该文件已被任务清理，
    # 兜底会按后缀命中并误删库内原论文 xxx.pdf。
    targets = [resolve_pdf_path(meta, strict=True),
               str(cover_path(user_id, meta.get("id") or ""))]
    for f in targets:
        if not f:
            continue
        try:
            _P(f).unlink(missing_ok=True)
        except OSError:
            pass


def _invalidate_library(user_id: str) -> None:
    """让读路径立刻看到「这一篇/整库已经删了」。

    必须**同步**执行。版本号与列表响应缓存是读路径的判据，把它们丢进后台
    线程就会出现一个真实窗口：`DELETE /api/papers` 已经返回 200 deleted=1，
    紧接着 `GET /api/papers` 仍命中旧缓存桶、照样把那篇列出来——用户只会
    认为「没删掉」，然后再点一次。

    相对删除本身（几千行 chunks + 磁盘文件），这三步可以忽略：
    bump_version 是内存自增，bump_graph_version 是两条小 SQL，
    reset_list_cache 是清内存字典——真正贵的是 `_remove_assets` 的磁盘 IO，
    那个才需要放后台。
    """
    bump_version()
    bump_graph_version(user_id)
    reset_list_cache(user_id)


def delete_paper(user_id: str, paper_id: str, async_cleanup: bool = False) -> None:
    """删除单篇论文的 DB 记录；async_cleanup=True 时只把**删文件**放后台。

    所有 DELETE 都带 `user_id=?`：拿别人的 paper_id 调用只会删到 0 行，
    调用方（API 层）先用 paper_meta 校验归属并对非本人返回 404。
    """
    import threading as _th
    meta = paper_meta(user_id, paper_id)
    with get_conn() as conn:
        conn.execute("DELETE FROM papers WHERE id=? AND user_id=?", (paper_id, user_id))
        conn.execute("DELETE FROM chunks WHERE paper_id=? AND user_id=?",
                     (paper_id, user_id))
        conn.execute("DELETE FROM refs WHERE paper_id=? AND user_id=?",
                     (paper_id, user_id))
        conn.execute("DELETE FROM translations WHERE paper_id=? AND user_id=?",
                     (paper_id, user_id))
    _invalidate_library(user_id)
    if async_cleanup:
        _th.Thread(target=_remove_assets, args=(user_id, meta),
                   daemon=True).start()
    else:
        _remove_assets(user_id, meta)


def delete_all_papers(user_id: str, async_cleanup: bool = False) -> int:
    """清空该用户的文库；async_cleanup=True 时只把**删文件**放后台。

    阶段 B 前这里是 `DELETE FROM papers`（不带条件）——A 点「清空文库」
    会把 B 的数据一起删掉，是破坏性最强的一个泄漏点（提示词 4.9 第 3 条）。
    """
    import threading as _th
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM papers WHERE user_id=?", (user_id,)).fetchall()
        metas = []
        for r in rows:
            m = dict(r)
            m["meta"] = loads(m.get("meta"), {})
            metas.append(m)
        count = len(metas)
        for table in ("papers", "chunks", "refs", "translations"):
            conn.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
    _invalidate_library(user_id)
    if async_cleanup:
        _th.Thread(target=_remove_assets_bulk, args=(user_id, metas),
                   daemon=True).start()
    else:
        _remove_assets_bulk(user_id, metas)
    return count


def _remove_assets_bulk(user_id: str, metas: list[dict]) -> None:
    for m in metas:
        _remove_assets(user_id, m)


def batch_delete_papers(user_id: str, ids: list[str]) -> list[dict]:
    """单事务批量删除，返回逐条结果（含删除的 chunk / ref 数）。

    越权的 id 与不存在的 id 走同一条分支：「论文不存在或已被删除」。
    不区分这两者，是为了不让人用批量接口探测别人的 paper_id 是否存在。
    """
    results: list[dict] = []
    metas: list[dict] = []
    with get_conn() as conn:
        for pid in ids:
            row = conn.execute("SELECT * FROM papers WHERE id=? AND user_id=?",
                               (pid, user_id)).fetchone()
            if not row:
                results.append({"id": pid, "ok": False, "error": "论文不存在或已被删除",
                                "deleted_chunks": 0, "deleted_refs": 0})
                continue
            n_chunks = conn.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE paper_id=? AND user_id=?",
                (pid, user_id)).fetchone()["n"]
            n_refs = conn.execute(
                "SELECT COUNT(*) AS n FROM refs WHERE paper_id=? AND user_id=?",
                (pid, user_id)).fetchone()["n"]
            conn.execute("DELETE FROM papers WHERE id=? AND user_id=?", (pid, user_id))
            for table in ("chunks", "refs", "translations"):
                conn.execute(f"DELETE FROM {table} WHERE paper_id=? AND user_id=?",
                             (pid, user_id))
            meta = dict(row)
            meta["meta"] = loads(meta.get("meta"), {})
            metas.append(meta)
            results.append({"id": pid, "ok": True, "deleted_chunks": n_chunks,
                            "deleted_refs": n_refs})
    # 整个事务提交后才失效：中途异常会回滚，此时清缓存等于白清
    if metas:
        _invalidate_library(user_id)
    for meta in metas:
        _remove_assets(user_id, meta)
    return results


# 详情接口只取必要列：papers 主键索引命中，避免读取 path/content_hash/minhash
# 等内部列与大字段（阶段 3 的 GET /api/papers/{id} ≤500ms 预算）。
_DETAIL_COLUMNS = ("id,title,authors,year,venue,abstract,doi,arxiv_id,filename,"
                   "num_pages,created_at,status,meta")


def paper_meta(user_id: str, paper_id: str, columns: str | None = None) -> dict | None:
    """主键 + 归属查询论文元数据；columns 给定时只取指定列（详情页用）。

    注意 `WHERE id=? AND user_id=?`：不是本人 → 查不到 → 调用方 404。
    刻意不先查 id 再比对 user_id，那样会把「存在但不是你的」和「不存在」
    在代码里分成两条路径，早晚有一条会不小心返回 403 或泄漏标题。
    """
    cols = columns or "*"
    with get_conn() as conn:
        row = conn.execute(f"SELECT {cols} FROM papers WHERE id=? AND user_id=?",
                           (paper_id, user_id)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["authors"] = loads(data.get("authors"), [])
    data["meta"] = loads(data.get("meta"), {})
    return data


def resolve_pdf_path(meta: dict, strict: bool = False) -> str | None:
    """把论文的 PDF 路径解析到当前环境。

    DB 中可能保存入库时的绝对路径，在其他机器或容器中不一定存在；
    按「原路径 → DATA_DIR 相对 → users/{uid}/uploads/filename →
    uploads/{paper_id}_filename」逐个探测。

    最后两档保留了阶段 B 之前的全局 uploads 目录，只用于读：存量论文（归属
    legacy 账号）的 PDF 还在老位置，迁移脚本没有搬文件——搬几十上百个 PDF
    既慢又容易中途失败，而归属校验已经在 API 层做过了，路径层面无需再隔离。
    """
    from ..settings import DATA_DIR as _DD  # 延迟导入防循环
    from pathlib import Path as _P
    raw = meta.get("path") or ""
    fname = meta.get("filename") or ""
    pid = meta.get("id") or ""
    uid = meta.get("user_id") or ""
    cands = [raw,
             str(_P(_DD) / raw) if raw and not _P(raw).is_absolute() else "",
             str(_P(_DD) / "users" / uid / "uploads" / f"{pid}_{fname}")
             if fname and pid and uid else "",
             str(_P(_DD) / "uploads" / f"{pid}_{fname}") if fname and pid else ""]
    # 无前缀的 uploads/{fname} 只用于「老库没有记录路径时」读取兼容；
    # 删除（strict=True）或已明确记录 path 时严禁退化到它——同名不同论文
    # 会互相命中，曾造成删除并存论文时误删原 PDF。
    if not strict and not raw:
        cands += [
            str(_P(_DD) / "users" / uid / "uploads" / fname)
            if fname and uid else "",
            str(_P(_DD) / "uploads" / fname) if fname else "",
        ]
    for c in cands:
        if c and _P(c).is_file():
            return c
    # 最后兜底：uploads 下按「精确文件名或 {paper_id}_文件名」匹配（含老目录）。
    # 严禁用 endswith(fname)：同名不同前缀的论文会互相命中，删除路径一旦走到
    # 这里就会误删别人的 PDF（并存入库场景已实测复现）。
    if not strict and not raw:
        exact = {fname}
        if pid:
            exact.add(f"{pid}_{fname}")
        for up in (_P(_DD) / "users" / uid / "uploads", _P(_DD) / "uploads"):
            if fname and up.is_dir():
                for p in up.iterdir():
                    if p.name in exact:
                        return str(p)
    return None



# 列表接口只回这些列。刻意不含 abstract / authors / meta / toc：
# 折叠列表一行只显示「标题 + 分类 + 页数 + 状态」，展开才调 /summary 取其余字段。
# 阶段 A 前列表把 meta 的 page_flags/toc 一起算出来（每篇都要读整份页面几何），
# 541 页那篇光解析 json 就要几十毫秒，23 篇合起来响应体到 100KB 以上。
_LIST_FIELDS = ("p.id,p.title,p.category,p.subcategory,p.year,p.num_pages,p.status,"
                "p.created_at,p.is_scanned")


def _parse_years(value) -> list[int]:
    """把年份参数归一成「升序去重的整数列表」。

    支持三种写法：`2022`、`"2022,2021"`、`[2022, 2021]`——前端的多选年份
    用逗号串传，后端展开成 `p.year IN (...)`，一次查询命中多个年份。

    非法值（空串、非数字、明显越界）一律丢弃：前端传个乱码进来不该变成
    「空文库」，也不该让整条 WHERE 变形。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = [str(v) for v in value]
    else:
        raw = str(value).split(",")
    out: set[int] = set()
    for item in raw:
        item = item.strip()
        if not item.isdigit():
            continue
        y = int(item)
        if 1000 <= y <= 2999:      # 合理出版年份区间
            out.add(y)
    return sorted(out)


def list_papers_page(user_id: str, q: str | None = None, category: str | None = None,
                     limit: int = 30, cursor: str | None = None,
                     subcategory: str | None = None, year: int | str | list[int] | None = None,
                     status: str | None = None, has_translation: bool | None = None,
                     is_scanned: bool | None = None,
                     per_category: int | None = None) -> dict:
    """文库列表分页：瘦字段 + 多维过滤 + 游标 + 按一级学科限量。

    竞赛增强（v1.6→v1.8）——「每类最多 N 篇」完全在数据库层完成：
    - **概览模式**（未施加任何额外限制条件）时，用
      `ROW_NUMBER() OVER (PARTITION BY category ORDER BY created_at DESC, id DESC)`
      给每个一级学科内部编号，子查询外 `WHERE rn <= per_category` 只留前 N 篇；
      截断发生在 SQL，不在 Python 内存里切片，分页/分类/限量三者都在 DB 层。
    - 分类（一级学科 / 二级方向）只是「在哪一类里看」的浏览维度，两者都进
      WHERE 限定范围，但**不解除**每类 N 篇上限：选中「计算机科学」或
      「自然语言处理」都仍是概览，类内最多 N 篇，不会把整类一次铺开。
    - 一旦施加任一「额外限制条件」（关键词/年份/状态/译文/扫描件），
      立即解除 N 篇上限，返回该条件下全部命中（仍走数据库分页）——
      对应「想看哪篇要再加限制条件筛选」的交互。
    - `total` 是当前可见条数（受限后），`total_all` 是不受限的命中总数，
      前端据此提示「每类最多 5 篇，筛选后可查看全部 N 篇」。

    游标仍是「已展示条数」的十进制串：文库量级几十到几百篇，翻页很浅，
    offset 的可读性远高于复合游标。`p.user_id = ?` 始终是 WHERE 第一项，
    分页/筛选都建立在「只看得到自己的论文」之上（阶段 B 隔离）。
    """
    limit = max(1, min(int(limit or 30), 100))
    try:
        offset = max(0, int(cursor or 0))
    except ValueError:
        offset = 0
    try:
        per_n = max(1, min(int(per_category), 100)) if per_category else None
    except (TypeError, ValueError):
        per_n = None

    where: list[str] = ["p.user_id = ?"]
    params: list = [user_id]
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        where.append("(LOWER(p.title) LIKE ? OR LOWER(p.authors) LIKE ?)")
        params += [like, like]
    # 只有合法 key 才过滤：前端传个乱码进来不该变成「空文库」
    from .taxonomy import DISCIPLINES, SUB_LABELS
    cat_ok = bool(category and category in DISCIPLINES and category != "all")
    if cat_ok:
        where.append("p.category = ?")
        params.append(category)
    # 二级方向 key 全局唯一，可跨学科单独使用；与一级同时传时是 AND。
    sub_ok = bool(subcategory and subcategory in SUB_LABELS)
    if sub_ok:
        where.append("p.subcategory = ?")
        params.append(subcategory)
    # 年份支持多选：year=2022,2021 → p.year IN (?,?)
    years = _parse_years(year)
    year_ok = bool(years)
    if year_ok:
        where.append("p.year IN (%s)" % ",".join("?" * len(years)))
        params += years
    status_ok = bool(status and status in ("ready", "processing", "failed", "duplicate"))
    if status_ok:
        where.append("p.status = ?")
        params.append(status)
    scanned_ok = is_scanned is not None
    if scanned_ok:
        where.append("p.is_scanned = ?")
        params.append(1 if is_scanned else 0)
    # 译文存在性用与列表列完全相同的 EXISTS 口径，避免「列显示有译文、筛选却查不到」
    trans_ok = has_translation is not None
    trans_exists = ("EXISTS(SELECT 1 FROM translations t WHERE t.paper_id=p.id "
                    f"AND t.lang='zh' AND {HAS_CJK_SQL_T})")
    if trans_ok:
        where.append(trans_exists if has_translation else f"NOT {trans_exists}")
    clause = "WHERE " + " AND ".join(where)

    # 一级学科（cat_ok）只是「看哪一类」的切换，不算下钻条件：选中
    # 「计算机科学」仍应是该类概览（每类最多 N 篇），而不是把整类一次铺开。
    # 只有「额外限制条件」（关键词/年份/状态/译文/扫描件）才解除每类 N 篇上限。
    # 分类本身——一级学科、二级方向——只是「在哪一类里看」的浏览维度：
    # 选「计算机科学」或「自然语言处理」都仍是概览（类内最多 N 篇），
    # 不会把整类一次铺开。
    drilldown = any((bool(q and q.strip()), year_ok, status_ok,
                     scanned_ok, trans_ok))
    capped = bool(per_n and not drilldown)

    with get_conn() as conn:
        if capped:
            inner = (f"SELECT {_LIST_FIELDS}, {trans_exists} AS has_translation, "
                     "ROW_NUMBER() OVER (PARTITION BY COALESCE(p.category,'other') "
                     "ORDER BY p.created_at DESC, p.id DESC) AS rn "
                     f"FROM papers p {clause}")
            sql = (f"SELECT t.*, COUNT(*) OVER() AS total_count FROM ({inner}) t "
                   "WHERE t.rn <= ? ORDER BY t.created_at DESC, t.id DESC "
                   "LIMIT ? OFFSET ?")
            rows = conn.execute(sql, params + [per_n, limit, offset]).fetchall()
            total_all = int(conn.execute(
                f"SELECT COUNT(*) AS n FROM papers p {clause}", params).fetchone()["n"])
        else:
            sql = (f"SELECT {_LIST_FIELDS}, {trans_exists} AS has_translation, "
                   f"COUNT(*) OVER() AS total_count FROM papers p {clause} "
                   "ORDER BY p.created_at DESC, p.id DESC LIMIT ? OFFSET ?")
            rows = conn.execute(sql, params + [limit, offset]).fetchall()
            total_all = None
        if rows:
            total = int(rows[0]["total_count"])
        elif offset == 0:
            total = 0
        else:
            total = int(conn.execute(
                f"SELECT COUNT(*) AS n FROM papers p {clause}", params).fetchone()["n"])
        if total_all is None:
            total_all = total
        # 年份下拉的选项来源：全库 distinct 年份，**与当前筛选无关**。
        # 若从「当前这页论文」里取年份，就会出现死循环：选了 2026 → 结果为空
        # → 下拉里只剩 2026 甚至整条空白 → 用户再也换不回别的年份。
        available_years = [int(r["year"]) for r in conn.execute(
            "SELECT DISTINCT year FROM papers WHERE user_id=? AND year IS NOT NULL "
            "ORDER BY year DESC", [user_id]).fetchall()]
        # 各一级学科的篇数（全库口径，与当前筛选无关）。
        #
        # 为什么必须有它：文库默认视图是「计算机科学」，而论文按内容自动归类。
        # 用户传一篇数学论文 → 归到「数学」→ 默认视图里这篇根本不出现，列表
        # 看起来是空的，界面却提示「已加入文库」。没有这个计数，用户既不知道
        # 自己的论文去了哪，也看不出该点哪个分类条——只能挨个点过去试。
        # 把计数摆在分类条上，「哪一类有几篇」一眼可见。
        category_counts = {}
        for r in conn.execute(
                "SELECT category, COUNT(*) AS n FROM papers WHERE user_id=? "
                "GROUP BY category", [user_id]).fetchall():
            category_counts[r["category"] or "other"] = int(r["n"] or 0)

    papers = []
    for row in rows:
        d = dict(row)
        d.pop("total_count", None)
        d.pop("rn", None)
        d["is_scanned"] = bool(int(d.get("is_scanned") or 0))
        d["has_translation"] = bool(d.get("has_translation"))
        d["category"] = d.get("category") or "other"
        d["subcategory"] = d.get("subcategory") or ""
        papers.append(d)
    nxt = offset + len(papers)
    return {"papers": papers, "total": total, "total_all": total_all,
            "per_category": per_n if capped else None, "limit": limit,
            "available_years": available_years,
            "category_counts": category_counts,
            "next_cursor": str(nxt) if nxt < total else None}


def count_papers(user_id: str) -> int:
    """该用户论文篇数（配额检查用）。"""
    rows = query("SELECT COUNT(*) AS n FROM papers WHERE user_id=?", (user_id,))
    return int(rows[0]["n"] or 0) if rows else 0


def user_storage_bytes(user_id: str) -> int:
    """该用户所有论文文件的总字节数（配额检查用）。

    按 `papers.path` 逐个 stat，而不是存一列 size：文件可能被外部删除或
    替换，落库的 size 会变成谎言；stat 失败按 0 计（文件没了就不占空间）。
    """
    total = 0
    for row in query("SELECT path FROM papers WHERE user_id=?", (user_id,)):
        try:
            total += os.path.getsize(row["path"] or "")
        except OSError:
            continue
    return total


def paper_summary(user_id: str, paper_id: str) -> dict | None:
    """折叠行展开时才调：摘要、作者、venue、封面、TOC 前 10 条、分类来源。

    单独做一个接口而不是把字段并回列表，是因为这些字段只有「被展开的那一篇」
    需要；23 篇里同时最多 1 篇展开（accordion），合进列表等于为 22 篇白算。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id,title,abstract,authors,year,venue,arxiv_id,num_pages,"
            "created_at,status,category,subcategory,category_source,category_confidence,"
            "meta FROM papers WHERE id=? AND user_id=?", (paper_id, user_id)).fetchone()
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
    d["subcategory"] = d.get("subcategory") or ""
    d["category_source"] = d.get("category_source") or "rule"
    d["is_scanned"] = bool(meta.get("page_flags"))
    return d


def chunks_page(user_id: str, paper_id: str, from_page: int = 1, to_page: int = 20,
                kinds: tuple[str, ...] | None = None) -> dict | None:
    """按页区间取正文块（读者页懒加载）。

    一次拉全量在 541 页那篇上是 3248 个 paragraph + 295 个 caption，
    JSON 上兆、首屏解析卡死。按 20 页切片后，首屏只解析 ~20 页的量，
    滚动到下一页边界再拉下一片。
    """
    meta = paper_meta(user_id, paper_id, columns="id,num_pages")
    if not meta:
        return None
    total_pages = int(meta.get("num_pages") or 0)
    from_page = max(1, int(from_page or 1))
    to_page = max(from_page, int(to_page or from_page + 19))
    if total_pages:
        to_page = min(to_page, total_pages)
    sql = "SELECT * FROM chunks WHERE paper_id=? AND user_id=? AND page>=? AND page<=?"
    params: list = [paper_id, user_id, from_page, to_page]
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


def list_papers(user_id: str) -> list[dict]:
    """单条 SQL 返回该用户文库列表（脚本与后台任务仍在用的老接口）。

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
            "FROM papers p WHERE p.user_id=? ORDER BY p.created_at DESC",
            (user_id,)).fetchall()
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


def _list_bucket(user_id: str, q: str | None, category: str | None,
                 limit: int, cursor: str | None,
                 subcategory: str | None = None, year: int | str | list[int] | None = None,
                 status: str | None = None, has_translation: bool | None = None,
                 is_scanned: bool | None = None,
                 per_category: int | None = None) -> tuple:
    # 每个筛选维度都必须进桶键：否则「全部」和「计算机+NLP+2022+有译文」
    # 会共用一份缓存字节，后者拿到前者的 23 条——缓存穿透成越权级的数据错误。
    # bool 用 None/'1'/'0' 三态区分，不能把 False 和「未筛」混为一谈。
    # 年份用归一化后的逗号串：2021,2022 与 2022,2021 是同一份缓存，
    # 且单值 2022 与多值 [2022] 也必须命中同一个桶。
    return (user_id, q or "", category or "", int(limit or 30),
            str(cursor or ""), subcategory or "",
            ",".join(str(y) for y in _parse_years(year)),
            status or "", None if has_translation is None else bool(has_translation),
            None if is_scanned is None else bool(is_scanned),
            "" if per_category is None else str(int(per_category)))



def list_papers_payload(user_id: str, q: str | None = None,
                        category: str | None = None, limit: int = 30,
                        cursor: str | None = None, subcategory: str | None = None,
                        year: int | str | list[int] | None = None, status: str | None = None,
                        has_translation: bool | None = None,
                        is_scanned: bool | None = None,
                        per_category: int | None = None) -> bytes:
    """返回列表接口的响应字节（已序列化），按「用户 + 版本号 + 查询参数」缓存。

    为什么缓存整份响应而不是只缓存行数据：阶段 4 压测实测，单次
    `GET /api/papers` 的 CPU 成本约 55ms——SQL 取 23 行 24ms、FastAPI 的
    `jsonable_encoder` 22ms、`json.dumps` 3ms、gzip 6ms。uvicorn 单 worker
    受 GIL 限制只能跑满一个核，于是 2 worker 的吞吐被钉在 ~36 req/s，
    50 并发下列表 P95 直接冲到 1.7s，远超 800ms 预算。

    阶段 A 起列表带 q/category/limit/cursor，缓存按参数组合分桶（见 `_list_cache`
    注释）；阶段 B 起桶键再加 user_id——响应体缓存是**原样字节**，没有二次
    过滤的机会，不加 user_id 就是把 A 的文库直接发给 B。

    失效口径与图谱缓存一致：`bump_graph_version(user_id)` 在该用户的
    papers/refs 写操作时递增版本，跨进程可见。额外加 30s TTL 兜底，
    防止将来新增写路径漏掉 bump 时永久脏读。
    """
    key = _list_bucket(user_id, q, category, limit, cursor, subcategory, year,
                       status, has_translation, is_scanned, per_category)
    stamp = graph_version(user_id)
    bucket = _list_cache["buckets"].get(key)
    if bucket and bucket["stamp"] == stamp and time.time() - bucket["at"] < _LIST_TTL_S:
        return bucket["body"]
    with _list_lock:
        bucket = _list_cache["buckets"].get(key)
        if bucket and bucket["stamp"] == stamp and time.time() - bucket["at"] < _LIST_TTL_S:
            return bucket["body"]
        data = list_papers_page(user_id, q, category, limit, cursor, subcategory,
                                year, status, has_translation, is_scanned, per_category)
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


def list_papers_gzip(user_id: str, q: str | None = None,
                     category: str | None = None, limit: int = 30,
                     cursor: str | None = None, subcategory: str | None = None,
                     year: int | str | list[int] | None = None, status: str | None = None,
                     has_translation: bool | None = None,
                     is_scanned: bool | None = None,
                     per_category: int | None = None) -> bytes:
    """返回列表响应的 gzip 字节（与 payload 同一分桶缓存）。

    为什么要在缓存里预压缩：Starlette 的 GZipMiddleware 默认 `compresslevel=9`，
    且 128KB 以下的内联压缩会**阻塞事件循环**——100KB 的列表响应每次请求
    要占 5–7ms 单核时间，50 并发下列表 P95 因此被拉到 2s 以上（阶段 4 实测）。
    压缩结果只跟响应体有关，按同一版本号缓存后，热路径只剩一次内存拷贝。
    """
    body = list_papers_payload(user_id, q, category, limit, cursor, subcategory,
                               year, status, has_translation, is_scanned, per_category)
    key = _list_bucket(user_id, q, category, limit, cursor, subcategory, year,
                       status, has_translation, is_scanned, per_category)
    with _list_lock:
        bucket = _list_cache["buckets"].get(key)
        if bucket and bucket.get("gz"):
            return bucket["gz"]
        gz = gzip.compress(body, compresslevel=6, mtime=0)
        if bucket is not None:
            bucket["gz"] = gz
        return gz


def reset_list_cache(user_id: str | None = None) -> None:
    """清空列表响应缓存（测试与账号注销用；正常运行只靠版本号失效）。

    user_id 为空时清全部；给定 user_id 时只清该用户的分桶（其它用户的缓存
    和他无关，没必要跟着一起失效）。
    """
    with _list_lock:
        if user_id is None:
            _list_cache["buckets"].clear()
            _list_cache["stamp"] = None
        else:
            for key in [k for k in _list_cache["buckets"] if k and k[0] == user_id]:
                _list_cache["buckets"].pop(key, None)


def library_stats(user_id: str) -> dict:
    """单条聚合 SQL 统计该用户文库规模，替代逐篇 `chunks_of()` 的 Python 循环。

    每个子查询都带 `user_id=?`：统计接口最容易忘记过滤，而它又最能暴露
    「别人有多少篇、多少向量」。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT "
            "(SELECT COUNT(*) FROM papers WHERE user_id=?) AS papers, "
            "(SELECT COUNT(*) FROM chunks WHERE user_id=?) AS chunks, "
            "(SELECT COUNT(*) FROM refs WHERE user_id=?) AS refs, "
            "(SELECT COUNT(*) FROM translations WHERE user_id=?) AS translations, "
            "(SELECT COUNT(*) FROM chunks WHERE user_id=? AND embedding IS NOT NULL) "
            "AS vectors, "
            "(SELECT COUNT(*) FROM chunks WHERE user_id=? AND kind='ocr') AS ocr_chunks, "
            "(SELECT COUNT(*) FROM papers WHERE user_id=? AND status='ready') "
            "AS ready_papers",
            (user_id,) * 7
        ).fetchone()
    d = dict(row)
    return {k: int(v or 0) for k, v in d.items()}


def chunks_of(user_id: str, paper_id: str,
              kinds: tuple[str, ...] | None = None) -> list[dict]:
    sql = "SELECT * FROM chunks WHERE paper_id=? AND user_id=?"
    params: list = [paper_id, user_id]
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


def refs_of(user_id: str, paper_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM refs WHERE paper_id=? AND user_id=? ORDER BY id",
            (paper_id, user_id)).fetchall()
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


def _load_index(user_id: str):
    """加载该用户的 BM25 索引与块元信息。

    PG 模式：不拉 embedding（向量检索改走 SQL + HNSW），内存占用显著下降；
    SQLite 模式：保留原逻辑，embedding 仍在内存，供 _cosine 使用。

    阶段 B 起索引**按用户隔离**（提示词 4.9 第 4 条，最隐蔽的越权点）：
    缓存 key 是 user_id，装载 SQL 带 `WHERE user_id=?`。之前是全局一份索引，
    检索端只在返回结果时才可能过滤——A 搜到 B 的论文标题与正文，根本不是
    「按钮没隐藏」的问题，而是索引里真的装着别人的数据。

    热路径不加锁：早先每次检索都在 `_index_lock` 里做一次
    `COUNT(*) + MAX(seq)` 再判断缓存，50 并发下所有检索被这把锁串行化，
    单次 chat 的 p50 从 80ms 涨到 900ms（阶段 4 实测）。现在索引新鲜度
    用 2s 时间窗判断，窗口内直接返回缓存，既不加锁也不打 DB；窗口外才
    取锁核对版本。新论文最多晚 2s 进入检索，对交互无感。
    """
    cache = _cache_for(user_id)
    now_ts = time.time()
    if (cache.get("bm25") is not None
            and now_ts - float(cache.get("checked_at") or 0) < _INDEX_TTL_S):
        return cache

    # 窗口外：只让一个线程去核对/重建，其余线程立刻拿旧索引继续服务
    # （stale-while-revalidate）。压测期间上传会持续写 chunk，chunk 数一变就要
    # 重建（实测 190~770ms）；若让读请求排队等这把锁，50 并发下 chat 的 p50
    # 会从 60ms 涨到 1.8s，而 CPU 只有 188%——时间全花在等锁上。
    # 唯一例外是冷启动：还没有任何索引时必须等，否则无索引可用。
    got = _index_lock.acquire(blocking=False)
    if not got:
        if cache.get("bm25") is not None:
            return cache
        _index_lock.acquire()
        got = True
    try:
        cache = _cache_for(user_id)
        if (cache.get("bm25") is not None
                and time.time() - float(cache.get("checked_at") or 0) < _INDEX_TTL_S):
            return cache
        with get_conn() as conn:
            # rowid 在 PG 不存在，统一用 COUNT + MAX(seq) 作为失效判据
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(MAX(seq),0) AS m FROM chunks "
                "WHERE user_id=?", (user_id,)).fetchone()
            count, max_seq = row["n"], row["m"]
        key = (count, max_seq)
        if cache.get("key") == key and cache.get("bm25") is not None:
            cache["checked_at"] = time.time()
            return cache
        # 上传持续写入时 chunk 数每秒都在变，重建要 190~770ms。若一变就重建，
        # 每个 worker 每 2s 会烧掉一次全库分词，纯属浪费；限频到 3s 一次。
        # 稠密检索走 SQL，新论文立刻可被向量命中，这里只影响 BM25 关键词召回，
        # 最多晚 3s，交互上无感。
        if (cache.get("bm25") is not None
                and time.time() - float(cache.get("rebuilt_at") or 0)
                < _INDEX_MIN_REBUILD_S):
            cache["checked_at"] = time.time()
            return cache

        cols = "id,paper_id,page,bbox,section,kind,text,seq" if IS_PG else \
               "id,paper_id,page,bbox,section,kind,text,embedding,seq"
        with get_conn() as conn:
            rows = conn.execute(f"SELECT {cols} FROM chunks WHERE user_id=? "
                                f"ORDER BY seq", (user_id,)).fetchall()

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
        fresh = {
            "key": key,
            "meta": meta,
            "vectors": np.vstack(vectors) if vectors else np.zeros((0, EMBEDDING_DIM)),
            "bm25": BM25(docs),
            "docs": docs,
            "checked_at": time.time(),
            "rebuilt_at": time.time(),
        }
        with _caches_lock:
            _caches[user_id] = fresh
        return fresh
    finally:
        if got:
            _index_lock.release()



def _cosine(query_vec: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    if matrix.size == 0:
        return np.zeros(0)
    return matrix @ query_vec


def _dense_scores(user_id: str, query_vec: np.ndarray,
                  meta: list[dict]) -> np.ndarray:
    """按 meta 顺序返回稠密相似度。

    PG：SQL + HNSW 计算 `1 - (embedding <=> vec)`，只取该用户存在的向量行，
    再按 id 对齐；
    SQLite：沿用加载好的内存矩阵做点积（矩阵本身已按用户装载）。
    """
    if not IS_PG:
        matrix = _cache_for(user_id).get("vectors")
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
        # user_id 过滤不能省：否则这里会拿全库向量算分，虽然下面按 meta 对齐
        # 只取自己的 chunk，但 SQL 已经把别人的正文与向量读进内存了
        rows = conn.execute(
            "SELECT id, 1 - (embedding <=> %s::vector) AS score "
            "FROM chunks WHERE embedding IS NOT NULL AND user_id = %s",
            (literal, user_id)).fetchall()
    scores = {r["id"]: float(r["score"]) for r in rows}
    return np.asarray([scores.get(m["id"], 0.0) for m in meta], dtype=np.float64)


def hybrid_search(user_id: str, query: str, paper_ids: list[str] | None = None,
                  top_k: int = RETRIEVE_TOP_K,
                  per_paper: int | None = None) -> list[dict]:
    """BM25 稀疏 + Dense 稠密，RRF 融合；返回带页码/bbox 的证据块。

    检索前做两类查询扩展：
    1. 希腊字母英文名 → 符号（beta1 → β1），匹配论文里的数学写法；
    2. 中文问题经 LLM 改写为英文关键词，解决中英文语料不匹配。
    """
    index = _load_index(user_id)
    meta = index["meta"]
    if not meta:
        return []
    greek = expand_greek(query)
    rewrite = rewrite_query(query)
    base = " ".join(x for x in (query, greek) if x)
    bm25 = index["bm25"].score(tokenize(base))
    dense = _dense_scores(user_id, embed_query(" ".join(
        x for x in (base, rewrite) if x)), meta)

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
# 章节级粗索引缓存也按用户隔离（提示词 4.9 第 5 条，与块级索引同源问题）
_sec_caches: dict[str, dict] = {}
_sec_lock = threading.Lock()


def _load_section_index(user_id: str) -> dict:
    """章节级粗索引：把每篇论文的同一章节（无章节信息时按 10 页分带）聚合为一个节点。

    面向 500+ 页长文档：全局 top_k 容易被少数长文的密集段落挤占，
    先在章节级定位相关区域再下钻块级，可以显著提高长文召回的覆盖度。
    索引与块级缓存同 key，随论文增删一起失效重建。
    """
    index = _load_index(user_id)
    key = index.get("key")
    with _sec_lock:
        cached = _sec_caches.get(user_id)
    if cached and cached.get("key") == key and cached.get("vectors") is not None:
        return cached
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
                "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL "
                "AND user_id = ?", (user_id,)).fetchall()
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
    fresh = {
        "key": key,
        "meta": meta,
        "vectors": np.vstack(vecs) if vecs else np.zeros((0, EMBEDDING_DIM), np.float32),
        "bm25": BM25(docs),
    }
    with _sec_lock:
        _sec_caches[user_id] = fresh
    return fresh


def hierarchical_search(user_id: str, query: str,
                        paper_ids: list[str] | None = None,
                        top_k: int = RETRIEVE_TOP_K,
                        sections: int = 6, per_section: int = 3) -> list[dict]:
    """长文档分层检索：章节级定位 → 块级下钻 → 与全局检索 RRF 合并。

    返回结构与 hybrid_search 一致，额外带 `via` 标记命中路径。
    """
    index = _load_index(user_id)
    if not index["meta"]:
        return []
    sec = _load_section_index(user_id)
    if not sec["meta"]:
        return hybrid_search(user_id, query, paper_ids, top_k)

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
        return hybrid_search(user_id, query, paper_ids, top_k)

    # 第二层：只在命中章节内做块级排序
    picked_arr = np.array(sorted(set(picked)))
    bm = index["bm25"].score(tokenize(base))[picked_arr]
    dn = _dense_scores(user_id, qv, index["meta"])[picked_arr]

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
    global_hits = hybrid_search(user_id, query, paper_ids, top_k=top_k * 3)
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


def index_stats(user_id: str) -> dict:
    index = _load_index(user_id)
    if IS_PG:
        with get_conn() as conn:
            nv = conn.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE embedding IS NOT NULL "
                "AND user_id=?", (user_id,)).fetchone()["n"]
        vectors = int(nv)
    else:
        vectors = int(index["vectors"].shape[0]) if index["vectors"] is not None else 0
    return {
        "chunks": len(index["meta"]),
        "vectors": vectors,
        "dim": EMBEDDING_DIM,
    }


def enrich_paper(user_id: str, paper_id: str) -> None:
    """后台线程：用 arXiv 元数据补全 title/authors/year/abstract。失败不影响主流程。"""
    from .arxiv import base_id, metadata as arxiv_metadata

    meta = paper_meta(user_id, paper_id)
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
        _mark_enrich_failed(user_id, paper_id, str(exc))
        return
    entry = result.get(bid)
    if not entry:
        _mark_enrich_failed(user_id, paper_id, "arXiv 未命中")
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
                f"UPDATE papers SET {cols}=? WHERE id=? AND user_id=?",
                tuple(list(patch.values()) + [json.dumps(new_meta, ensure_ascii=False),
                                               paper_id, user_id]))
        # 补全标题/作者也是一次 papers 写操作：不 bump 的话列表响应缓存
        # 会一直返回旧标题，直到下一次入库/删除把它顶掉。
        bump_graph_version(user_id)


def _mark_enrich_failed(user_id: str, paper_id: str, reason: str) -> None:
    with get_conn() as conn:
        row = conn.execute("SELECT meta FROM papers WHERE id=? AND user_id=?",
                           (paper_id, user_id)).fetchone()
        if not row:
            return
        old = loads(row["meta"], {})
        if not isinstance(old, dict):
            old = {}
        old["enriched"] = False
        old["enriched_reason"] = reason[:200]
        conn.execute("UPDATE papers SET meta=? WHERE id=? AND user_id=?",
                     (json.dumps(old, ensure_ascii=False), paper_id, user_id))


_AFFIL_RE = re.compile(
    r"(?i)(universit|institut|laborator|department|school of|college|academy|"
    r"google|microsoft|meta ai|deepmind|openai|nvidia|ibm|tencent|alibaba|"
    r"bytedance|baidu|huawei|research)")
_EMAIL_RE = re.compile(r"\S+@\S+")
_affil_cache: dict[tuple[str, str], list[str]] = {}


def affiliations_of(user_id: str, paper_id: str, limit: int = 6) -> list[str]:
    """从首页保守抽取作者机构：只认含机构关键词的行，去掉邮箱。

    优先用已解析切片；解析器丢弃作者块时，退回原始 PDF 首页文本（标题到
    Abstract 之间）。扫描件且无文本层时返回空列表，不用 LLM 猜测。
    """
    cache_key = (user_id, paper_id)
    if cache_key in _affil_cache:
        return _affil_cache[cache_key]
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
    meta = paper_meta(user_id, paper_id)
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
            "SELECT text,section FROM chunks WHERE paper_id=? AND user_id=? AND page=1 "
            "AND kind IN ('paragraph','ocr','heading') ORDER BY seq LIMIT 60",
            (paper_id, user_id))
        for r in rows:
            section = (r["section"] or "").lower()
            if section.startswith(("introduction", "1 introduction", "引言")):
                break
            if section.startswith(("abstract", "摘要")):
                continue  # 摘要里可能提到机构，但不算作者单位
            if take(r["text"] or ""):
                break

    _affil_cache[cache_key] = out
    return out
