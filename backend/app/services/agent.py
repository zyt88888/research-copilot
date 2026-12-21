"""科研 Agent：Task Planning → Tool Calling → 观察 → 再规划 → 汇总。

- 有 LLM：JSON 计划 + function calling 循环；
- 无 LLM：规则路由（仍可完整演示闭环），并在 trace 中明确标注 offline。
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Generator

from ..db import execute
from ..utils import CJK, snippet
from . import copilot, graph, llm, rag, translate
from .store import (chunks_of, hybrid_search, index_stats, list_papers,
                    now, paper_meta, refs_of)

SYSTEM = """你是"科研小助手 Agent"，可以调用工具完成文献分析任务。
工作方式：先给出 2-5 步计划，再逐步调用工具；每一步只调用一个工具。
输出 JSON：{"thought":"...","tool":"tool_name","args":{...}} 或 {"thought":"...","final":"..."}。
可用工具：
- search_library(query, paper_ids?) 检索文献证据
- paper_detail(paper_id) 查看论文元数据/章节
- compare_papers(paper_ids, aspect) 多篇论文对比
- citation_graph(paper_ids?) 引用图谱与核心节点
- future_work(paper_ids?) 前沿 Idea 提取
- translate_paper(paper_id, lang) 翻译论文要点
- draft_outline(idea, paper_ids?) 生成论文框架
- search_arxiv(query) 在线检索 arXiv 找新论文（不入库）
- search_scholar(query) 在线检索 Semantic Scholar 找新论文（不入库，覆盖 arXiv 之外的会议/期刊）
- fetch_arxiv(arxiv_id) 按 arXiv id 下载并加入文库
- run_python(code) 在沙箱执行 Python（可 import pandas/numpy/matplotlib 做数据处理与画图）
- repro_check(paper_id) 检查论文的 GitHub 仓库与复现性
- recommend_papers(paper_id) 按兴趣推荐库内相似论文
- figure_lookup(paper_id, figure) 查看论文中第 N 张图：裁剪原图并按图注/正文/OCR 解释图意
可用论文：{papers}
规则：不要编造工具与论文 id；信息足够时输出 final。
同一工具最多用一次，需要多步请换不同工具，不要重复相同调用。
统计、数值计算、绘图类任务请用 run_python：可 import pandas/numpy/matplotlib，
工作目录已提供 papers.json（库内论文题录，字段 id/title/year/num_pages），
图片用 plt.savefig('名称.png', dpi=130) 保存即可被系统回收展示。"""

TOOLS = {
    "search_library": "检索文献证据",
    "paper_detail": "查看论文详情",
    "compare_papers": "多篇论文对比",
    "citation_graph": "引用图谱",
    "future_work": "前沿 Idea",
    "answer_question": "基于证据回答问题",
    "translate_paper": "论文翻译",
    "draft_outline": "生成论文框架",
    "search_arxiv": "在线检索 arXiv",
    "search_scholar": "在线检索 Semantic Scholar",
    "fetch_arxiv": "下载 arXiv 论文入库",
    "run_python": "沙箱执行 Python",
    "repro_check": "复现性检查",
    "recommend_papers": "相关论文推荐",
    "figure_lookup": "图表定位与解读",
}


# 多专家路由：按任务关键词选择专家，每个专家只暴露自己的工具子集，
# 避免单一编排器在写作/数据/文献任务之间互相干扰。
SPECIALISTS = {
    "research": {
        "label": "文献研究专家",
        "keywords": r"检索|文献|论文|对比|比较|综述|引用|图谱|证据|核心|前沿|未来|survey|compare|paper|citation|pagerank",
        "role": "负责文献检索、证据核对与多篇论文对比，结论必须注明论文与页码。",
        "tools": ["search_library", "paper_detail", "compare_papers", "citation_graph",
                  "future_work", "answer_question", "search_arxiv", "search_scholar",
                  "fetch_arxiv", "recommend_papers", "figure_lookup", "repro_check"],
    },
    "writing": {
        "label": "学术写作专家",
        "keywords": r"写作|撰写|起草|写一份|框架|大纲|outline|摘要|引言|论文结构|润色|翻译|translate|draft",
        "role": "负责论文结构、摘要/引言撰写与中英互译，不得虚构参考文献。",
        "tools": ["draft_outline", "translate_paper", "answer_question", "search_library",
                  "future_work", "paper_detail"],
    },
    "code": {
        "label": "代码与数据专家",
        "keywords": r"代码|python|统计|计算|画图|图表|绘图|可视化|复现|github|仓库|数据|pandas|numpy|matplotlib|reproduce|reproduc",
        "role": "负责数据分析、绘图与复现性检查，优先用沙箱执行可运行代码。",
        "tools": ["run_python", "repro_check", "figure_lookup", "paper_detail"],
    },
    "general": {
        "label": "综合研究助理",
        "keywords": "",
        "role": "通用科研助理，按任务需要选择合适的工具。",
        "tools": list(TOOLS.keys()),
    },
}


def _plan_tool_defs(names: list[str]) -> list[dict]:
    """把工具注册表转成 OpenAI tools schema（原生 function calling）。"""
    schemas = {
        "search_library": {"query": "string", "paper_ids": "array<string>"},
        "paper_detail": {"paper_id": "string"},
        "compare_papers": {"paper_ids": "array<string>", "aspect": "string"},
        "citation_graph": {"paper_ids": "array<string>"},
        "future_work": {"paper_ids": "array<string>"},
        "answer_question": {"query": "string", "paper_ids": "array<string>"},
        "translate_paper": {"paper_id": "string", "lang": "string"},
        "draft_outline": {"idea": "string", "paper_ids": "array<string>"},
        "search_arxiv": {"query": "string"},
        "search_scholar": {"query": "string"},
        "fetch_arxiv": {"arxiv_id": "string"},
        "run_python": {"code": "string"},
        "repro_check": {"paper_id": "string"},
        "recommend_papers": {"paper_id": "string"},
        "figure_lookup": {"paper_id": "string", "figure": "string"},
    }
    out = []
    for name in names:
        props = schemas.get(name, {"title": "string"})
        out.append({"type": "function", "function": {
            "name": name, "description": TOOLS.get(name, name),
            "parameters": {"type": "object", "properties": {
                **props, "title": {"type": "string", "description": "该步骤的中文说明"}},
                "additionalProperties": True},
        }})
    return out


def route_task(task: str) -> dict:
    """关键词打分选择专家；同分时后注册的专家优先（写作 > 文献）。"""
    text = (task or "").lower()
    name, score = "general", 0
    for key, spec in SPECIALISTS.items():
        if key == "general":
            continue
        hits = len(re.findall(spec["keywords"], text))
        if hits and hits >= score:
            name, score = key, hits
    spec = SPECIALISTS[name]
    return {"name": name, "label": spec["label"], "role": spec["role"],
            "tools": spec["tools"], "matched": score}

# 各工具用于执行级去重的身份参数（其余参数不影响结果语义）
_DEDUP_KEYS = {
    "search_library": ("query", "paper_ids"),
    "paper_detail": ("paper_id",),
    "compare_papers": ("paper_ids", "aspect"),
    "citation_graph": ("paper_ids",),
    "future_work": ("paper_ids",),
    "answer_question": ("query", "paper_ids"),
    "translate_paper": ("paper_id", "lang"),
    "draft_outline": ("idea", "paper_ids"),
    "search_arxiv": ("query",),
    "search_scholar": ("query",),
    "fetch_arxiv": ("arxiv_id",),
    "run_python": ("code",),
    "repro_check": ("paper_id",),
    "recommend_papers": ("paper_id",),
    "figure_lookup": ("paper_id", "figure"),
}


def _norm(v):
    if isinstance(v, str):
        return re.sub(r"\s+", " ", v.strip().lower())
    if isinstance(v, (list, tuple)):
        return sorted((_norm(x) for x in v), key=str)
    return v


def _dedup_key(tool: str, args: dict) -> str | None:
    """按工具身份参数生成去重键；未登记的工具不参与去重。"""
    keys = _DEDUP_KEYS.get(tool)
    if not keys:
        return None
    ident = {k: _norm(args.get(k)) for k in keys if args.get(k) is not None}
    return tool + "|" + json.dumps(ident, sort_keys=True, ensure_ascii=False)


def _papers_brief(user_id: str) -> list[dict]:
    return [{"id": p["id"], "title": (p["title"] or "")[:80], "year": p.get("year")}
            for p in list_papers(user_id)]


def _result_paper_ids(result: dict) -> list[str]:
    """从工具结果里抽出涉及的 paper_id，用于后续步骤兜底。"""
    out: list[str] = []
    if not isinstance(result, dict):
        return out
    for item in result.get("items") or []:
        pid = (item or {}).get("paper_id") or (item or {}).get("paper")
        if pid:
            out.append(str(pid))
    for pid in result.get("papers") or []:
        if pid:
            out.append(str(pid))
    pid = result.get("paper_id")
    if pid:
        out.append(str(pid))
    return out


def _run_tool(user_id: str, name: str, args: dict) -> dict:
    """Agent 工具分派。user_id 贯穿所有工具：Agent 能做的每一件事都必须
    落在当前用户自己的文献库上，否则「一句话让助手总结某篇论文」就成了
    绕过前端校验的越权入口。"""
    if name == "search_library":
        query = _expand_query(args.get("query", ""))
        ids = args.get("paper_ids") or None
        hits = hybrid_search(user_id, query, ids, top_k=6)
        return {"tool": name, "query": query,
                "items": [{"paper_id": h["paper_id"], "page": h["page"],
                           "bbox": h["bbox"], "section": h["section"],
                           "text": snippet(h["text"], 300)} for h in hits]}
    if name == "paper_detail":
        pid = args.get("paper_id", "")
        meta = paper_meta(user_id, pid)
        if not meta:
            return {"tool": name, "error": f"未找到论文 {pid}"}
        toc = meta.get("meta", {}).get("toc", [])[:20]
        return {"tool": name, "paper": {"id": pid, "title": meta["title"],
                                        "authors": meta["authors"], "year": meta["year"],
                                        "abstract": snippet(meta.get("abstract") or "", 500),
                                        "num_pages": meta.get("num_pages"),
                                        "toc": toc,
                                        "refs": len(refs_of(user_id, pid))}}
    if name == "compare_papers":
        ids = args.get("paper_ids") or []
        if not ids:
            # 没有指定论文时，先提取英文技术词检索相关论文（中文停用词会干扰 BM25）
            aspect = args.get("aspect") or args.get("query") or ""
            query = aspect
            eng_words = re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", aspect)
            if eng_words:
                query = " ".join(eng_words)  # 用英文技术词检索更准
            if query:
                hits = hybrid_search(user_id, query, None, top_k=10)
                seen = []
                for h in hits:
                    if h["paper_id"] not in seen:
                        seen.append(h["paper_id"])
                    if len(seen) >= 3:
                        break
                ids = seen
            if not ids:
                # 不允许用「库里随便 3 篇」冒充用户要对比的论文
                return {"tool": name,
                        "error": "未能确定要对比的论文：任务里没有点名文献，检索也没有命中。"
                                 "请先检索或明确指定论文标题。"}
        papers = [paper_meta(user_id, i) for i in ids]
        papers = [p for p in papers if p]
        if len(papers) < 2:
            return {"tool": name, "error": "至少需要 2 篇论文"}
        res = rag.compare(user_id, papers,
                          args.get("aspect", "核心方法、参数规模与实验结论"))
        return {"tool": name, **res, "papers": [p["id"] for p in papers]}
    if name == "citation_graph":
        res = graph.build_graph(user_id, args.get("paper_ids") or None)
        return {"tool": name, "stats": res["stats"],
                "top": [{"title": n["title"], "role": n["role"],
                         "pagerank": n["pagerank"]} for n in res["top"]]}
    if name == "future_work":
        res = graph.future_work(user_id, args.get("paper_ids") or None)
        return {"tool": name, "items": [
            {"title": snippet(i["text"], 180), "status": i["status"],
             "paper": i["paper_title"], "page": i["page"]} for i in res["items"][:5]]}
    if name == "answer_question":
        res = rag.answer(user_id, _expand_query(args.get("query", "")),
                         args.get("paper_ids") or None)
        return {"tool": name, "answer": res.get("answer", ""),
                "mode": res.get("mode"), "confidence": res.get("confidence"),
                "sources": [{"sid": s["sid"], "paper_title": s.get("paper_title"),
                             "page": s.get("page"),
                             "section": s.get("section"),
                             "text": s.get("text", "")} for s in res.get("sources", [])]}
    if name == "translate_paper":
        res = translate.translate_chunks(user_id, args.get("paper_id", ""),
                                         args.get("lang", "zh"), limit=4)
        return {"tool": name, "mode": res["mode"],
                "items": [{"source": snippet(i["source"], 200),
                           "translation": snippet(i["translation"], 220)}
                          for i in res["items"][:3]]}
    if name == "draft_outline":
        res = copilot.outline(user_id, args.get("idea", ""),
                              args.get("paper_ids") or None)
        return {"tool": name, "mode": res["mode"],
                "markdown": res["markdown"][:2500],
                "references": res.get("references", [])}
    if name == "search_arxiv":
        from . import arxiv as arxiv_service
        from .store import rewrite_query
        q = args.get("query", "")
        # arXiv 只认英文：中文任务先改写为英文关键词，否则 all:<中文> 会返回无关结果
        if CJK.search(q):
            q = rewrite_query(q) or q
        cands = arxiv_service.search(q, limit=min(int(args.get("limit", 5)), 10))
        return {"tool": name, "query": q, "candidates": [
            {"arxiv_id": c["arxiv_id"], "title": c["title"][:120],
             "authors": (c["authors"] or [])[:3], "year": c.get("year"),
             "summary": snippet(c.get("summary", ""), 220)} for c in cands]}
    if name == "search_scholar":
        from . import scholar as scholar_service
        from .store import rewrite_query
        q = args.get("query", "")
        # S2 以英文语料为主，中文任务同样先改写
        if CJK.search(q):
            q = rewrite_query(q) or q
        cands = scholar_service.search(q, limit=min(int(args.get("limit", 5)), 10))
        return {"tool": name, "query": q, "candidates": [
            {"arxiv_id": c.get("arxiv_id"), "title": c["title"][:120],
             "authors": (c["authors"] or [])[:3], "year": c.get("year"),
             "venue": c.get("venue"), "citations": c.get("citations"),
             "summary": snippet(c.get("summary", ""), 220)} for c in cands]}
    if name == "fetch_arxiv":
        from . import ingest
        try:
            return {"tool": name,
                    **ingest.fetch_and_ingest(user_id, args.get("arxiv_id", ""))}
        except RuntimeError as exc:
            return {"tool": name, "error": str(exc)}
    if name == "repro_check":
        from . import insights
        pid = args.get("paper_id") or (list_papers(user_id)[0]["id"]
                                       if list_papers(user_id) else "")
        res = insights.reproducibility(user_id, pid)
        return {"tool": name, **res}
    if name == "recommend_papers":
        from . import insights
        pid = args.get("paper_id") or (list_papers(user_id)[0]["id"]
                                       if list_papers(user_id) else "")
        res = insights.recommend(user_id, pid, int(args.get("top_k", 5)))
        return {"tool": name, **res}
    if name == "figure_lookup":
        from . import figures
        n = int(args.get("figure") or args.get("n") or 1)
        # 未指定论文时按文库顺序找第一篇能定位到该图的（避免撞上无图的扫描件）
        cands = [args["paper_id"]] if args.get("paper_id") else []
        cands += [p["id"] for p in list_papers(user_id) if p["id"] not in cands]
        res = None
        for pid in cands:
            r = figures.answer_figure(user_id, f"图 {n} 展示了什么", pid, n)
            if r and not r.get("error") and (r.get("caption") or r.get("image_url")):
                res = r
                res["paper_id"] = pid
                break
        if not res:
            return {"tool": name, "error": f"库中未定位到图 {n}"}
        # 对齐 run_python 的图片返回结构，Agent 页可直接渲染
        res["images"] = ([{"name": f"figure_{n}.png", "url": res["image_url"]}]
                         if res.get("image_url") else [])
        return {"tool": name, **res}
    if name == "run_python":
        from . import codeexec
        rows = [{"id": p["id"], "title": p["title"], "year": p.get("year"),
                 "num_pages": p.get("num_pages")} for p in list_papers(user_id)]
        res = codeexec.run_code(user_id, args.get("code", ""),
                                datasets={"papers.json": rows})
        return {"tool": name, **res}
    return {"tool": name, "error": f"未知工具 {name}"}


def _gen_python(task: str) -> str:
    """按任务生成一段可执行的 Python（沙箱内工作目录有 papers.json）。"""
    if not llm.is_available():
        return ""
    try:
        raw = llm.chat([
            {"role": "system", "content":
                "你是 Python 数据分析助手。只输出可执行代码，不要解释、不要 Markdown 代码块标记。"
                "工作目录有 papers.json（库内论文题录，字段 id/title/year/num_pages）。"
                "需要出图时用 matplotlib 并 plt.savefig('chart.png', dpi=130)。"
                "代码不要读取网络、不要访问工作目录以外的路径。"},
            {"role": "user", "content": task},
        ], max_tokens=900)
        code = (raw or "").strip()
        if code.startswith("```"):
            code = code.split("```")[1] if len(code.split("```")) > 1 else code
            code = code.split("\n", 1)[1] if "\n" in code and code.startswith("python") else code
        return code.strip()
    except Exception:
        return ""


def _title_aliases(title: str) -> list[str]:
    """论文标题的可用别名。

    任务里常只写短名（例如「FlashAttention」），而库里标题是
    「FlashAttention: Fast and Memory-Efficient Exact Attention with IO-Awareness」，
    只按全标题匹配会导致点名论文识别不出来。这里取：全标题、冒号前主标题、
    以及主标题中的英文专有名词片段。
    """
    title = (title or "").strip()
    if not title:
        return []
    out = [title]
    head = title.split(":")[0].strip()
    if len(head) >= 4:
        out.append(head)
    # 主标题里的连续大写/驼峰词（如 FlashAttention、RoBERTa、CoT）
    for token in re.findall(r"[A-Za-z][A-Za-z0-9]*(?:[A-Z][A-Za-z0-9]*)+", head):
        if len(token) >= 4:
            out.append(token)
    seen, uniq = set(), []
    for x in out:
        k = x.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return uniq


def _task_paper_ids(user_id: str, task: str) -> list[str]:
    """任务文本里点名了文献时，解析成 paper_id，限定检索范围。

    支持三种写法：完整标题、冒号前的主标题（短名）、以及
    《书名号》里的短名。全标题匹配优先级最高。
    """
    try:
        papers = list_papers(user_id)
    except Exception:
        return []
    t = (task or "").lower()
    full_hits: list[str] = []
    alias_hits: list[tuple[int, str]] = []
    for p in papers:
        title = (p.get("title") or "").strip()
        if not title:
            continue
        aliases = _title_aliases(title)
        if len(title) >= 8 and title.lower() in t:
            full_hits.append(p["id"])
            continue
        for i, alias in enumerate(aliases):
            a = alias.lower().strip()
            if len(a) < 4:
                continue
            if re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])", t):
                alias_hits.append((i, p["id"]))
                break
    hits = full_hits + [pid for _, pid in sorted(alias_hits, key=lambda x: x[0])]
    seen, uniq = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            uniq.append(h)
    return uniq[:3]


def _system_prompt(user_id: str, routing: dict | None = None) -> str:
    """SYSTEM 内含字面量 JSON 花括号，不能用 str.format，只做占位替换。"""
    prompt = SYSTEM.replace("{papers}",
                            json.dumps(_papers_brief(user_id), ensure_ascii=False))
    if routing:
        prompt += (f"\n\n当前专家角色：{routing['label']}。{routing['role']}"
                   f"\n本轮只允许使用这些工具：{', '.join(routing['tools'])}；"
                   f"不得调用未列出的工具。")
    return prompt


def _filter_steps(steps: list[dict], routing: dict) -> list[dict]:
    """只保留该专家允许的工具（final 恒可用）。"""
    allowed = set(routing["tools"]) | {"final"}
    return [s for s in (steps or []) if (s.get("tool") or "search_library") in allowed]


def _default_step(routing: dict, task: str) -> dict:
    name = routing["name"]
    if name == "code":
        return {"title": "沙箱执行数据分析/绘图", "tool": "run_python",
                "args": {"code": ""}}
    if name == "writing":
        return {"title": "生成论文框架", "tool": "draft_outline", "args": {"idea": task}}
    return {"title": "检索相关证据", "tool": "search_library", "args": {"query": task}}


def _ensure_plan(steps: list[dict], task: str, routing: dict) -> list[dict]:
    """过滤越权工具；若只剩 final，则补一个该专家的默认步骤。"""
    kept = _filter_steps(steps, routing)
    if not any((s.get("tool") or "search_library") != "final" for s in kept):
        kept = [_default_step(routing, task)] + [s for s in kept
                                                 if s.get("tool") == "final"]
    return kept


def plan_steps(user_id: str, task: str,
               paper_ids: list[str] | None = None) -> dict:
    routing = route_task(task)
    papers = _papers_brief(user_id)
    if llm.is_available():
        prompt = (f"任务：{task}\n候选论文：{json.dumps(papers, ensure_ascii=False)}\n"
                  f"默认论文范围：{paper_ids or '全部'}\n先输出计划（步骤数组），"
                  f'再按 {{"thought","tool","args"}} 逐步执行。')
        try:
            data = llm.json_chat(_system_prompt(user_id, routing),
                                 prompt,
                                 '{"steps":[{"title":"string","tool":"string"}],'
                                 '"next":{"thought":"string","tool":"string","args":{}}}')
            return {**data, "steps": _ensure_plan(data.get("steps") or [], task, routing),
                    "specialist": routing}
        except Exception as exc:
            return {"_error": str(exc),
                    "steps": _ensure_plan(_offline_plan(task), task, routing),
                    "specialist": routing, "mode": "offline-fallback"}
    return {"steps": _ensure_plan(_offline_plan(task), task, routing),
            "specialist": routing, "mode": "offline"}


def _offline_plan(task: str) -> list[dict]:
    t = task.lower()
    plan = []
    if re.search(r"对比|比较|compare|vs", t):
        plan.append({"title": "检索各论文相关证据", "tool": "search_library",
                     "args": {"query": task}})
        plan.append({"title": "生成多维对比表", "tool": "compare_papers",
                     "args": {"aspect": task}})
    if re.search(r"图谱|引用|citation|核心|基石", t):
        plan.append({"title": "构建引用图谱并计算 PageRank", "tool": "citation_graph", "args": {}})
    if re.search(r"创新|贡献|contribution|总结|summary|方法|原理|优点|核心|是什么", t):
        plan.append({"title": "基于证据回答问题", "tool": "answer_question",
                     "args": {"query": task}})
    if re.search(r"未来|前沿|idea|创新点|future", t):
        plan.append({"title": "抽取 Future Work 并判断是否已解决", "tool": "future_work", "args": {}})
    if re.search(r"翻译", t):
        plan.append({"title": "翻译核心段落", "tool": "translate_paper", "args": {}})
    if re.search(r"框架|大纲|outline|写作|论文结构", t):
        plan.append({"title": "生成无幻觉论文框架", "tool": "draft_outline", "args": {"idea": task}})
    if re.search(r"arxiv|最新论文|新论文|下载|入库|检索外部", t):
        plan.append({"title": "在线检索 arXiv 候选论文", "tool": "search_arxiv",
                     "args": {"query": task, "limit": 5}})
    if re.search(r"复现|github|代码仓库|开源", t):
        plan.append({"title": "检查 GitHub 仓库与复现性", "tool": "repro_check", "args": {}})
    if re.search(r"推荐|相似|相关论文|接着读", t):
        plan.append({"title": "按兴趣推荐相关论文", "tool": "recommend_papers", "args": {}})
    m_fig = re.search(r"(?:图\s*|figure\s*)(\d+)", t)
    if m_fig:
        plan.append({"title": f"定位并解读图 {m_fig.group(1)}", "tool": "figure_lookup",
                     "args": {"figure": int(m_fig.group(1))}})
    if not plan:
        plan.append({"title": "检索相关证据", "tool": "search_library",
                     "args": {"query": task}})
    plan.append({"title": "汇总证据与结论", "tool": "final", "args": {}})
    return plan


def run(user_id: str, task: str, paper_ids: list[str] | None = None,
        max_steps: int = 6) -> Generator[dict, None, None]:
    """生成器事件：plan / step / tool / token / final / error。
    生成器耗尽时，调用方必须调 persist_run() 把 trace 落库。"""
    run_id = uuid.uuid4().hex[:12]
    steps: list[dict] = []
    trace: list[dict] = []
    collected_final = ""
    offline = not llm.is_available()
    routing = route_task(task)
    # 用户在任务里点名了论文时，检索/问答/未来工作都锁定到该论文
    scope_ids = paper_ids or _task_paper_ids(user_id, task)
    specialist = {"name": routing["name"], "label": routing["label"],
                  "role": routing["role"], "tools": routing["tools"]}
    t0 = now()
    # 先插一条进行中的记录（status=running），失败时也有迹可循
    execute("INSERT OR IGNORE INTO runs (id,user_id,kind,payload,status,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (run_id, user_id, "agent",
             json.dumps({"task": task, "paper_ids": paper_ids},
                        ensure_ascii=False),
             "running", t0))

    yield {"type": "start", "run_id": run_id, "task": task,
           "offline": offline, "specialist": specialist,
           # 给前端展示用的人类可读运行模式标签
           "mode_label": "稳健模式（本地检索 + 抽取式归纳）" if offline else "在线规划模式"}

    if llm.is_available():
        try:
            # 优先走原生 function calling；网关不支持 tools 时自动降级到 prompt JSON
            tool_defs = _plan_tool_defs(routing["tools"])
            planned = llm.tool_chat([
                {"role": "system", "content": _system_prompt(user_id, routing)},
                {"role": "user", "content": f"任务：{task}\n请规划 2-5 步，每步调用一个工具。"},
            ], tool_defs)
            plan = [{"title": c["arguments"].get("title") or TOOLS.get(c["name"], c["name"]),
                     "tool": c["name"], "args": c["arguments"]}
                    for c in planned["calls"] if c["name"] in TOOLS]
            if not plan:
                raise RuntimeError("模型未返回有效工具调用")
            trace.append({"step": 0, "note": "原生 Function Calling 规划"})
        except Exception:
            try:
                planner = llm.chat([
                    {"role": "system", "content": _system_prompt(user_id, routing)},
                    {"role": "user", "content":
                        f"任务：{task}\n请先给 2-5 步计划 JSON："
                        '{"steps":[{"title":"...","tool":"..."}]}\n'
                        "工具与参数：search_library(query) / paper_detail(paper_id) / "
                        "compare_papers(paper_ids,aspect) / citation_graph() / future_work() / "
                        "answer_question(query) / translate_paper(paper_id,lang) / "
                        "draft_outline(idea) / search_arxiv(query) / fetch_arxiv(arxiv_id) / "
                        "run_python（统计、计算、画图一律用它）/ repro_check(paper_id) / "
                        "recommend_papers(paper_id)。"},
                ], max_tokens=500)
                plan = llm.parse_json(planner).get("steps", [])
            except Exception as exc2:
                plan = []
                trace.append({"step": 0, "note": f"规划失败，使用规则计划：{exc2}"})
        steps = _ensure_plan(plan[:max_steps] if plan else _offline_plan(task),
                             task, routing)
    else:
        steps = _ensure_plan(_offline_plan(task), task, routing)

    yield {"type": "plan", "steps": steps, "specialist": specialist}

    observations: list[dict] = []
    used: set[str] = set()
    # 本次运行实际检索到的论文，供后续步骤兜底使用
    run_papers: list[str] = []
    for i, step in enumerate(steps, start=1):
        tool = step.get("tool") or "search_library"
        if tool == "final":
            break
        args = step.get("args") or {}
        if tool == "compare_papers":
            # 优先用用户/任务里点名的论文；模型没给参数时用本次检索到的论文，
            # 绝不允许退化成「库里随便取前 3 篇」去对比无关文献
            if not args.get("paper_ids"):
                picked = list(scope_ids) or list(run_papers)
                if picked:
                    args["paper_ids"] = picked[:3]
            if not args.get("aspect"):
                args["aspect"] = task
        if tool == "answer_question":
            # 用户指定论文、或任务里点名了论文时，回答限定在该范围
            args.setdefault("query", task)
            if scope_ids and not args.get("paper_ids"):
                args["paper_ids"] = scope_ids
        if tool in ("future_work", "search_library") and scope_ids and not args.get("paper_ids"):
            args["paper_ids"] = scope_ids
        if tool == "search_library" and not args.get("query"):
            args["query"] = task
        if tool == "paper_detail" and not args.get("paper_id"):
            picked = list(scope_ids) or list(run_papers)
            if picked:
                args["paper_id"] = picked[0]
        if tool == "translate_paper" and not args.get("paper_id"):
            papers = list_papers(user_id)
            args["paper_id"] = (papers[0]["id"] if papers else "")
        if tool == "run_python" and not args.get("code"):
            # 规划阶段通常只给工具名，代码在执行阶段由模型按任务生成
            args["code"] = _gen_python(task)
        # 幂等工具（及同工具同参数）重复执行只会浪费额度。
        # 注意：必须在默认参数填充之后计算键，否则多个待生成代码的 run_python
        # 规划步骤键相同会被误杀；键按工具语义归一化（大小写/空白/列表顺序不敏感）
        key = _dedup_key(tool, args)
        if key and key in used:
            trace.append({"step": i, "tool": tool, "skipped": "重复调用已跳过"})
            observations.append({"tool": tool, "note":
                                 "相同调用已执行过，结果见上文；如需深入请换用其他工具或调整参数"})
            continue
        if key:
            used.add(key)
        yield {"type": "step_start", "index": i, "title": step.get("title", tool),
               "tool": tool, "args": args, "at": now(), "thought": step.get("thought", "")}
        try:
            result = _run_tool(user_id, tool, args)
        except Exception as exc:
            result = {"tool": tool, "error": str(exc)}
        observations.append(result)
        for _pid in _result_paper_ids(result):
            if _pid not in run_papers:
                run_papers.append(_pid)
        trace.append({"step": i, "tool": tool, "args": args, "result": result})
        yield {"type": "tool_result", "index": i, "tool": tool,
               "result": _compact(result), "at": now(),
               "ok": not bool(result.get("error")) if isinstance(result, dict) else True}

    # 汇总：工具结果直接交给模型（或离线拼接），并流式输出
    if llm.is_available():
        summary_prompt = (
            f"任务：{task}\n工具结果：\n{json.dumps(_compact(observations), ensure_ascii=False)[:9000]}\n\n"
            "请用中文输出结论：先给 3 条要点，再给一段解释；涉及原文必须注明论文与页码。"
        )
        try:
            collected = ""
            for delta in llm.stream_chat([
                {"role": "system", "content": "你是严谨的科研助手，只依据工具结果作答。"},
                {"role": "user", "content": summary_prompt},
            ], max_tokens=1400):
                collected += delta
                collected_final += delta
                yield {"type": "token", "text": delta}
            final_text = collected
        except Exception as exc:
            final_text = _offline_summary(task, observations) + f"\n\n（LLM 失败：{exc}）"
            collected_final = final_text
            yield {"type": "token", "text": final_text}
    else:
        final_text = _offline_summary(task, observations)
        collected_final = final_text
        yield {"type": "token", "text": final_text}

    finished = now()
    # 落库：把 trace + final 写 runs
    try:
        execute("UPDATE runs SET trace=?, final_text=?, finished_at=?, "
                "duration_ms=?, status='done' WHERE id=? AND user_id=?",
                (json.dumps(trace, ensure_ascii=False, default=str),
                 final_text, finished,
                 int((__import__("datetime").datetime.fromisoformat(finished) -
                      __import__("datetime").datetime.fromisoformat(t0))
                     .total_seconds() * 1000),
                 run_id))
    except Exception:
        pass  # DB 落库失败不影响流式输出
    yield {"type": "final", "run_id": run_id, "answer": final_text,
           "trace": trace, "offline": offline}


def _extract_keywords(text: str) -> set[str]:
    """从任务/问题中提取关键词（中文 2+ 字、英文 3+ 字，去停用词）。"""
    stop = {"the", "and", "for", "with", "that", "this", "from", "have", "which",
            "什么", "怎么", "如何", "为什么", "哪些", "对比", "比较", "区别", "分析",
            "总结", "归纳", "请问", "帮我", "一下", "它们", "我们", "你们"}
    zh_stop = {w for w in stop if re.search(r"[\u4e00-\u9fff]", w)}
    words: set[str] = set()
    for w in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z]{3,}", text.lower()):
        if w in stop:
            continue
        # 中文分词不精确时（如「的区别」）把含停用词的整段丢掉，避免噪音关键词
        if re.search(r"[\u4e00-\u9fff]", w) and any(s in w for s in zh_stop):
            continue
        words.add(w)
    return words


def _relevance(text: str, keywords: set[str]) -> int:
    """文本与关键词的重合数，用于过滤无关证据。"""
    if not keywords:
        return 1
    low = text.lower()
    return sum(1 for k in keywords if k in low)


# 中文任务意图 → 英文检索词，避免中文关键词在英文论文上完全打不中
_INTENT_TERMS = {
    "创新点": "contribution novelty key idea",
    "贡献": "contribution",
    "研究方向": "future work direction",
    "未来": "future work",
    "可延伸": "future work extension",
    "局限": "limitation",
    "方法": "method approach",
    "实验": "experiment evaluation",
    "结论": "conclusion",
    "摘要": "abstract",
}


def _expand_query(query: str) -> str:
    q = (query or "").strip()
    extras = [en for zh, en in _INTENT_TERMS.items() if zh in q]
    return (q + " " + " ".join(extras)).strip() if extras else q


def _is_boilerplate(text: str) -> bool:
    """版权/下载地址等样板句，不能当结论或证据。"""
    t = (text or "").strip()
    if len(t) < 20:
        return True
    low = t.lower()
    if any(p in low for p in ("can be found at", "downloaded from", "all rights reserved",
                              "dedicated to", "copyright", "isbn", "published by",
                              "table of contents", "appreciate help", "errata",
                              "please contact", "improving this document")):
        return True
    rest = re.sub(r"https?://\S+", "", t)
    return len(re.sub(r"[\s\W_]+", "", rest)) < 20


def _section_excerpts(evidence: list[dict], names: tuple[str, ...]) -> list[str]:
    """按章节优先级取原文摘录（摘要 → 结论 → 引言），供离线创新点总结。"""
    picked: list[str] = []
    for name in names:
        for e in evidence:
            sec = str(e.get("section") or "").lower()
            body = e.get("text") or ""
            if name in sec and len(body) >= 80 and not _is_boilerplate(body):
                if body not in picked:
                    picked.append(snippet(body, 240))
                break
        if len(picked) >= 2:
            break
    return picked


def _clean_conclusion_block(text: str) -> str:
    """清洗结论块：剥掉列表编号/项目符号，丢弃碎片与章节标题行。"""
    kept: list[str] = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        s = re.sub(r"^\d+[\.\)]\s*", "", s)      # 「1. xxx」→「xxx」
        s = re.sub(r"^[-*•]\s*", "", s)          # 「- xxx」→「xxx」
        if len(s) < 12 and not s.endswith(("。", "！", "？", ".", "；", ";")):
            continue                              # 碎片（如「…」）丢弃
        if _looks_like_section_header(s):
            continue
        kept.append(s)
    return "\n".join(kept).strip()


def _extract_conclusion(answer: str) -> str:
    """从 RAG answer 中提取「综合结论」段落到下一个 ** 标题为止。"""
    if not answer:
        return ""
    # 找 **综合结论** 段落
    m = re.search(r"\*\*综合结论\*\*\s*\n?(.*?)(?=\n\*\*|\Z)", answer, re.DOTALL)
    if m:
        text = _clean_conclusion_block(m.group(1))
        if text:
            return text
    # 没有综合结论段或内容是标题，取第一段有意义的非空内容
    for line in answer.split("\n"):
        line = line.strip()
        if not line or line.startswith("**") or line.startswith("#"):
            continue
        if _looks_like_section_header(line):
            continue
        # 跳过证据列表的编号行（如「1. …」），它不是结论
        if re.match(r"^\d+[\.\)]\s*\S{0,12}$", line):
            continue
        return snippet(line, 300)
    return ""


def _looks_like_section_header(text: str) -> bool:
    """判断文本是否像章节编号/标题（如 '12.7.2 Masked self-attention'）。"""
    t = text.strip()
    # 以数字编号开头（如 12.7.2、3.1、Figure 1）
    if re.match(r"^(\d+\.)+\d*\s*[A-Z]", t):
        return True
    if re.match(r"^(Figure|Table|Section|Algorithm)\s*\d+", t, re.I):
        return True
    # 全大写且很短（像标题）
    if len(t) < 40 and t.upper() == t and t.replace(" ", "").isalpha():
        return True
    return False


def _offline_summary(task: str, observations: list[dict]) -> str:
    """有逻辑的离线总结：综合结论 → 分维度证据 → 过滤无关内容。"""
    keywords = _extract_keywords(task)
    is_compare = any(w in task for w in ("对比", "比较", "区别", "差异", "compare", "vs", "VS"))
    wants_contrib = any(w in task for w in ("创新点", "贡献", "亮点", "主要工作",
                                            "contribution", "novelty"))
    wants_future = any(w in task for w in ("研究方向", "未来", "可延伸", "展望",
                                           "future", "direction"))
    future_items: list[dict] = []
    # 任务里用《标题》点名了文献时，只保留该文献的未来工作，避免串到别的论文
    m = re.search(r"《([^》]{4,})》", task)
    focus = m.group(1).strip().lower() if m else ""

    # ---- 1. 收集所有证据，带相关性评分 ----
    all_evidence: list[dict] = []  # {text, page, paper_title, relevance}
    answer_text = ""
    compare_text = ""

    for obs in observations:
        tool = obs.get("tool")
        if tool == "answer_question":
            answer_text = str(obs.get("answer", ""))
            for r in (obs.get("sources") or []):
                body = (r.get("text") or "").strip()
                if not body:
                    continue
                # 只存正文：把 section 名拼进正文会被 _looks_like_section_header 误判成标题
                all_evidence.append({
                    "text": body, "section": r.get("section"),
                    "page": r.get("page"), "paper_title": r.get("paper_title"),
                    "sid": r.get("sid"), "relevance": _relevance(body, keywords)})
        elif tool == "search_library":
            for it in obs.get("items", []):
                all_evidence.append({
                    "text": it.get("text", ""), "page": it.get("page"),
                    "paper_title": it.get("paper_title") or it.get("paper_id"),
                    "relevance": _relevance(it.get("text", ""), keywords)})
        elif tool == "compare_papers":
            compare_text = str(obs.get("answer", ""))
        elif tool == "future_work":
            for it in obs.get("items", []):
                future_items.append({
                    "title": it.get("title", ""), "status": it.get("status"),
                    "paper": it.get("paper"), "page": it.get("page")})
                # 未来工作单独成段；纯「列研究方向」任务不再混进支撑证据
                if not wants_future:
                    all_evidence.append({
                        "text": it.get("title", ""), "page": it.get("page"),
                        "paper_title": it.get("paper"), "relevance": 1})

    # ---- 2. 生成综合结论 ----
    conclusion = ""
    if answer_text:
        conclusion = _extract_conclusion(answer_text)
        if _is_boilerplate(conclusion):
            conclusion = ""
    # 创新点/贡献类问题：直接按摘要 → 结论 → 引言取原文，避免被无关高频词带偏
    if wants_contrib and not conclusion:
        excerpts = _section_excerpts(all_evidence, ("abstract", "conclusion", "introduction"))
        if excerpts:
            conclusion = "\n".join(excerpts)
    # 结论是章节标题、空、或无标点的短碎片时才回退到证据正文（25 字中文句子算有效结论）
    too_short = (len(conclusion) < 15
                 and not conclusion.rstrip().endswith(("。", "！", "？", ".", "；", ";")))
    # 创新点类任务若没拿到摘要/结论段，就不要用「最相关段落」硬凑结论
    if (not wants_contrib) and (not conclusion or _looks_like_section_header(conclusion)
                                or too_short) and all_evidence:
        candidates = [e for e in all_evidence
                      if not _looks_like_section_header(e["text"])
                      and not _is_boilerplate(e["text"]) and len(e["text"]) > 50]
        if candidates:
            top = max(candidates, key=lambda e: e["relevance"])
            conclusion = snippet(top["text"], 260)

    # ---- 3. 过滤 + 排序证据：只保留相关的、非标题的，按相关性降序 ----
    relevant = [e for e in all_evidence
                if e["relevance"] > 0 and not _looks_like_section_header(e["text"])
                and not _is_boilerplate(e["text"]) and len(e["text"]) > 30]
    if not relevant:
        # 放宽：不要求关键词重合，但排除纯标题与版权/下载样板句
        relevant = [e for e in all_evidence
                    if not _looks_like_section_header(e["text"])
                    and not _is_boilerplate(e["text"]) and len(e["text"]) > 30]

    def _rank(e: dict) -> int:
        if not wants_contrib:
            return e["relevance"]
        sec = str(e.get("section") or "").lower()
        bonus = 3 if "abstract" in sec else 2 if "conclusion" in sec \
            else 1 if "introduction" in sec else 0
        return e["relevance"] + bonus

    relevant.sort(key=_rank, reverse=True)
    relevant = relevant[:6]  # 最多 6 条
    if focus:
        focused_ev = [e for e in relevant
                      if focus[:12] in (e.get("paper_title") or "").lower()]
        if focused_ev:
            relevant = focused_ev
        focused_fw = [it for it in future_items
                      if focus[:12] in (it.get("paper") or "").lower()]
        future_items = focused_fw

    # ---- 4. 组装输出 ----
    lines = [f"### 任务：{task}", ""]

    if conclusion:
        lines.append("**综合结论**")
        lines.append(conclusion)
        lines.append("")
    elif wants_contrib:
        # 摘要字段为空/仅版权信息时，宁可明说，也不拿无关段落冒充结论
        lines.append("**综合结论**")
        lines.append("离线模式下未从该文献抽取到可核验的摘要或贡献段落"
                     "（该 PDF 的摘要字段为空或仅为版权/下载信息）。"
                     "下面只列出可核验的原文证据；接入在线模型可生成论述式总结。")
        lines.append("")

    if is_compare and compare_text:
        lines.append("**对比分析**")
        lines.append(compare_text[:800])
        lines.append("")

    if future_items:
        lines.append("**可延伸研究方向**")
        for i, it in enumerate(future_items[:5], 1):
            status = "（仍开放）" if it.get("status") == "open" else "（已有后续工作）"
            paper = (it.get("paper") or "论文").strip()[:30]
            page = it.get("page")
            lines.append(f"{i}. {snippet(it.get('title') or '', 120)}{status}"
                         f" —— 《{paper}》第 {page} 页")
        lines.append("")

    if relevant:
        lines.append("**支撑证据**（按相关度排序）")
        for i, e in enumerate(relevant, 1):
            title = (e.get("paper_title") or "").strip()[:30] or "论文"
            page = e.get("page")
            text = snippet(e["text"], 200)
            lines.append(f"{i}. 《{title}》第 {page} 页：{text}")
        lines.append("")

    lines.append("_提示：当前为离线归纳模式；接入 LLM_API_KEY 可获得更连贯的论述式回答。_")
    return "\n".join(lines)


def _compact(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, (int, float, bool)) or v is None:
                out[k] = v
            elif isinstance(v, str):
                out[k] = snippet(v, 300) if len(v) > 300 else v
            elif isinstance(v, list):
                out[k] = [_compact(x) for x in v[:5]]
            else:
                out[k] = snippet(str(v), 200)
        return out
    if isinstance(obj, list):
        return [_compact(x) for x in obj[:5]]
    return obj

