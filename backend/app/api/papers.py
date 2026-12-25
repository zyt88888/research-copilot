"""论文 CRUD、解析触发、去重确认、版本比对。"""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import traceback
import uuid
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from fastapi import (APIRouter, Body, Depends, File, Form, HTTPException, Request,
                     UploadFile)
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from ..db import get_conn
from ..deps import get_current_user, require_onboarded
from ..settings import (EMBEDDING_DIM, MAX_PAPERS_PER_USER,
                        MAX_STORAGE_MB_PER_USER, user_subdir)
from ..services import (citation_quality, classify, dedup, drill, figures, jobs, parse_worker,
                        pdf_parser, store, taxonomy)

router = APIRouter(prefix="/api/papers", tags=["papers"])

# 解析子进程池：常驻 1 个 worker，避免每次上传都重新加载 OCR 模型
_EXECUTOR: ProcessPoolExecutor | None = None
_EXEC_LOCK = threading.Lock()
_WORKER_ID = f"{os.getpid()}-{uuid.uuid4().hex[:6]}"
_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "200"))


class BatchDeleteBody(BaseModel):
    ids: list[str]


def _parse_executor() -> ProcessPoolExecutor:
    global _EXECUTOR
    if _EXECUTOR is None:
        with _EXEC_LOCK:
            if _EXECUTOR is None:
                _EXECUTOR = ProcessPoolExecutor(max_workers=1)
    return _EXECUTOR


def _reset_executor(broken: ProcessPoolExecutor | None = None) -> None:
    """丢弃坏掉的进程池并允许下次重建。

    `BrokenProcessPool` 是不可恢复状态：一旦子进程被系统回收（阶段 4 压测里
    是 OpenBLAS 线程池申请内存失败），池子里的所有后续 submit 都会直接抛异常。
    不重建的话，之后每一次上传都失败——压测中 472 个任务就是这样全挂的。
    """
    global _EXECUTOR
    with _EXEC_LOCK:
        if broken is None or _EXECUTOR is broken:
            try:
                (_EXECUTOR or broken) and (_EXECUTOR or broken).shutdown(
                    wait=False, cancel_futures=True)
            except Exception:
                pass
            _EXECUTOR = None


def _submit_parse(job: dict, progress_file: str):
    """提交解析任务；池子已坏则重建后重试一次。"""
    for attempt in (1, 2):
        executor = _parse_executor()
        try:
            return executor.submit(parse_worker.parse_to_progress_file,
                                   job["save_path"], job["filename"], progress_file)
        except BrokenProcessPool:
            _reset_executor(executor)
            if attempt == 2:
                raise


def _ensure_worker() -> None:
    """每个 uvicorn worker 起一个消费线程；任务从 jobs 表领取，重启后可续。"""
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return
        _WORKER_STARTED = True
        threading.Thread(target=_worker_loop, name=f"job-worker-{_WORKER_ID}",
                         daemon=True).start()


def _worker_loop() -> None:
    while True:
        try:
            job = jobs.claim(_WORKER_ID, "upload")
            if not job:
                time.sleep(0.5)
                continue
            _run_job(job["id"], claimed=job)
        except Exception:
            traceback.print_exc()
            time.sleep(0.5)


class _Canceled(Exception):
    pass


def _check_cancel(job_id: str) -> None:
    job = jobs.get(job_id)
    if job and job["status"] in ("canceled", "failed") and job.get("error_code") == "CANCELED":
        raise _Canceled()


