"""入库自动分类：两级（学科 → 方向），单选；LLM 优先，规则兜底。

设计取舍：
1. **两级但二级可空**。一级（学科）必须给出，用来让文库能按领域筛；二级（方向）
   允许为空——跨方向研究（「扩散模型做分子生成」）硬塞进一格反而更错，留空比
   猜错好。候选集见 `services/taxonomy.py`，这里是唯一写规则的地方。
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
from .taxonomy import (CATEGORIES, CATEGORY_LABELS, DISCIPLINES, SUB_LABELS,
                       SUB_PARENT, normalize)

__all__ = [
    "CATEGORY_LABELS", "CATEGORIES", "SUB_LABELS", "rule_classify",
    "llm_classify", "classify_text", "sections_of", "apply_to_paper",
    "set_manual", "classify_paper",
]

# 固定优先级：同一篇论文命中多个方向时，按分数取最高；分数相同时取靠前的。
# 顺序不是随手排的——「attention / transformer」既是 ai_ml 也是 nlp，
# 具体到论文语境更该归 nlp；「database index」不该被系统的 index 抢走，
# 所以 data 在 systems 之前。
#
# 每个关键词带权重 1–3：1 = 跨领域通用词（transformer、learning、gpu），
# 3 = 基本只在某一类里出现的专指词（object detection、machine translation）。
# 不加权会出典型的错判：ViT 的标题里 "transformers" 和 "image recognition"
# 各命中一次，等权时按 nlp 优先就归成「自然语言处理」；加权后专指词胜出。
#
# 结构是 (一级, 二级, ((关键词, 权重), ...))。二级可以为空字符串——
# 表示这个规则只够判断学科，不足以判断方向。
_RULES: tuple[tuple[str, str, tuple[tuple[str, int], ...]], ...] = (
    # ---------------- 计算机科学 ----------------
    ("cs", "nlp", (("machine translation", 3), ("neural machine translation", 3),
                   ("language model", 3), ("large language", 3), ("llm", 3),
                   ("bert", 3), ("gpt", 2), ("instruction tuning", 3),
                   ("question answering", 3), ("text classification", 3),
                   ("named entity", 3), ("word embedding", 3), ("tokeniz", 2),
                   ("transformer", 1), ("attention", 1), ("prompt", 1))),
    ("cs", "cv", (("object detection", 3), ("image recognition", 3),
                  ("image generation", 3), ("diffusion model", 3),
                  ("point cloud", 3), ("super-resolution", 3), ("slam", 3),
                  ("vision transformer", 3), ("semantic segmentation", 3),
                  ("image", 2), ("vision", 3), ("visual", 2), ("detect", 2),
                  ("segment", 2), ("video", 2), ("face", 2))),
    ("cs", "security", (("vulnerability", 3), ("side channel", 3),
                        ("malware", 3), ("differential privacy", 3),
                        ("adversarial attack", 3), ("cryptograph", 3),
                        ("intrusion detection", 3), ("fuzzing", 3))),
    ("cs", "data", (("database", 3), ("query optim", 3), ("sql", 3),
                    ("key-value store", 3), ("data management", 3),
                    ("data warehouse", 3), ("index structure", 3),
                    ("storage engine", 3), ("olap", 3), ("stream processing", 2),
                    ("transaction", 2))),
    ("cs", "systems", (("distributed system", 3), ("compiler", 3),
                       ("operating system", 3), ("fault toleran", 3),
                       ("virtual machine", 3), ("network", 2), ("scheduling", 2),
                       ("cluster", 2), ("parallel", 2), ("memory management", 2),
                       ("consensus", 2), ("gpu", 1), ("container", 1))),
    ("cs", "se", (("software engineering", 3), ("code generation", 3),
                  ("unit test", 3), ("refactor", 3), ("program repair", 3),
                  ("static analysis", 2), ("type system", 2))),
    ("cs", "hci", (("visualization", 3), ("user study", 3), ("hci", 3),
                   ("interface design", 3), ("usability", 3), ("crowdsourc", 3),
                   ("human-computer", 3), ("interaction", 2))),
    ("cs", "ai_ml", (("reinforcement", 2), ("gradient", 2), ("generalization", 2),
                     ("fine-tun", 2), ("self-supervised", 2), ("learning", 1),
                     ("neural", 1), ("training", 1), ("optimization", 1),
                     ("benchmark", 1), ("representation", 1), ("loss function", 1))),
    # ---------------- 数学 ----------------
    ("math", "probability", (("stochastic process", 3), ("martingale", 3),
                             ("central limit", 3), ("bayesian inference", 2),
                             ("probability distribution", 3), ("random variable", 3),
                             ("statistical inference", 3))),
    ("math", "analysis", (("partial differential equation", 3), ("pde", 2),
                          ("functional analysis", 3), ("manifold", 3),
                          ("hilbert space", 3), ("topology", 3), ("harmonic", 2),
                          ("convergence rate", 2))),
    ("math", "algebra", (("algebraic geometry", 3), ("number theory", 3),
                         ("group theory", 3), ("commutative ring", 3),
                         ("representation theory", 2), ("galois", 3))),
    ("math", "optimization", (("convex optimization", 3), ("linear programming", 3),
                              ("duality", 2), ("subgradient", 3),
                              ("lagrangian", 2), ("optimal transport", 3))),
    ("math", "numerical", (("finite element", 3), ("numerical scheme", 3),
                           ("discretization", 3), ("spectral method", 3),
                           ("monte carlo method", 2), ("stability analysis", 2))),
    ("math", "logic", (("model theory", 3), ("proof theory", 3),
                       ("set theory", 3), ("computability", 3), ("type theory", 3))),
    # 兜底数学规则：纯数学论文的标题常常只有「A proof of …」「… theorem」，
    # 不含任何分支专指词。权重给 1–2，保证它抢不走带专指词的其他学科论文
    # （那些论文的命中分数在 4 以上），但足以把「Riemann hypothesis」从
    # 「其他」里捞回来——改造前这类论文全部落在「其他」。
    ("math", "", (("riemann", 3), ("conjecture", 2), ("lemma", 2),
                  ("theorem", 1), ("proof", 1), ("prime number", 2),
                  ("mathematical", 2), ("combinatorial", 2))),
    # ---------------- 物理与天文 ----------------
    ("physics", "quantum_info", (("quantum computing", 3), ("qubit", 3),
                                 ("entanglement", 3), ("quantum gate", 3),
                                 ("quantum error correction", 3),
                                 ("quantum algorithm", 3))),
    ("physics", "condensed", (("condensed matter", 3), ("superconduct", 3),
                              ("band structure", 3), ("fermi surface", 3),
                              ("topological insulator", 3), ("phonon", 3),
                              ("spintronic", 3))),
    ("physics", "hep", (("particle physics", 3), ("standard model", 3),
                        ("higgs", 3), ("quantum chromodynamics", 3),
                        ("lattice qcd", 3), ("collider", 3), ("neutrino", 3))),
    ("physics", "astro", (("astrophysics", 3), ("cosmolog", 3), ("galaxy", 3),
                          ("black hole", 3), ("gravitational wave", 3),
                          ("dark matter", 3), ("exoplanet", 3))),
    ("physics", "amo", (("optics", 3), ("photonic", 3), ("laser", 3),
                        ("atomic physics", 3), ("spectroscopy", 3),
                        ("cold atom", 3))),
    ("physics", "plasma", (("plasma", 3), ("magnetohydrodynamic", 3),
                           ("turbulence", 2), ("fluid dynamics", 3))),
    # ---------------- 化学与材料 ----------------
    ("chemistry", "materials", (("materials science", 3), ("perovskite", 3),
                                ("nanomaterial", 3), ("thin film", 3),
                                ("crystal structure", 2), ("alloy", 3),
                                ("battery", 3), ("catalyst", 2))),
    ("chemistry", "organic", (("organic synthesis", 3), ("catalytic reaction", 3),
                              ("ligand", 2), ("stereoselective", 3),
                              ("organometallic", 3))),
    ("chemistry", "physical_chem", (("thermodynamic", 3), ("kinetics", 3),
                                    ("electrochem", 3), ("spectra", 2),
                                    ("molecular dynamics", 2))),
    ("chemistry", "polymer", (("polymer", 3), ("hydrogel", 3),
                              ("soft matter", 3), ("macromolecule", 3))),
    ("chemistry", "inorganic", (("inorganic", 3), ("coordination compound", 3),
                                ("zeolite", 3), ("metal-organic framework", 3))),
    # ---------------- 生命科学 ----------------
    ("biology", "genetics", (("genome", 3), ("gene expression", 3),
                             ("crispr", 3), ("transcriptom", 3),
                             ("epigenetic", 3), ("sequencing", 2),
                             ("single-cell", 2))),
    ("biology", "neuro", (("neuroscience", 3), ("neuron", 3), ("synap", 3),
                          ("cortex", 3), ("eeg", 3), ("fmri", 3),
                          ("brain", 2))),
    ("biology", "mol_cell", (("cell biology", 3), ("protein structure", 3),
                             ("signaling pathway", 3), ("apoptosis", 3),
                             ("membrane protein", 3), ("ribosome", 3))),
    ("biology", "ecology", (("ecolog", 3), ("biodiversity", 3),
                            ("evolutionary", 3), ("phylogen", 3),
                            ("population dynamics", 3))),
    ("biology", "micro_immuno", (("microbiome", 3), ("bacteri", 2),
                                 ("immune", 3), ("antibody", 3), ("virus", 2),
                                 ("pathogen", 3))),
    # ---------------- 医学 ----------------
    ("medicine", "clinical", (("clinical trial", 3), ("patient cohort", 3),
                              ("randomized controlled", 3), ("diagnosis", 2),
                              ("prognosis", 3), ("surgery", 3))),
    ("medicine", "imaging", (("medical imaging", 3), ("mri", 3), ("ct scan", 3),
                             ("radiolog", 3), ("ultrasound", 3),
                             ("histopathology", 3))),
    ("medicine", "public_health", (("public health", 3), ("epidemiolog", 3),
                                   ("vaccination", 3), ("incidence rate", 3),
                                   ("health policy", 3))),
    ("medicine", "bioinfo", (("bioinformatic", 3), ("proteomic", 3),
                             ("metabolom", 3), ("variant calling", 3),
                             ("gene ontology", 2))),
    ("medicine", "pharma", (("pharmacokinetic", 3), ("drug delivery", 3),
                            ("clinical pharmacolog", 3), ("dosage", 2),
                            ("therapeutic target", 2))),
    # ---------------- 地球与环境 ----------------
    ("earth", "atmosphere", (("climate model", 3), ("atmospheric", 3),
                             ("precipitation", 3), ("greenhouse gas", 3),
                             ("monsoon", 3))),
    ("earth", "geology", (("geophysic", 3), ("seismic", 3), ("tectonic", 3),
                          ("mineral", 2), ("sediment", 3))),
    ("earth", "ocean", (("ocean", 3), ("sea surface", 3), ("marine", 2),
                        ("estuar", 3))),
    ("earth", "environment", (("environmental", 2), ("pollution", 3),
                              ("carbon emission", 3), ("ecosystem service", 3),
                              ("water quality", 3))),
    ("earth", "geoinfo", (("remote sensing", 3), ("gis", 3), ("landsat", 3),
                          ("satellite imagery", 3), ("spatial analysis", 2))),
    # ---------------- 工程 ----------------
    ("engineering", "mechanical", (("mechanical", 2), ("fatigue", 3),
                                   ("tribolog", 3), ("machining", 3),
                                   ("additive manufacturing", 3))),
    ("engineering", "electrical", (("power grid", 3), ("semiconductor device", 3),
                                   ("circuit design", 3), ("antenna", 3),
                                   ("power electronic", 3))),
    ("engineering", "energy", (("renewable energy", 3), ("wind turbine", 3),
                               ("solar cell", 3), ("combustion", 3),
                               ("energy storage", 2))),
    ("engineering", "civil", (("structural health", 3), ("concrete", 3),
                              ("earthquake engineering", 3), ("bridge", 2),
                              ("geotechnical", 3))),
    ("engineering", "aerospace", (("aerodynamic", 3), ("flight control", 3),
                                  ("satellite", 2), ("rocket", 3),
                                  ("aeroelastic", 3))),
    ("engineering", "automation", (("control system", 3), ("pid", 3),
                                   ("state estimation", 2), ("robot", 2),
                                   ("model predictive control", 3))),
    # ---------------- 经济与管理 ----------------
    ("economics", "finance", (("asset pricing", 3), ("portfolio", 3),
                              ("volatility", 3), ("stock return", 3),
                              ("credit risk", 3))),
    ("economics", "macro", (("monetary policy", 3), ("inflation", 3),
                            ("business cycle", 3), ("fiscal", 3),
                            ("economic growth", 3))),
    ("economics", "micro", (("game theory", 3), ("mechanism design", 3),
                            ("consumer preference", 3), ("auction", 3),
                            ("market equilibrium", 3))),
    ("economics", "operations", (("supply chain", 3), ("inventory", 3),
                                 ("queueing", 3), ("scheduling problem", 2),
                                 ("revenue management", 3))),
    ("economics", "management", (("organizational", 3), ("firm performance", 3),
                                 ("innovation management", 3),
                                 ("human resource", 3))),
    # ---------------- 人文与社会科学 ----------------
    ("social", "philosophy", (("epistemolog", 3), ("ontology", 3),
                              ("phenomenolog", 3), ("ethics", 3),
                              ("philosophy of", 3))),
    ("social", "history", (("historiograph", 3), ("archaeolog", 3),
                           ("archival", 3), ("dynasty", 3))),
    ("social", "literature", (("linguistic", 3), ("narrative", 3),
                              ("literary", 3), ("corpus linguistic", 3))),
    ("social", "sociology", (("sociolog", 3), ("political science", 3),
                             ("survey experiment", 3), ("inequality", 2),
                             ("governance", 3))),
    ("social", "education", (("education", 2), ("pedagog", 3),
                             ("learning outcome", 3), ("psycholog", 3),
                             ("cognitive load", 3))),
    ("social", "law", (("legal", 3), ("jurisprudence", 3), ("statutory", 3),
                       ("judicial", 3))),
    # ---------------- 交叉学科 ----------------
    ("interdisciplinary", "complex", (("complex network", 3), ("scale-free", 3),
                                      ("self-organiz", 3), ("emergence", 2),
                                      ("agent-based model", 3))),
    ("interdisciplinary", "scicomp", (("scientific computing", 3),
                                      ("high performance computing", 3),
                                      ("parallel algorithm", 2),
                                      ("numerical simulation", 2))),
    ("interdisciplinary", "bioeng", (("biomedical engineering", 3),
                                     ("tissue engineering", 3),
                                     ("biosensor", 3), ("implant", 3))),
    ("interdisciplinary", "quantum_tech", (("quantum simulation", 3),
                                           ("quantum sensing", 3),
                                           ("quantum network", 3),
                                           ("quantum supremacy", 3))),
    ("interdisciplinary", "ai4science", (("machine learning potential", 3),
                                         ("neural network potential", 3),
                                         ("ai for science", 3),
                                         ("foundation model for", 3))),
)

_WORD = re.compile(r"[a-z0-9\-]+")


def _norm(text: str) -> str:
    return " ".join(_WORD.findall((text or "").lower()))


def rule_classify(title: str, abstract: str = "",
                  sections: list[str] | None = None) -> dict:
    """关键词规则分类：标题命中权重 ×2，摘要/章节命中 ×1，再乘关键词自身权重。

    返回 `{category, subcategory, source, confidence, reason}`，reason 里带命中
    的关键词，方便排查「为什么这篇没归到 nlp」。
    """
    t = _norm(title)
    body = _norm(" ".join([abstract or ""] + list(sections or [])))
    best: tuple[str, str] = ("other", "")
    best_score = 0
    best_hits: list[str] = []
    for cat, sub, words in _RULES:      # 固定顺序遍历，结果确定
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
            best, best_score, best_hits = (cat, sub), score, hits
    if best_score == 0:
        return {"category": "other", "subcategory": "", "source": "rule",
                "confidence": 0.2, "reason": "标题与摘要未命中任何学科关键词"}
    confidence = min(0.92, 0.4 + 0.06 * best_score)
    return {"category": best[0], "subcategory": best[1], "source": "rule",
            "confidence": round(confidence, 2),
            "reason": "命中关键词：" + "、".join(best_hits[:5])}


_LLM_SYSTEM = (
    "你是学术论文分类助手。先判断论文属于哪个一级学科，再从该学科的方向里选一个；"
    "方向可以留空，但不要发明新值。\n"
    "一级学科：\n"
    + "\n".join(f"- {k}（{v['label']}）" for k, v in DISCIPLINES.items())
    + "\n各学科的方向：\n"
    + "\n".join(
        f"- {k}：" + ("、".join(f"{s}={lb}" for s, lb in v["subs"].items())
                      or "（无）")
        for k, v in DISCIPLINES.items())
    + "\n判断依据是论文研究的对象与方法，不是发表刊物。"
    '输出 JSON：{"category":"一级key","subcategory":"方向key或空串",'
    '"confidence":0到1,"reason":"一句话依据"}'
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
            max_tokens=220,
            json_mode=True,
            retries=0,              # 失败就走规则，不让入库卡在分类上
        )
        obj = llm.parse_json(raw)
    except Exception:
        return None
    cat, sub = normalize(str(obj.get("category") or ""),
                         str(obj.get("subcategory") or ""))
    # normalize 会把非法值兜到 other；但 LLM 乱答时不该冒充「其他」，
    # 那样用户看到的是一个看起来很确定的错分类，不如走规则
    if cat == "other" and str(obj.get("category") or "").strip() not in ("other", ""):
        return None
    try:
        conf = float(obj.get("confidence"))
    except (TypeError, ValueError):
        conf = 0.7
    return {"category": cat, "subcategory": sub, "source": "llm",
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
    cat, sub = normalize(result.get("category"), result.get("subcategory"))
    execute(
        "UPDATE papers SET category=?, subcategory=?, category_source=?, "
        "category_confidence=? WHERE id=? AND user_id=?",
        (cat, sub, result["source"],
         float(result.get("confidence") or 0), paper_id, user_id))
    return True


def set_manual(user_id: str, paper_id: str, category: str,
               subcategory: str = "") -> bool:
    """用户手动改分类：source 固定 manual，后续重跑不覆盖。

    只给二级时自动补一级（`SUB_PARENT`）；一级非法才拒绝。
    """
    cat, sub = normalize(category, subcategory)
    if cat == "other" and (category or "").strip() not in ("other", ""):
        return False
    execute(
        "UPDATE papers SET category=?, subcategory=?, category_source='manual', "
        "category_confidence=1.0 WHERE id=? AND user_id=?",
        (cat, sub, paper_id, user_id))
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
