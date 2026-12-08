"""入库自动分类：固定 7 个大类，单选；LLM 优先，规则兜底。

设计取舍：
1. **只要大类**。分类的目的是让文库能筛，不是做主题建模；再往下分小类会立刻
   变成「这条该放哪」的无穷争论，且规则表也维护不动。
2. **可复现**。LLM 走 `temperature=0` + 固定候选集；规则表用 tuple 固定优先级，
   不用 dict 遍历（Python 3.7+ 虽然有序，但把顺序写在数据结构里更不容易被改坏）。
3. **可解释**。规则命中要把命中的关键词写进 reason；LLM 要把自己的理由带回来。
   用户看到「自然语言处理」时，得能查到为什么是它，以及能不能手工改。
4. **不覆盖人工**。`category_source='manual'` 的论文，重跑分类直接跳过——
   否则用户改完分类，下次重新解析又被机器改回去。
"""
from __future__ import annotations

import re

from ..db import execute, loads, query
from ..settings import OFFLINE_MODE
from . import llm

# key → 中文名。key 是库里的存储值，中文名只用于展示。
CATEGORY_LABELS: dict[str, str] = {
    "ai_ml": "人工智能与机器学习",
    "cv": "计算机视觉",
    "nlp": "自然语言处理",
    "systems": "系统与网络",
    "data": "数据与数据库",
    "hci": "人机交互与可视化",
    "other": "其他",
}
CATEGORIES: tuple[str, ...] = tuple(CATEGORY_LABELS)

# 固定优先级：同一篇论文命中多个类目时，按这里的顺序取第一个得分最高者。
# 顺序不是随手排的——「attention / transformer」既是 ai_ml 也是 nlp，
# 具体到论文语境更该归 nlp；「database index」不该被系统的 index 抢走，
# 所以 data 在 systems 之前。
#
# 每个关键词带权重 1–3：1 = 跨领域通用词（transformer、learning、gpu），
# 3 = 基本只在某一类里出现的专指词（object detection、machine translation）。
# 不加权会出典型的错判：ViT 的标题里 "transformers" 和 "image recognition"
# 各命中一次，等权时按 nlp 优先就归成「自然语言处理」；加权后专指词胜出。
_RULES: tuple[tuple[str, tuple[tuple[str, int], ...]], ...] = (
    ("nlp", (("machine translation", 3), ("neural machine translation", 3),
             ("language model", 3), ("large language", 3), ("llm", 3),
             ("bert", 3), ("gpt", 2), ("instruction tuning", 3),
             ("question answering", 3), ("text classification", 3),
             ("named entity", 3), ("word embedding", 3), ("tokeniz", 2),
             ("transformer", 1), ("attention", 1), ("prompt", 1))),
    ("cv", (("object detection", 3), ("image recognition", 3),
            ("image generation", 3), ("diffusion model", 3),
            ("point cloud", 3), ("super-resolution", 3), ("slam", 3),
            ("vision transformer", 3), ("semantic segmentation", 3),
            ("image", 2), ("vision", 3), ("visual", 2), ("detect", 2),
            ("segment", 2), ("video", 2), ("face", 2))),
    ("data", (("database", 3), ("query optim", 3), ("sql", 3),
              ("key-value store", 3), ("data management", 3),
              ("data warehouse", 3), ("index structure", 3),
              ("storage engine", 3), ("olap", 3), ("stream processing", 2),
              ("transaction", 2))),
    ("systems", (("distributed system", 3), ("compiler", 3),
                 ("operating system", 3), ("fault toleran", 3),
                 ("virtual machine", 3), ("network", 2), ("scheduling", 2),
                 ("cluster", 2), ("parallel", 2), ("memory management", 2),
                 ("consensus", 2), ("gpu", 1), ("container", 1))),
    ("hci", (("visualization", 3), ("user study", 3), ("hci", 3),
             ("interface design", 3), ("usability", 3), ("crowdsourc", 3),
             ("human-computer", 3), ("interaction", 2))),
    ("ai_ml", (("reinforcement", 2), ("gradient", 2), ("generalization", 2),
               ("fine-tun", 2), ("self-supervised", 2), ("learning", 1),
               ("neural", 1), ("training", 1), ("optimization", 1),
               ("benchmark", 1), ("representation", 1), ("loss function", 1))),
)

_WORD = re.compile(r"[a-z0-9\-]+")


def _norm(text: str) -> str:
    return " ".join(_WORD.findall((text or "").lower()))