@router.get("")
def list_(request: Request, q: str | None = None, category: str | None = None,
          subcategory: str | None = None, cursor: str | None = None,
          limit: int = 30, year: str | None = None, status: str | None = None,
          has_translation: bool | None = None, is_scanned: bool | None = None,
          per_category: int | None = None,
          user: dict = Depends(get_current_user)):
    """文库列表：瘦字段 + 关键词/分类过滤 + 游标分页。

    阶段 A 起返回体只含 9 个字段（id/title/category/year/num_pages/status/
    created_at/is_scanned/has_translation），不含摘要、作者、meta——折叠列表
    一行只显示「标题 · 分类 · 页数 · 状态」，展开时才调 `/api/papers/{id}/summary`。

    返回 `Response` 而不是 dict，是为了绕开 FastAPI 的 `jsonable_encoder`
    （22ms/次），响应体已在 `store.list_papers_payload()` 里按「版本号 + 参数」
    缓存好。支持 gzip 时直接返回预压缩字节，不再让中间件逐请求压 level-9。

    参数：`q` 标题/作者模糊匹配（不区分大小写）；`category` 是一级学科 key、
    `subcategory` 是二级方向 key，两者都可单独使用，非法值一律当「未选」而不是
    返回空集；`year` 发表年份，**支持多选**（`year=2022,2021`，后端展开成
    `p.year IN (...)`，一次查询命中多个年份）；`status` 处理状态、
    `has_translation` 是否有中文译文、`is_scanned` 是否扫描件，均为可选筛选；
    `limit` 默认 30、上限 100；`cursor`
    是上一页返回的 `next_cursor`（已展示条数的十进制串，为空表示从头开始）。

    返回体里的 `available_years` 是**该用户全库的 distinct 年份**（与当前筛选
    无关），前端用它渲染年份多选控件——若从「当前这页论文」里取年份，就会
    出现「选了 2026 → 结果为空 → 下拉里只剩 2026 → 换不回别的年份」的死循环。

    `per_category` 是「每类最多几篇」（默认不传=不限制；前端概览模式传 5）。
    关键语义：**只在没有任何额外限制条件生效时才限量**——此时 SQL 用窗口函数按
    一级学科分组各取前 N 篇；`category`（一级学科）与 `subcategory`（二级方向）
    只是「在哪一类里看」的浏览维度，**不解除**上限，选中某类时该类仍每类
    最多 N 篇；一旦带了 q/year/status/has_translation/is_scanned 任一额外
    限制条件，限量自动失效，返回该条件下全部命中。
    这正是「默认按类概览、想看具体某篇再加筛选条件」的交互。
    """
    if "gzip" in (request.headers.get("accept-encoding") or "").lower():
        return Response(content=store.list_papers_gzip(
            user["id"], q, category, limit, cursor, subcategory,
            year, status, has_translation, is_scanned, per_category),
                        media_type="application/json",
                        headers={"Content-Encoding": "gzip",
                                 "Vary": "Accept-Encoding"})
    return Response(content=store.list_papers_payload(
        user["id"], q, category, limit, cursor, subcategory,
        year, status, has_translation, is_scanned, per_category),
                    media_type="application/json")


@router.get("/categories")
def list_categories(user: dict = Depends(get_current_user)):
    """分类字典（两级树）：前端筛选条直接按这个渲染，避免前后端各写一份中文名。

    返回 `{categories: [{key,label,subs:[{key,label}]}]}`：一级是学科
    （数学/物理/计算机…），二级是学科内的方向。`other` 的 subs 为空数组。

    内容本身固定、不含任何用户数据，但仍要求登录：业务接口一律挂在鉴权之后，
    避免「这个没数据所以不用鉴权」的口子被后来人照抄。
    """
    return {"categories": taxonomy.catalog()}


@router.get("/{paper_id}/summary")
def paper_summary(paper_id: str, user: dict = Depends(get_current_user)):
    """折叠行展开时调用：摘要、作者、venue、封面、TOC 前 10 条、分类来源。"""
    data = store.paper_summary(user["id"], paper_id)
    if not data:
        raise HTTPException(status_code=404, detail="论文不存在")
    return data


@router.patch("/{paper_id}/category")
def update_category(paper_id: str, payload: dict,
                    user: dict = Depends(get_current_user)):
    """手动改分类：source 置 manual，之后重跑分类（含重新解析）不会覆盖。

    归属校验放在参数校验**之前**：否则拿别人的 paper_id 配一个非法分类，
    会先收到 400「分类只能是…」——这个提示已经泄露了「请求到达了业务层」，
    而且和「不存在的 id」表现不一致。越权一律先 404。
    """
    if not store.paper_meta(user["id"], paper_id, columns="id"):
        raise HTTPException(status_code=404, detail="论文不存在")
    body = payload or {}
    category = str(body.get("category") or "")
    subcategory = str(body.get("subcategory") or "")
    # 只传二级也接受（前端从方向芯片进来时可能只带方向）：由 taxonomy 补一级。
    # 两级都非法才 400，且错误信息给出可选值，避免前端自己维护一份中文名。
    cat, sub = taxonomy.normalize(category, subcategory)
    if cat == "other" and category not in ("other", ""):
        raise HTTPException(
            status_code=400,
            detail="一级学科只能是：" + "、".join(taxonomy.DISCIPLINES_KEYS))
    if subcategory and not sub:
        raise HTTPException(
            status_code=400,
            detail=f"方向「{subcategory}」不属于「{taxonomy.DISCIPLINE_LABELS[cat]}」")
    classify.set_manual(user["id"], paper_id, cat, sub)
    store.bump_graph_version(user["id"])
    store.reset_list_cache(user["id"])
    return {"ok": True, "paper_id": paper_id, "category": cat,
            "subcategory": sub, "category_source": "manual"}


@router.post("/{paper_id}/reclassify")
def reclassify(paper_id: str, user: dict = Depends(get_current_user)):
    """按标题/摘要/章节重新识别分类。

    不覆盖用户手动指定（classify_paper 内部检查 category_source='manual'）。
    返回命中的规则与置信度，前端可把「为什么这么分」展示给用户。
    """
    if not store.paper_meta(user["id"], paper_id, columns="id"):
        raise HTTPException(status_code=404, detail="论文不存在")
    result = classify.classify_paper(user["id"], paper_id)
    if result is None:
        raise HTTPException(status_code=404, detail="论文不存在")
    store.bump_graph_version(user["id"])
    store.reset_list_cache(user["id"])
    return result


