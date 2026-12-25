"""arXiv 拉取并入库的共享流程（HTTP 接口与 Agent 工具共用）。

流程：识别 id → 判重（该用户库内已有同 base_id 直接返回）→ 下载 PDF →
解析 → MinHash 去重 → 落库。所有异常以 RuntimeError 上抛，由调用方转成
HTTP / Agent 错误信息。

阶段 B：下载目录从全局 `data/uploads` 改成 `data/users/{uid}/uploads`，
判重也只看该用户自己的库——两个人各自下载同一篇 arXiv 论文是合法场景，
既不该互判重复，也不该看到对方的标题。
"""
from __future__ import annotations

import uuid

from ..settings import user_subdir
from . import arxiv, classify, dedup, pdf_parser, store


def _classify_parsed(parsed: dict) -> dict:
    """入库分类：与上传路径同一套逻辑，分类绝不允许把入库搞挂。"""
    try:
        return classify.classify_text(
            parsed.get("title") or "", parsed.get("abstract") or "",
            classify.sections_of(parsed.get("chunks")))
    except Exception:
        return {"category": "other", "subcategory": "", "source": "rule",
                "confidence": 0.0, "reason": "分类异常，退回其他"}


def fetch_and_ingest(user_id: str, arxiv_id: str, force: bool = False) -> dict:
    aid = (arxiv_id or "").strip()
    if not aid:
        raise RuntimeError("请提供 arXiv id")
    base = arxiv.base_id(aid)
    if not base:
        raise RuntimeError(f"无法识别 arXiv id：{aid}")

    if not force:
        for p in store.list_papers(user_id):
            if arxiv.base_id(p.get("arxiv_id")) == base:
                return {"status": "exists", "paper_id": p["id"],
                        "arxiv_id": p.get("arxiv_id"), "title": p.get("title")}

    try:
        path = arxiv.download(aid, user_subdir(user_id, "uploads"))
    except RuntimeError as exc:
        raise RuntimeError(str(exc)) from exc

    parsed = pdf_parser.parse_pdf(path, filename=path.name)
    if not parsed.get("arxiv_id"):
        parsed["arxiv_id"] = aid
    dup = dedup.find_duplicates(user_id, parsed)
    if dup and not force:
        return {"status": "duplicate", "filename": path.name,
                "suggestion": dup.get("suggestion"),
                "paper_id": dup.get("paper_id"),
                "title": parsed.get("title")}
    pid = uuid.uuid4().hex[:12]
    # 必须带分类入库：否则这篇论文会退回「其他」，而文库默认视图是
    # 「计算机科学」——用户在检索结果里点了「加入文库」，回头却在自己的
    # 文库里找不到它（列表空，界面不报错）。这与上传路径是同一个根因。
    category = _classify_parsed(parsed)
    store.save_paper(user_id, parsed, str(path), pid, category=category)
    return {"status": "ok", "paper_id": pid, "arxiv_id": parsed.get("arxiv_id"),
            "title": parsed.get("title"), "num_pages": parsed.get("num_pages"),
            "refs_count": len(parsed.get("refs") or []),
            "category": category.get("category") or "other",
            "subcategory": category.get("subcategory") or ""}