def rule_classify(title: str, abstract: str = "",
                  sections: list[str] | None = None) -> dict:
    """关键词规则分类：标题命中权重 ×2，摘要/章节命中 ×1，再乘关键词自身权重。

    返回 `{category, source, confidence, reason}`，reason 里带命中的关键词，
    方便排查「为什么这篇没归到 nlp」。
    """
    t = _norm(title)
    body = _norm(" ".join([abstract or ""] + list(sections or [])))
    best_cat, best_score = "other", 0
    best_hits: list[str] = []
    for cat, words in _RULES:          # 固定顺序遍历，结果确定
        hits: list[str] = []
        score = 0
        for w, weight in words:
            if w in t:
                score += weight * 2
                hits.append(w)
            elif w in body:
                score += weight
                hits.append(w)
        # 严格大于才替换：并列时保留优先级更高的类目
        if score > best_score:
            best_cat, best_score, best_hits = cat, score, hits
    if best_score == 0:
        return {"category": "other", "source": "rule", "confidence": 0.2,
                "reason": "标题与摘要未命中任何类目关键词"}
    confidence = min(0.92, 0.4 + 0.06 * best_score)
    return {"category": best_cat, "source": "rule",
            "confidence": round(confidence, 2),
            "reason": "命中关键词：" + "、".join(best_hits[:5])}


_LLM_SYSTEM = (
    "你是学术论文分类助手。只能从下面 7 个类目中选一个，不要发明新类目：\n"
    + "\n".join(f"- {k}（{v}）" for k, v in CATEGORY_LABELS.items())
    + "\n判断依据是论文研究的对象与方法，不是发表刊物。"
)


def llm_classify(title: str, abstract: str = "",
                 sections: list[str] | None = None) -> dict | None:
    """LLM 分类；不可用或返回非法值返回 None，由调用方降级到规则。"""
    if OFFLINE_MODE or not llm.is_available():
        return None
    user = (f"标题：{title}\n摘要：{(abstract or '')[:800]}\n"
            f"章节：{'、'.join((sections or [])[:3])}")
    try:
        raw = llm.chat(
            [{"role": "system", "content": _LLM_SYSTEM},
             {"role": "user", "content": user}],
            temperature=0,          # 复现性：同一篇论文必须得到同一结果
            max_tokens=200,
            json_mode=True,
            retries=0,              # 失败就走规则，不让入库卡在分类上
        )
        obj = llm.parse_json(raw)
    except Exception:
        return None
    cat = str(obj.get("category") or "").strip()
    if cat not in CATEGORY_LABELS:
        return None
    try:
        conf = float(obj.get("confidence"))
    except (TypeError, ValueError):
        conf = 0.7
    return {"category": cat, "source": "llm",
            "confidence": round(min(max(conf, 0.0), 1.0), 2),
            "reason": str(obj.get("reason") or "LLM 判定")[:200]}


def classify_text(title: str, abstract: str = "",
                  sections: list[str] | None = None) -> dict:
    """LLM 优先、规则兜底。任何异常都不允许冒泡到入库流程。"""
    try:
        got = llm_classify(title, abstract, sections)
    except Exception:
        got = None
    if got:
        return got
    return rule_classify(title, abstract, sections)


def sections_of(chunks: list[dict] | None, limit: int = 3) -> list[str]:
    """从解析结果里取前 N 个章节标题（只取 heading，按出现顺序）。"""
    out: list[str] = []
    for c in chunks or []:
        if (c.get("kind") or "") != "heading":
            continue
        name = (c.get("section") or c.get("text") or "").strip()
        if name and name not in out:
            out.append(name)
        if len(out) >= limit:
            break
    return out


def apply_to_paper(user_id: str, paper_id: str, result: dict,
                   force: bool = False) -> bool:
    """把分类结果写回 papers；`category_source='manual'` 且非 force 时拒绝覆盖。

    返回是否真的写入，便于调用方统计「跳过几篇人工标注」。
    """
    if not force:
        rows = query("SELECT category_source FROM papers WHERE id=? AND user_id=?",
                     (paper_id, user_id))
        if rows and (rows[0]["category_source"] or "") == "manual":
            return False
    execute(
        "UPDATE papers SET category=?, category_source=?, "
        "category_confidence=? WHERE id=? AND user_id=?",
        (result["category"], result["source"],
         float(result.get("confidence") or 0), paper_id, user_id))
    return True


def set_manual(user_id: str, paper_id: str, category: str) -> bool:
    """用户手动改分类：source 固定 manual，后续重跑不覆盖。"""
    if category not in CATEGORY_LABELS:
        return False
    execute(
        "UPDATE papers SET category=?, category_source='manual', "
        "category_confidence=1.0 WHERE id=? AND user_id=?",
        (category, paper_id, user_id))
    return True


def classify_paper(user_id: str, paper_id: str, force: bool = False) -> dict | None:
    """按库内已有信息给单篇论文分类（回填脚本用）。"""
    rows = query("SELECT title, abstract, meta, category_source FROM papers "
                 "WHERE id=? AND user_id=?", (paper_id, user_id))
    if not rows:
        return None
    row = rows[0]
    meta = loads(row["meta"], {})
    sections = [t for t in (meta.get("toc") or [])[:3] if isinstance(t, str)]
    result = classify_text(row["title"] or "", row["abstract"] or "", sections)
    applied = apply_to_paper(user_id, paper_id, result, force=force)
    result["applied"] = applied
    return result