@router.get("/stats")
def stats(user: dict = Depends(get_current_user)):
    """单条聚合 SQL：不再逐篇 chunks_of() 全量读入 Python，也不触发 BM25 索引构建。

    响应字段向后兼容（papers / chunks / index），另补 refs/translations/
    ready_papers/ocr_chunks 便于前端与压测核对。
    """
    s = store.library_stats(user["id"])
    return {
        "papers": s["papers"],
        "chunks": s["chunks"],
        "refs": s["refs"],
        "translations": s["translations"],
        "ready_papers": s["ready_papers"],
        "ocr_chunks": s["ocr_chunks"],
        "index": {
            "chunks": s["chunks"],
            "vectors": s["vectors"],
            "dim": EMBEDDING_DIM,
        },
    }


@router.get("/discover")
def discover(query: str, limit: int = 10, source: str = "arxiv",
             user: dict = Depends(get_current_user)):
    """在线学术检索：source=arxiv（默认）| s2（Semantic Scholar）| both。

    返回候选论文元数据（不入库），可传给 fetch-arxiv 或 scripts/fetch_papers.py 入库。
    """
    from ..services import arxiv as arxiv_service
    from ..services import scholar as scholar_service

    candidates: list[dict] = []
    errors: dict[str, str] = {}
    if source in ("arxiv", "both"):
        try:
            candidates += arxiv_service.search(query, limit)
        except RuntimeError as exc:
            errors["arxiv"] = str(exc)
    if source in ("s2", "both"):
        try:
            candidates += scholar_service.search(query, limit)
        except RuntimeError as exc:
            errors["semanticscholar"] = str(exc)
    if not candidates and errors:
        raise HTTPException(status_code=502, detail="；".join(errors.values()))
    out = {"query": query, "source": source, "candidates": candidates}
    if errors:
        out["partial_errors"] = errors  # 单源失败不拖垮另一源
    return out


@router.post("/fetch-arxiv")
def fetch_arxiv(arxiv_id: str = Form(...), force: bool = Form(False),
                user: dict = Depends(get_current_user)):
    """按 arXiv id 自动下载 PDF 并入库（赛题「给定论文名称/参考文献自动下钻下载」）。

    arxiv_id 可带版本后缀（如 1706.03762v7）或完整 URL。
    force=True 时即使库里已有同一论文也作为新版本导入。
    """
    from ..services import ingest

    try:
        return ingest.fetch_and_ingest(user["id"], arxiv_id, force=force)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/{paper_id}")
def get_paper(paper_id: str, user: dict = Depends(get_current_user)):
    # 只取必要列，主键索引命中；机构信息走缓存，避免每次重读 PDF 首页
    meta = store.paper_meta(user["id"], paper_id, columns=store._DETAIL_COLUMNS)
    if not meta:
        raise HTTPException(status_code=404, detail="paper not found")
    # 机构信息由首页文本按关键词保守抽取（扫描件用 OCR 文本），不编造
    meta["affiliations"] = store.affiliations_of(user["id"], paper_id)
    return meta


@router.get("/{paper_id}/figures")
def list_figures(paper_id: str, limit: int = 40,
                 user: dict = Depends(get_current_user)):
    """列出论文中的图块（页码 + 图注），图片按需裁切。"""
    if not store.paper_meta(user["id"], paper_id, columns="id"):
        raise HTTPException(status_code=404, detail="论文不存在")
    figs = [c for c in store.chunks_of(user["id"], paper_id, ("figure",))]
    if not figs:
        # 老库没有 figure 块时退化为图注块（可据此向上裁切图像区域）
        figs = [c for c in store.chunks_of(user["id"], paper_id, ("caption",))
                if re.match(r"(?i)^\s*(?:figure|fig\.?)\s*\d+", c.get("text") or "")]
    out = []
    for i, c in enumerate(figs[:max(1, limit)]):
        m = re.match(r"(?i)^\s*(?:figure|fig\.?)\s*(\d+)", c.get("text") or "")
        out.append({"n": int(m.group(1)) if m else i + 1,
                    "page": c.get("page"),
                    "caption": "" if c.get("text") == "[Figure]" else (c.get("text") or "")})
    return {"paper_id": paper_id, "figures": out, "total": len(figs)}


@router.get("/{paper_id}/figures/{n}/image")
def figure_image(paper_id: str, n: int, user: dict = Depends(get_current_user)):
    """按需裁切第 n 张图并返回 PNG（同一图只裁一次，落盘缓存）。"""
    r = figures.render(user["id"], paper_id, n, with_ocr=False)
    if not r or not r.get("image_url"):
        raise HTTPException(status_code=404, detail=r.get("error") if r else "figure not found")
    path = figures.fig_dir(user["id"]) / f"{paper_id}_fig{n}.png"
    if not path.exists():
        raise HTTPException(status_code=404, detail="图像裁切失败")
    return FileResponse(str(path), media_type="image/png")


