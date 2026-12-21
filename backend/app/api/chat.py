"""问答、多论文对比、Agent、图谱、翻译、Copilot 等交互接口。"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from ..db import execute, get_conn, loads, query
from ..deps import get_current_user, require_onboarded
from ..services import agent, copilot, figures, graph, rag, ratelimit, survey, translate
from ..settings import CHAT_PER_MINUTE
from ..services.rag import answer as rag_answer

router = APIRouter(tags=["chat"])


@router.post("/api/chat")
def chat(payload: dict, user: dict = Depends(require_onboarded)):
    # 问答是唯一会真实调用 LLM 的高频接口，不限额等于把 API 额度交给任何人
    # （游客也能拿到会话）。按人每分钟限次，正常使用碰不到。
    ok, retry = ratelimit.hit(f"chat:{user['id']}", CHAT_PER_MINUTE, 60)
    if not ok:
        raise HTTPException(status_code=429,
                            detail=f"提问过于频繁，请 {retry} 秒后再试")
    query = (payload.get("query") or "").strip()
    paper_ids = payload.get("paper_ids") or None
    if not query:
        raise HTTPException(status_code=400, detail="query required")
    t0 = time.time()
    # 图表理解快捷通道：「图 N / Figure N 展示了什么」→ 定位原图 + 图注/正文/OCR 依据
    figs = figures.figure_numbers(query)
    if figs:
        from ..services.store import list_papers
        scope = paper_ids or [p["id"] for p in list_papers(user["id"])]
        for pid in scope:
            fig = figures.answer_figure(user["id"], query, pid, figs[0])
            if fig and not fig.get("error") and (fig.get("caption") or fig.get("image_url")):
                fig["elapsed"] = round(time.time() - t0, 2)
                fig["mode"] = "figure"
                fig["answer"] = fig.get("explanation", "")
                fig["figure"] = {"n": fig["n"], "page": fig["page"],
                                 "image_url": fig.get("image_url"),
                                 "ocr_text": fig.get("ocr_text") or ""}
                fig["sources"] = [{"sid": "S1", "paper_id": pid, "page": fig["page"],
                                   "section": f"图 {figs[0]}",
                                   "text": fig.get("caption") or "（图块无文字图注）",
                                   "bbox": []}]
                return fig
    hierarchical = bool(payload.get("hierarchical"))
    result = rag_answer(user["id"], query, paper_ids=paper_ids,
                        top_k=payload.get("top_k", 8),
                        history=payload.get("history"),
                        hierarchical=hierarchical)
    result["elapsed"] = round(time.time() - t0, 2)
    if hierarchical:
        result["mode"] = f'{result.get("mode", "rag")}+hierarchical'
    return result


@router.post("/api/compare")
def compare(payload: dict, user: dict = Depends(require_onboarded)):
    paper_ids = payload.get("paper_ids")
    aspect = payload.get("aspect") or "核心方法、参数规模与实验结论"
    if not paper_ids or len(paper_ids) < 2:
        raise HTTPException(status_code=400, detail="至少 2 篇论文")
    papers = []
    from ..services.store import paper_meta
    for pid in paper_ids:
        meta = paper_meta(user["id"], pid)
        if meta:
            papers.append(meta)
    return rag.compare(user["id"], papers, aspect)


@router.get("/api/graph")
def build_graph(paper_ids: str | None = None,
                user: dict = Depends(get_current_user)):
    ids = [x for x in (paper_ids or "").split(",") if x] or None
    return graph.build_graph(user["id"], ids)


@router.get("/api/future")
def future(paper_ids: str | None = None,
           user: dict = Depends(get_current_user)):
    ids = [x for x in (paper_ids or "").split(",") if x] or None
    return graph.future_work(user["id"], ids)


@router.post("/api/survey")
def survey_api(payload: dict, user: dict = Depends(require_onboarded)):
    """基于引用图谱 + 库内真实元数据生成领域简短综述。"""
    ids = payload.get("paper_ids") or None
    return survey.generate(user["id"], payload.get("topic"), ids,
                           max_papers=int(payload.get("max_papers") or 12))


@router.post("/api/translate")
def translate_chunk(payload: dict, user: dict = Depends(get_current_user)):
    if payload.get("mode") == "paper":
        return translate.translate_chunks(
            user["id"], payload["paper_id"], payload.get("lang", "zh"),
            chunk_ids=payload.get("chunk_ids"), limit=payload.get("limit", 40),
            cached_only=bool(payload.get("cached_only", False)))
    return translate.translate_text(payload.get("text", ""), payload.get("target", "zh"))


@router.post("/api/translate/prepare")
def translate_prepare(payload: dict, user: dict = Depends(get_current_user)):
    """启动整篇预翻译（后台线程，落库缓存）。打开阅读器时调用一次即可。"""
    return translate.prepare(user["id"], payload.get("paper_id", ""),
                             payload.get("lang", "zh"))


@router.get("/api/translate/progress")
def translate_progress(paper_id: str, lang: str = "zh",
                       user: dict = Depends(get_current_user)):
    """查询整篇预翻译进度，前端完成后再拉一次全文译文即可全篇可用。"""
    return translate.progress(user["id"], paper_id, lang)


@router.post("/api/copilot/outline")
def outline(payload: dict, user: dict = Depends(get_current_user)):
    return copilot.outline(
        user["id"], payload.get("idea", ""), payload.get("paper_ids"),
        language=payload.get("language", "zh"))


@router.post("/api/copilot/diagram")
def diagram(payload: dict, user: dict = Depends(get_current_user)):
    return copilot.diagram(payload.get("idea", ""), payload.get("kind", "mermaid"))


@router.post("/api/copilot/csv")
def csv_chart(payload: dict, user: dict = Depends(get_current_user)):
    # 支持两种方式：1) 浏览器直接上传文件内容（content: base64 或纯文本）；2) 后端可读路径（仅调试用）
    if payload.get("content") is not None:
        content = payload["content"]
        # 兼容 base64 编码和纯文本
        if isinstance(content, str):
            if content.startswith("data:"):  # data URL
                content = content.split(",", 1)[1]
            import base64
            try:
                data = base64.b64decode(content)
                # 如果解码后不像文本（有大量非ASCII控制字符），可能是纯文本误判
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    pass
            except Exception:
                data = content.encode("utf-8")
        else:
            data = content if isinstance(content, bytes) else str(content).encode("utf-8")
        filename = payload.get("filename", "uploaded.csv")
    else:
        # path 分支只允许读数据目录内的文件：原来它接受任意绝对路径，
        # 等于给了一个「读服务器任意文件」的入口（顺带能把 .env 读走）。
        from ..settings import DATA_DIR
        raw_path = payload.get("path")
        if not raw_path:
            raise HTTPException(status_code=400, detail="请上传 CSV 文件")
        resolved = Path(raw_path).resolve()
        if not resolved.is_relative_to(Path(DATA_DIR).resolve()) or not resolved.exists():
            raise HTTPException(status_code=400, detail="仅支持读取数据目录内的文件")
        data = resolved.read_bytes()
        filename = resolved.name
    return copilot.csv_to_chart(data, filename, payload.get("target", "echarts"))


@router.post("/api/agent/plan")
def agent_plan(payload: dict, user: dict = Depends(get_current_user)):
    return agent.plan_steps(user["id"], payload.get("task", ""),
                            payload.get("paper_ids"))


@router.post("/api/agent/run")
def agent_run(payload: dict, user: dict = Depends(get_current_user)):
    task = payload.get("task", "").strip()
    if not task:
        raise HTTPException(status_code=400, detail="task required")
    user_id = user["id"]

    def gen():
        for event in agent.run(user_id, task, payload.get("paper_ids")):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


# ---------------------------------------------------------------------------
# Agent 执行历史（P2-3）
# ---------------------------------------------------------------------------
@router.get("/api/agent/runs")
def list_runs(limit: int = Query(20, ge=1, le=100),
              user: dict = Depends(get_current_user)):
    rows = query(
        "SELECT id, kind, payload, created_at, finished_at, duration_ms, status "
        "FROM runs WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
        (user["id"], limit))
    out = []
    for r in rows:
        payload = loads(r["payload"], {})
        out.append({
            "id": r["id"],
            "kind": r["kind"],
            "task": payload.get("task", ""),
            "paper_ids": payload.get("paper_ids"),
            "status": r["status"],
            "created_at": r["created_at"],
            "finished_at": r["finished_at"],
            "duration_ms": r["duration_ms"],
        })
    return {"runs": out}


@router.get("/api/agent/runs/{run_id}")
def get_run(run_id: str, user: dict = Depends(get_current_user)):
    rows = query("SELECT * FROM runs WHERE id=? AND user_id=?", (run_id, user["id"]))
    if not rows:
        raise HTTPException(status_code=404, detail="run not found")
    r = rows[0]
    return {
        "id": r["id"],
        "kind": r["kind"],
        "payload": loads(r["payload"], {}),
        "status": r["status"],
        "created_at": r["created_at"],
        "finished_at": r["finished_at"],
        "duration_ms": r["duration_ms"],
        "final_text": r["final_text"],
        "trace": loads(r["trace"], []),
    }


@router.delete("/api/agent/runs")
def clear_runs(user: dict = Depends(get_current_user)):
    """清空**当前用户**的 Agent 执行历史。"""
    with get_conn() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM runs WHERE user_id=?",
                         (user["id"],)).fetchone()["n"]
        conn.execute("DELETE FROM runs WHERE user_id=?", (user["id"],))
    return {"ok": True, "deleted": int(n)}


@router.delete("/api/agent/runs/{run_id}")
def delete_run(run_id: str, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM runs WHERE id=? AND user_id=?",
                           (run_id, user["id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="执行记录不存在或已删除")
    return {"ok": True}


# ---------------------------------------------------------------------------
# 版本比对（P2-4）：arXiv 同系列两篇论文的结构化差异
# ---------------------------------------------------------------------------
@router.post("/api/compare/version-diff")
def version_diff(payload: dict, user: dict = Depends(get_current_user)):
    """已入库两篇论文的版本差异（章节结构 + 正文相似度 + 关键词）。"""
    from ..services.dedup import version_diff as dedup_diff
    from ..services.store import chunks_of, paper_meta

    old_id = payload.get("old_id") or payload.get("paper_ids", [None, None])[0]
    new_id = payload.get("new_id") or payload.get("paper_ids", [None, None])[1]
    if not old_id or not new_id:
        raise HTTPException(status_code=400, detail="需要 old_id 和 new_id")

    old_meta = paper_meta(user["id"], old_id)
    new_meta = paper_meta(user["id"], new_id)
    if not old_meta or not new_meta:
        raise HTTPException(status_code=404, detail="论文不存在")

    # 复用 dedup.version_diff：它接受 old_paper_id 和一个 parsed dict
    # 我们从两篇已入库论文构造两个 parsed 形式
    def _parsed_from_chunks(pid: str, meta: dict) -> dict:
        chunks = chunks_of(user["id"], pid)
        import json as _json
        return {
            "title": meta["title"],
            "num_pages": meta.get("num_pages"),
            "arxiv_id": meta.get("arxiv_id"),
            "chunks": chunks,
            "meta": meta.get("meta") and _json.dumps(meta["meta"], ensure_ascii=False),
        }

    new_parsed = _parsed_from_chunks(new_id, new_meta)
    diff = dedup_diff(user["id"], old_id, new_parsed)
    # 追加一些前端有用的补充信息
    diff["old_id"] = old_id
    diff["new_id"] = new_id
    diff["old_arxiv"] = old_meta.get("arxiv_id")
    diff["new_arxiv"] = new_meta.get("arxiv_id")
    return diff