@router.get("/{paper_id}/export")
def export_paper(paper_id: str, format: str = "md", lang: str = "both",
                 user: dict = Depends(get_current_user)):
    """整篇导出：Markdown / HTML，可选附加已缓存的逐段中文译文。"""
    meta = store.paper_meta(user["id"], paper_id)
    if not meta:
        raise HTTPException(status_code=404, detail="paper not found")
    chunks = [c for c in store.chunks_of(user["id"], paper_id)
              if c["kind"] in ("heading", "paragraph", "table", "formula", "caption", "ocr")]
    from ..db import query
    rows = query("SELECT chunk_id,text FROM translations WHERE paper_id=? AND user_id=? "
                 "AND lang='zh'", (paper_id, user["id"]))
    tx: dict[str, str] = {}
    for r in rows:
        cid = r["chunk_id"]
        tx[cid] = r["text"]
        tx[cid.split(":", 1)[-1]] = r["text"]
        tx[cid.split(":")[-1]] = r["text"]
    with_zh = lang in ("zh", "both")

    title = meta.get("title") or paper_id
    authors = ", ".join(meta.get("authors") or []) or "Unknown"
    head = f"{title} — {authors} ({meta.get('year') or 'n.d.'})"
    if format == "html":
        esc = html_lib.escape
        body = [f"<h1>{esc(title)}</h1>",
                f"<p><em>{esc(authors)} · {esc(str(meta.get('year') or 'n.d.'))}</em></p>"]
        for c in chunks:
            text = esc(c["text"])
            if c["kind"] == "heading":
                lv = min(max(int(c.get("level") or 2), 2), 4)
                body.append(f"<h{lv}>{text}</h{lv}>")
            elif c["kind"] == "formula":
                body.append(f"<pre class='formula'>{text}</pre>")
            elif c["kind"] == "table":
                body.append(f"<pre class='table'>{text}</pre>")
            else:
                body.append(f"<p>{text}</p>")
            if with_zh and tx.get(c["id"]) and c["kind"] != "heading":
                body.append(f"<blockquote>{esc(tx[c['id']])}</blockquote>")
        doc = ("<!doctype html><html lang='zh'><meta charset='utf-8'>"
               f"<title>{esc(title)}</title><style>body{{max-width:860px;margin:40px auto;"
               "font-family:Georgia,'Songti SC',serif;line-height:1.8;padding:0 16px}"
               ".formula{{background:#f8fafc;padding:10px;overflow:auto}}"
               ".table{{background:#f8fafc;padding:10px;overflow:auto;font-size:12px}"
               "blockquote{{color:#475569;border-left:3px solid #c7d2fe;margin:8px 0;"
               "padding:2px 12px}}</style><body>" + "\n".join(body) + "</body></html>")
        return Response(doc, media_type="text/html; charset=utf-8",
                        headers={"Content-Disposition":
                                 f'attachment; filename="{_safe_name(title)}.html"'})

    lines = [f"# {head}", ""]
    for c in chunks:
        text = c["text"]
        if c["kind"] == "heading":
            lines += ["#" * 2 + " " + text, ""]
        elif c["kind"] == "formula":
            lines += ["$$", text, "$$", ""]
        else:
            lines += [text, ""]
        if with_zh and tx.get(c["id"]) and c["kind"] != "heading":
            lines += [f"> {tx[c['id']]}", ""]
    md = "\n".join(lines)
    return Response(md, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="{_safe_name(title)}.md"'})


def _safe_name(title: str) -> str:
    name = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", title).strip("_")
    return name[:60] or "paper"


@router.get("/{paper_id}/pdf")
def download_original_pdf(paper_id: str, user: dict = Depends(get_current_user)):
    """下载原始 PDF（保持原版式），用于对照阅读与存档。

    归属校验不能省（泄漏点 7）：paper_id 会出现在 URL 里，只校验 id 存在
    等于「知道编号就能下载别人的论文原文」。
    """
    meta = store.paper_meta(user["id"], paper_id)
    if not meta:
        raise HTTPException(status_code=404, detail="paper not found")
    path = store.resolve_pdf_path(meta)
    if not path:
        raise HTTPException(status_code=404, detail="原 PDF 不存在")
    return FileResponse(path, media_type="application/pdf",
                        filename=meta.get("filename") or f"{paper_id}.pdf")


@router.get("/{paper_id}/chunks")
def get_chunks(paper_id: str, kinds: str | None = None, from_page: int = 1,
               to_page: int | None = None,
               user: dict = Depends(get_current_user)):
    """按页区间取正文块，默认 20 页一片。

    全量拉取在 541 页那篇上是 3248 个 paragraph + 295 个 caption：JSON 上兆，
    浏览器解析会卡住首屏。读者页改成滚到哪拉到哪，`total_pages` 用来判断是否还有下一页。
    `to_page` 不传时取 `from_page + 19`，兼容老调用方式（老前端只关心 paper_id）。
    """
    kind_list = tuple(k.strip() for k in kinds.split(",")) if kinds else None
    if to_page is None:
        to_page = from_page + 19
    page = store.chunks_page(user["id"], paper_id, from_page, to_page, kind_list)
    if page is None:
        raise HTTPException(status_code=404, detail="论文不存在")
    return page


@router.get("/{paper_id}/refs")
def get_refs(paper_id: str, user: dict = Depends(get_current_user)):
    # 归属校验必须在返回之前：refs 查询本身带 user_id 只会返回空列表，但
    # 「200 + 空数组」等于告诉调用方「这个 id 不存在」与「不是你的」不可区分——
    # 那正是我们要避免的可探测性，所以统一走 404。
    if not store.paper_meta(user["id"], paper_id, columns="id"):
        raise HTTPException(status_code=404, detail="论文不存在")
    return {"paper_id": paper_id, "refs": store.refs_of(user["id"], paper_id)}


@router.get("/{paper_id}/refs/quality")
def refs_quality(paper_id: str, user: dict = Depends(get_current_user)):
    """参考文献「引用含金量」：正文提及 + 语义线索 + 章节位置。"""
    res = citation_quality.analyze(user["id"], paper_id)
    if res.get("error"):
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@router.post("/{paper_id}/drill")
def drill_refs(paper_id: str, limit: int = Form(3), min_score: int = Form(30),
               quality_filter: bool = Form(True), ref_ids: str = Form(""),
               user: dict = Depends(get_current_user)):
    """按参考文献列表批量下钻下载：默认只抓含金量 >= 30 的高价值文献。"""
    wanted = [int(x) for x in ref_ids.split(",") if x.strip().isdigit()] or None
    res = drill.start(user["id"], paper_id, limit=max(1, min(limit, 10)),
                      min_score=max(0, min(min_score, 100)),
                      quality_filter=quality_filter, ref_ids=wanted)
    if res.get("error"):
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@router.get("/drill-jobs/{job_id}")
def drill_job(job_id: str, user: dict = Depends(get_current_user)):
    job = drill.get(user["id"], job_id)
    if not job:
        raise HTTPException(status_code=404, detail="下钻任务不存在或已过期")
    return job


@router.delete("/drill-jobs/{job_id}")
def drill_job_cancel(job_id: str, user: dict = Depends(get_current_user)):
    job = drill.cancel(user["id"], job_id)
    if not job:
        raise HTTPException(status_code=404, detail="下钻任务不存在或已过期")
    return {"ok": True, "job": job}


@router.post("/drill-title")
def drill_title(title: str = Form(...), user: dict = Depends(get_current_user)):
    """给定论文名称，自动检索、校验标题相似度并下载入库。"""
    try:
        return drill.drill_by_title(user["id"], title)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/jobs/{job_id}")
def job_status(job_id: str, user: dict = Depends(get_current_user)):
    job = jobs.get_owned(user["id"], job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return jobs.public(job)


@router.delete("/jobs/{job_id}")
def job_cancel(job_id: str, purge: bool = False,
               user: dict = Depends(get_current_user)):
    """取消（purge=false）或清除（purge=true）上传任务。"""
    job = (jobs.delete(user["id"], job_id, remove_file=True) if purge
           else jobs.cancel(user["id"], job_id))
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return {"ok": True, "job": jobs.public(jobs.get(job_id)) if not purge else None}


@router.post("/jobs/{job_id}/commit")
def job_commit(job_id: str, overwrite_id: str | None = Form(None),
               force: bool = Form(False),
               user: dict = Depends(get_current_user)):
    """重复确认后的落库：复用磁盘解析缓存，秒级完成，不重复 OCR。"""
    job = jobs.get_owned(user["id"], job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    # 只有待确认状态的重复任务才能 commit；重复点击不会把同一篇重复写库
    if job["status"] != "duplicate":
        raise HTTPException(status_code=409, detail="该任务不处于重复确认状态")
    if not job.get("save_path"):
        raise HTTPException(status_code=410, detail="临时文件已清理，请重新上传")
    save_path = Path(job["save_path"])
    if not save_path.is_file():
        raise HTTPException(status_code=410, detail="临时文件已清理，请重新上传")
    parsed = pdf_parser.parse_pdf(save_path, filename=job["filename"])
    # overwrite_id 来自表单：即便传的是别人的 id，save_paper 内部所有语句都带
    # user_id，改不到别人的行；这里再挡一层，明确 404。
    if overwrite_id and not store.paper_meta(user["id"], overwrite_id, columns="id"):
        raise HTTPException(status_code=404, detail="要覆盖的论文不存在")
    # 「覆盖旧记录」必须带出目标 id，否则静默变成并存会让用户误以为已覆盖
    if not overwrite_id and not force:
        raise HTTPException(status_code=400, detail="请指定覆盖目标或选择并存入库")
    store.save_paper(user["id"], parsed, str(save_path), job["paper_id"],
                     overwrite_id=overwrite_id, category=_classify_parsed(parsed))
    threading.Thread(target=_async_enrich,
                     args=(user["id"], overwrite_id or job["paper_id"]),
                     daemon=True).start()
    jobs.update(job_id, status="done", stage="done", stage_label="已入库",
                progress=100, finished_at=jobs._now(), error_code=None,
                result={"status": "ok", "paper_id": overwrite_id or job["paper_id"],
                        "title": parsed["title"], "num_pages": parsed.get("num_pages")})
    return jobs.public(jobs.get(job_id))


@router.post("/upload")
def upload(file: UploadFile = File(...), overwrite_id: str | None = Form(None),
           force: bool = Form(False), sync: bool = Form(False),
           user: dict = Depends(require_onboarded)):
    """上传受理：校验 → 落盘 → 写 jobs 表 → 202 返回，不再等待解析。

    任务由每个 uvicorn worker 的消费线程从 jobs 表领取；即使请求落到另一个
    worker、或中途重启容器，前端仍能通过 GET /api/jobs/{id} 查到终态。
    sync=true 时退回同步解析（脚本/命令行一次性导入用）。
    """
    name = Path(file.filename or "paper.pdf").name
    if not name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="仅支持 PDF")
    # 配额：先查再收文件，避免把 200MB 读进磁盘之后才拒绝。
    # 覆盖上传（overwrite_id）不占新额度，跳过篇数检查。
    if not overwrite_id:
        used = store.count_papers(user["id"])
        if MAX_PAPERS_PER_USER and used >= MAX_PAPERS_PER_USER:
            raise HTTPException(
                status_code=413,
                detail=f"文库已达 {MAX_PAPERS_PER_USER} 篇上限，请先删除不再需要的论文")
    used_bytes = store.user_storage_bytes(user["id"])
    if MAX_STORAGE_MB_PER_USER and used_bytes >= MAX_STORAGE_MB_PER_USER * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail=f"存储空间已达 {MAX_STORAGE_MB_PER_USER}MB 上限，请先删除论文")
    # 文件落到 data/users/{uid}/uploads（泄漏点 9）：全局 uploads 目录下
    # 文件名是 {paper_id}_{原名}，只要知道 id 就能猜到路径，磁盘层先分家。
    out_dir = user_subdir(user["id"], "uploads")
    pid = overwrite_id or uuid.uuid4().hex[:12]
    save_path = out_dir / f"{pid}_{name}"
    written = 0
    limit = MAX_UPLOAD_MB * 1024 * 1024
    with save_path.open("wb") as f:
        while True:
            chunk = file.file.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > limit:
                f.close()
                save_path.unlink(missing_ok=True)
                raise HTTPException(status_code=413,
                                    detail=f"文件超过 {MAX_UPLOAD_MB}MB 上限，请拆分后上传")
            f.write(chunk)
    if written == 0:
        save_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="文件内容为空，请检查 PDF")

    if overwrite_id and not store.paper_meta(user["id"], overwrite_id, columns="id"):
        save_path.unlink(missing_ok=True)
        raise HTTPException(status_code=404, detail="要覆盖的论文不存在")

    if sync:
        return _ingest_sync(user["id"], save_path, name, pid, overwrite_id, force)

    job_id = jobs.create(user["id"], name, str(save_path), pid,
                         overwrite_id=overwrite_id, force=force)
    _ensure_worker()
    return JSONResponse(status_code=202, content={
        "status": "processing", "job_id": job_id, "filename": name,
        "status_url": f"/api/jobs/{job_id}",
    })


def _classify_parsed(parsed: dict) -> dict:
    """入库分类：标题 + 摘要 + 前 3 个章节标题，不把全文喂给 LLM。

    分类绝不允许把入库搞挂：`classify_text` 内部已兜住 LLM 异常并降级到规则，
    这里再包一层，是为了防止规则表本身出问题（比如关键词表被改坏）时任务卡在
    `classifying`——最坏情况退回 other，论文照样入库。
    """
    try:
        return classify.classify_text(
            parsed.get("title") or "", parsed.get("abstract") or "",
            classify.sections_of(parsed.get("chunks")))
    except Exception:
        return {"category": "other", "subcategory": "", "source": "rule",
                "confidence": 0.0, "reason": "分类异常，退回其他"}


def _ingest_sync(user_id: str, save_path: Path, name: str, pid: str,
                 overwrite_id: str | None, force: bool) -> dict:
    parsed = pdf_parser.parse_pdf(save_path, filename=name)
    dup = dedup.find_duplicates(user_id, parsed)
    if dup and not overwrite_id and not force:
        version_diff = dedup.version_diff(user_id, dup["paper_id"], parsed) \
            if dup.get("same_arxiv_family") else None
        return {
            "status": "duplicate", "filename": name, "suggestion": dup["suggestion"],
            "duplicate": dup, "version_diff": version_diff, "parsed": {
                "title": parsed["title"], "authors": parsed.get("authors"),
                "year": parsed.get("year"), "num_pages": parsed.get("num_pages"),
                "arxiv_id": parsed.get("arxiv_id"),
            },
        }
    cat = _classify_parsed(parsed)
    store.save_paper(user_id, parsed, str(save_path), pid,
                     overwrite_id=overwrite_id,
                     category=cat)
    threading.Thread(target=_async_enrich, args=(user_id, pid), daemon=True).start()
    return {
        "status": "ok", "paper_id": pid, "title": parsed["title"],
        "arxiv_id": parsed.get("arxiv_id"), "num_pages": parsed.get("num_pages"),
        "page_flags": parsed.get("page_flags", {}),
        "refs_count": len(parsed.get("refs") or []),
        # 与异步路径一致：把分类回给前端，前端据此切换视图
        "category": cat.get("category") or "other",
        "subcategory": cat.get("subcategory") or "",
    }


def _stage(job_id: str, code: str, **extra) -> None:
    """统一上报阶段：进度取该阶段真实基准，不按时间伪造。"""
    jobs.update(job_id, stage=code, stage_label=jobs.stage_label(code),
                progress=jobs.STAGE_PROGRESS.get(code, 0), **extra)


def _hash_pdf(path: str) -> str:
    """hashing 阶段的真实动作：校验 PDF 头 + 计算文件 sha256。

    非 PDF 文件在这里就带 INVALID_PDF 失败，不用等子进程解析后才知道。
    """
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        head = f.read(1024)
        digest.update(head)
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    if b"%PDF" not in head:
        raise ValueError("invalid pdf: 文件头不是 PDF")
    return digest.hexdigest()


def _run_job(job_id: str, claimed: dict | None = None) -> None:
    """后台任务：解析放到子进程（隔离 GIL）→ 判重 → 落库，全程写 jobs 表。

    阶段细分见 jobs.STAGES：每个 stage 都对应一次真实动作，解析期间的
    页内进度由 parse_worker 逐页写出的 done/total 驱动，不按时间造假。
    """
    job = claimed or jobs.get(job_id)
    if not job:
        return
    # 归属从 jobs.user_id 取：后台线程没有 Request，任务落库时就带上了归属
    user_id = job.get("user_id") or ""
    progress_file = str(Path(tempfile.gettempdir()) / f"rp_parse_{job_id}.json")
    stage_map = {
        "ocr": "parsing:ocr",
        "cached": "parsing:text",
        "layout": "parsing:layout",
        "text": "parsing:text",
    }
    try:
        jobs.update(job_id, status="running", stage="hashing",
                    stage_label=jobs.stage_label("hashing"),
                    progress=jobs.STAGE_PROGRESS["hashing"],
                    heartbeat_at=jobs._now())
        _check_cancel(job_id)
        jobs.update(job_id, file_sha256=_hash_pdf(job["save_path"]))

        _stage(job_id, "parsing:layout", heartbeat_at=jobs._now())
        future = _submit_parse(job, progress_file)

        retried = 0
        while True:
            _check_cancel(job_id)
            jobs.heartbeat(job_id)
            try:
                parsed = future.result(timeout=1.5)
                break
            except FuturesTimeout:
                # 轮询子进程写出的进度文件（真实页数，不是伪造进度）
                try:
                    with open(progress_file, "r", encoding="utf-8") as f:
                        p = json.load(f)
                    code = stage_map.get(p.get("kind"), "parsing:text")
                    label = ("读取解析缓存" if p.get("kind") == "cached"
                             else jobs.stage_label(code))
                    total = max(1, int(p.get("total") or 0))
                    done = int(p.get("done") or 0)
                    jobs.update(job_id, pages_done=done, pages_total=p.get("total", 0),
                                stage=code, stage_label=label,
                                progress=min(78, 10 + round(60 * done / total)))
                except Exception:
                    pass
            except BrokenProcessPool:
                # 子进程在跑的过程中被回收：重建池子重试一次，仍失败才算任务失败
                retried += 1
                _reset_executor()
                if retried > 1:
                    raise
                future = _submit_parse(job, progress_file)
        _check_cancel(job_id)
        # 真实动作：统计解析结果里的表格/公式块，作为独立阶段上报
        tables = sum(1 for c in (parsed.get("chunks") or [])
                     if (c.get("kind") or "") in ("table", "formula"))
        _stage(job_id, "parsing:tables", tables_count=tables)

        _stage(job_id, "dedup")
        dup = dedup.find_duplicates(user_id, parsed)
        if dup:
            version_diff = dedup.version_diff(user_id, dup["paper_id"], parsed) \
                if dup.get("same_arxiv_family") else None
            jobs.update(job_id, status="duplicate", stage="dedup",
                        stage_label=jobs.stage_label("duplicate"), progress=100,
                        error_code="DUPLICATE", finished_at=jobs._now(),
                        dup=dup, version_diff=version_diff,
                        result={"title": parsed.get("title"),
                                "num_pages": parsed.get("num_pages"),
                                "suggestion": dup.get("suggestion")})
            return

        # 分类在 embedding 之前：此时只读标题/摘要/章节，几百毫秒内完成，
        # 用户看到进度条从「去重」走到「自动分类」再进「生成向量」。
        _stage(job_id, "classifying")
        category = _classify_parsed(parsed)

        # save_paper 在 embed_texts / 写库两个真实动作前回调，上报 embedding、indexing
        store.save_paper(user_id, parsed, job["save_path"], job["paper_id"],
                         on_phase=lambda code: _stage(job_id, code),
                         category=category)
        _stage(job_id, "enriching", heartbeat_at=jobs._now())
        threading.Thread(target=_async_enrich, args=(user_id, job["paper_id"]),
                         daemon=True).start()
        jobs.update(
            job_id, status="done", stage="done",
            stage_label=jobs.stage_label("done"), progress=100,
            finished_at=jobs._now(),
            # category 一定要带上：前端要靠它把视图切到这篇论文所在的分类。
            # 不带的话，用户传一篇非计算机的论文后，列表里根本看不到它，
            # 界面却提示「已加入文库」——用户只会认为上传失败。
            result={"status": "ok", "paper_id": job["paper_id"],
                    "title": parsed["title"], "num_pages": parsed.get("num_pages"),
                    "refs_count": len(parsed.get("refs") or []),
                    "ocr_pages": parsed.get("ocr_pages", 0),
                    "ocr_skipped": parsed.get("ocr_skipped", 0),
                    "category": category.get("category") or "other",
                    "subcategory": category.get("subcategory") or "",
                    "tables_count": tables})
    except _Canceled:
        jobs.update(job_id, status="canceled", stage="canceled",
                    stage_label=jobs.stage_label("canceled"), error_code="CANCELED",
                    error_message="用户取消了任务", finished_at=jobs._now())
        try:
            Path(job["save_path"]).unlink(missing_ok=True)
        except OSError:
            pass
    except Exception as exc:  # 失败要带错误码与日志路径，而不是静默卡住
        detail = traceback.format_exc()
        traceback.print_exc()
        jobs.write_log(job_id, detail)
        jobs.update(job_id, status="failed", stage="failed",
                    stage_label=jobs.stage_label("failed"),
                    error_code=jobs.error_code_from(exc),
                    error_message=str(exc),
                    message=str(exc) or exc.__class__.__name__,
                    log_path=f"/api/jobs/{job_id}/log", finished_at=jobs._now())
        # 失败也要删掉已落盘的临时 PDF：否则反复上传坏文件会在磁盘上
        # 堆出一堆永不回收的大文件（任务终态是 failed，用户不会再管它）。
        #
        # 但**必须先确认这篇论文没有落库**：入库后 papers.path 指向的就是
        # 同一个 save_path，此时删文件等于删掉已入库论文的原 PDF（用户点
        # 「下载原文」会 404）。判据用 papers 表里有没有这一行——有就说明
        # 已入库，文件要留着。
        try:
            if not store.paper_meta(user_id, job["paper_id"], columns="id"):
                Path(job["save_path"]).unlink(missing_ok=True)
        except OSError:
            pass
    finally:
        try:
            os.remove(progress_file)
        except OSError:
            pass


def _async_enrich(user_id: str, paper_id: str) -> None:
    """后台线程薄封装，隔离 import 失败不影响 upload 主链路。"""
    try:
        from ..services.store import enrich_paper
        enrich_paper(user_id, paper_id)
    except Exception:
        pass


@router.post("/batch-delete")
def batch_delete(body: BatchDeleteBody, user: dict = Depends(get_current_user)):
    """单事务批量删除，逐条返回结果；不存在的 id 返回 ok=false 与原因。

    越权的 id 与不存在的 id 返回同一条错误文案（不区分「不是你的」和「没有」）。
    """
    return {"results": store.batch_delete_papers(user["id"], body.ids)}


@router.delete("/{paper_id}")
def delete(paper_id: str, missing: str = "error",
           user: dict = Depends(get_current_user)):
    """删除单篇；missing=ignore 时重复删除返回 200（幂等调用方）。"""
    if not store.paper_meta(user["id"], paper_id):
        if missing == "ignore":
            return {"ok": True, "deleted": 0, "deleted_chunks": 0, "deleted_refs": 0}
        raise HTTPException(status_code=404, detail="论文不存在或已被删除")
    with get_conn() as conn:
        chunks = conn.execute(
            "SELECT COUNT(*) AS n FROM chunks WHERE paper_id=? AND user_id=?",
            (paper_id, user["id"])).fetchone()["n"]
        refs = conn.execute(
            "SELECT COUNT(*) AS n FROM refs WHERE paper_id=? AND user_id=?",
            (paper_id, user["id"])).fetchone()["n"]
    store.delete_paper(user["id"], paper_id)
    return {"ok": True, "deleted": 1, "deleted_chunks": chunks, "deleted_refs": refs}


@router.delete("")
def delete_all(user: dict = Depends(get_current_user)):
    """清空**当前用户的**文库（含 PDF 与封面文件）。bump 放后台，立即返回。

    阶段 B 前这里是 `DELETE FROM papers` 全表删除——A 点「清空文库」会把 B
    的论文一起删掉，是破坏性最强的泄漏点（提示词 4.9 第 3 条）。
    """
    return {"ok": True,
            "deleted": store.delete_all_papers(user["id"], async_cleanup=True)}
