"""学术写作 Copilot：无幻觉论文框架、Mermaid/TikZ 架构图、CSV→图表+Figure Caption。"""
from __future__ import annotations

import csv
import io
import math
import re
from typing import Any

from . import llm
from .store import chunks_of, hybrid_search, list_papers, paper_meta


OUTLINE_SYSTEM = """你是资深学术写作导师。输出可直接使用的论文框架：
- 结构：Abstract / Introduction / Related Work / Method / Experiments / Discussion / Conclusion
- 每个小节给出 2-4 条写作要点（bullet），Method 需给出可执行的技术路线
- 只能引用"可用文献"中的论文，禁止虚构参考文献；引用格式 [Author, Year]
- References 仅列可用文献真实条目，不得新增"""


def outline(user_id: str, idea: str, paper_ids: list[str] | None = None,
            language: str = "zh") -> dict:
    papers = [p for p in list_papers(user_id)
              if not paper_ids or p["id"] in paper_ids]
    evidence = (hybrid_search(user_id, idea, [p["id"] for p in papers], top_k=6)
                if papers else [])
    refs = []
    for p in papers[:12]:
        year = p.get("year") or ""
        first_author = (p.get("authors") or ["Unknown"])[0].split()[-1] if p.get("authors") else "Unknown"
        refs.append(f"{first_author}, {year}. {p.get('title')}. "
                    f"{p.get('venue') or ('arXiv:' + p['arxiv_id'] if p.get('arxiv_id') else '')}")
    if not llm.is_available():
        return _offline_outline(idea, papers, refs)
    prompt = f"""研究想法 / Idea：{idea}

可用文献（只能引用这些）：
{chr(10).join('- ' + r for r in refs) if refs else '（库中暂无文献，References 留空并注明待补充）'}

可参考的证据片段：
{llm.format_evidence([{**e, 'sid': f'S{i+1}', 'paper_title': (paper_meta(user_id, e['paper_id']) or {}).get('title', '')} for i, e in enumerate(evidence)]) if evidence else '（无）'}

输出 Markdown 论文框架：先给一段 120 字以内的 Abstract 草稿，再按小节展开；
每个小节下用 bullet 给写作要点；最后给 References（仅真实可用文献）。"""
    try:
        text = llm.chat([{"role": "system", "content": OUTLINE_SYSTEM},
                         {"role": "user", "content": prompt}], max_tokens=2200)
        mode = "llm"
    except Exception as exc:
        return {**_offline_outline(idea, papers, refs), "notice": str(exc)}
    text, dropped = _strip_fake_refs(text, refs)
    return {"markdown": text, "references": refs, "mode": mode,
            "dropped_references": dropped, "evidence": evidence[:3]}


def _strip_fake_refs(markdown: str, valid: list[str]) -> tuple[str, int]:
    """删除 References 段中不在可用文献列表内的条目，防止编造引用。"""
    if "## References" not in markdown and "参考文献" not in markdown:
        return markdown, 0
    head, sep, tail = re.split(r"(##\s*(?:References|参考文献))", markdown, maxsplit=1, flags=re.I) if False else (markdown, "", "")
    idx = re.search(r"\n#+\s*(References|参考文献)\s*\n", markdown, re.I)
    if not idx:
        return markdown, 0
    body = markdown[idx.end():]
    lines = [l for l in body.split("\n") if l.strip()]
    kept, dropped = [], 0
    for line in lines:
        if line.strip().startswith(("-", "*", "[")) or re.match(r"^\[\d+\]", line.strip()):
            if any(_ref_match(line, v) for v in valid) or not valid:
                kept.append(line)
            else:
                dropped += 1
        else:
            kept.append(line)
    return markdown[:idx.end()] + "\n" + "\n".join(kept), dropped


def _ref_match(line: str, ref: str) -> bool:
    title = ref.split(". ", 1)[-1]
    return title[:40].lower() in line.lower() or line.lower() in ref.lower()


def _offline_outline(idea: str, papers: list[dict], refs: list[str]) -> dict:
    titles = "\n".join(f"- {p.get('title')}（{p.get('year') or 'n.d.'}）" for p in papers[:8])
    md = f"""# 论文框架草稿（离线模板）

## 摘要（Abstract）
本文围绕「{idea}」展开，基于库内 {len(papers)} 篇相关工作，提出…（待补充方法与结果）。

## 1. Introduction
- 研究背景与痛点：说明为什么「{idea}」值得解决
- 现有方法缺口：结合 Related Work 指出现有方案的局限
- 本文贡献：列出 2-3 条可验证的贡献点

## 2. Related Work
- 梳理库内工作：
{titles or '- 暂无可用文献'}
- 明确指出本文与上述工作的差异

## 3. Method
- 问题形式化定义
- 模型/系统总体架构（可配合 Mermaid 图）
- 关键模块与训练/推理流程

## 4. Experiments
- 数据集与评价指标
- Baselines 与消融实验设计
- 预期结果与误差分析

## 5. Discussion / Limitations

## 6. Conclusion

## References
{chr(10).join('- ' + r for r in refs) if refs else '- （库中暂无文献，需补充真实引用）'}
"""
    return {"markdown": md, "references": refs, "mode": "offline",
            "dropped_references": 0, "evidence": []}


DIAGRAM_SYSTEM = "你是学术图表工程师，只输出代码，不输出解释。"


DIAGRAM_PROMPTS = {
    "mermaid": ("画 Mermaid flowchart（TD 方向），包含输入、检索、模型、评估四个层次，"
                "节点文字简短，只输出代码块。"),
    "tikz": ("画 LaTeX TikZ 架构图（可直接编译），使用 node + arrows 表示数据流，"
             "风格简洁学术，只输出 tikz 代码块。"),
    "graphviz": ("画 Graphviz DOT 有向图（digraph，rankdir=LR，5-7 个节点），"
                 "节点标签表示处理阶段，只输出 dot 代码块。"),
    "matplotlib": ("写一段可直接运行的 Python matplotlib 脚本，绘制横向流程图："
                   "用 FancyBboxPatch 画圆角节点、annotate 画箭头，"
                   "保存为 pipeline.png，只输出 Python 代码块。"),
}


def _template(idea: str, kind: str) -> str:
    if kind == "tikz":
        return _tikz_template(idea)
    if kind == "graphviz":
        return _dot_template(idea)
    if kind == "matplotlib":
        return _matplotlib_template(idea)
    return _mermaid_template(idea)


def diagram(idea: str, kind: str = "mermaid") -> dict:
    kind = kind if kind in DIAGRAM_PROMPTS else "mermaid"
    if not llm.is_available():
        return {"code": _template(idea, kind), "mode": "offline", "kind": kind}
    prompt = f"为研究方案「{idea}」{DIAGRAM_PROMPTS[kind]}"
    try:
        code = llm.chat([{"role": "system", "content": DIAGRAM_SYSTEM},
                         {"role": "user", "content": prompt}], max_tokens=900)
        code = re.sub(r"^```[a-zA-Z]*\n|```$", "", code.strip())
        return {"code": code, "mode": "llm", "kind": kind}
    except Exception as exc:
        return {"code": _template(idea, kind), "mode": f"fallback:{exc}", "kind": kind}


def _mermaid_template(idea: str) -> str:
    safe = idea.replace('"', "'")[:40]
    return f"""flowchart TD
    A[输入: 研究问题/文献库] --> B[PDF 解析与去重]
    B --> C[混合检索 BM25 + Dense]
    C --> D[RAG 证据与溯源]
    D --> E[方法设计: {safe}]
    E --> F[实验与评估]
    F --> G[论文撰写与图表]"""


def _tikz_template(idea: str) -> str:
    return r"""\begin{tikzpicture}[node distance=1.4cm,
  box/.style={draw,rounded corners,align=center,minimum width=3cm,minimum height=0.9cm}]
  \node[box] (a) {Research Problem};
  \node[box,right=of a] (b) {Retrieval (BM25+Dense)};
  \node[box,right=of b] (c) {Evidence \& Grounding};
  \node[box,below=of c] (d) {Method Design};
  \node[box,left=of d] (e) {Experiments};
  \draw[->] (a)--(b); \draw[->] (b)--(c);
  \draw[->] (c)--(d); \draw[->] (d)--(e);
\end{tikzpicture}"""


def _dot_template(idea: str) -> str:
    safe = idea.replace('"', "'").replace("\n", " ")[:40]
    return f"""digraph ResearchPipeline {{
  rankdir=LR;
  graph [bgcolor="white", pad="0.3"];
  node [shape=box, style="rounded,filled", fillcolor="#eef2ff",
        color="#6366f1", fontname="Helvetica", fontsize=11];
  edge [color="#94a3b8", arrowsize=0.8];

  P [label="Research Problem"];
  R [label="Retrieval\\n(BM25 + Dense)"];
  G [label="Evidence &\\nGrounding"];
  M [label="Method:\\n{safe}"];
  E [label="Experiments &\\nEvaluation"];

  P -> R -> G -> M -> E;
}}"""


def _matplotlib_template(idea: str) -> str:
    safe = idea.replace('"', '\\"').replace("\n", " ")[:60]
    return f'''"""研究流程图（离线模板，可直接运行）：python this_script.py -> pipeline.png"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

steps = [
    "Research Problem",
    "Retrieval\\n(BM25 + Dense)",
    "Evidence &\\nGrounding",
    "Method Design",
    "Experiments &\\nEvaluation",
]

fig, ax = plt.subplots(figsize=(11, 2.8))
ax.set_xlim(0, 11)
ax.set_ylim(0, 2.8)
ax.axis("off")

w, h, gap = 1.82, 0.95, 0.24
for i, text in enumerate(steps):
    x = 0.2 + i * (w + gap)
    ax.add_patch(FancyBboxPatch(
        (x, 0.9), w, h, boxstyle="round,pad=0.03",
        linewidth=1.4, edgecolor="#6366f1", facecolor="#eef2ff"))
    ax.text(x + w / 2, 0.9 + h / 2, text, ha="center", va="center", fontsize=9)
    if i:
        ax.annotate("", xy=(x - 0.01, 1.37), xytext=(x - gap + 0.01, 1.37),
                    arrowprops=dict(arrowstyle="->", color="#94a3b8"))

ax.set_title("Research Pipeline: {safe}", fontsize=11)
plt.tight_layout()
plt.savefig("pipeline.png", dpi=200, bbox_inches="tight")
print("saved pipeline.png")
'''


# --------------------------------------------------------------------------
# CSV → 图表
# --------------------------------------------------------------------------
def csv_to_chart(data: bytes, filename: str = "data.csv",
                 target: str = "echarts") -> dict:
    """把 CSV 转成图表。target: echarts（默认）/ tikz / mermaid。

    echarts 返回可直接渲染的 option；tikz 与 mermaid 额外返回 code 源码，
    便于直接粘贴到论文（LaTeX）或 Markdown 中，避免只能截图。
    """
    target = (target or "echarts").lower()
    if target not in ("echarts", "tikz", "mermaid"):
        target = "echarts"
    text = data.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if r and any(str(c).strip() for c in r)]
    if len(rows) < 2:
        raise ValueError("CSV 至少需要表头 + 1 行数据")
    header, body = rows[0], rows[1:]
    cols = [h.strip() or f"col{i}" for i, h in enumerate(header)]
    numeric = _numeric_columns(body, len(cols))
    table = {"columns": cols[:12], "rows": body[:200]}

    if len(numeric) >= 3 and len(body) <= 12:
        chart_type = "radar"
    elif numeric and _looks_like_time(body, numeric[0]):
        chart_type = "line"
    else:
        chart_type = "bar"

    option, chart_type = _echarts_option(cols, body, numeric, chart_type)
    summary = _describe(cols, body, numeric)
    caption = _caption(cols, body, numeric, chart_type)
    if llm.is_available():
        try:
            caption = llm.chat([
                {"role": "system", "content": "你是学术图表编辑，写一句话 Figure Caption，简洁客观。"},
                {"role": "user", "content": f"数据摘要：{summary}\n图表类型：{chart_type}。"
                                            f"输出一句英文 Figure Caption（不超过 35 词）。"}],
                max_tokens=120).strip()
        except Exception:
            pass
    result = {"chart": option, "type": chart_type, "table": table,
              "caption": caption, "summary": summary, "filename": filename,
              "target": target, "code": ""}
    if target == "tikz":
        result["code"] = _tikz_chart(filename, cols, body, numeric, chart_type)
    elif target == "mermaid":
        result["code"] = _mermaid_chart(filename, cols, body, numeric, chart_type)
    return result


def _numeric_columns(body: list[list[str]], n: int) -> list[int]:
    out = []
    for i in range(n):
        vals = [r[i] for r in body if len(r) > i and r[i].strip()]
        if not vals:
            continue
        ok = 0
        for v in vals:
            try:
                float(v.replace(",", "").replace("%", ""))
                ok += 1
            except ValueError:
                pass
        if ok >= max(2, len(vals) * 0.7):
            out.append(i)
    return out


def _looks_like_time(body: list[list[str]], col: int) -> bool:
    vals = [r[col] for r in body[:5] if len(r) > col]
    return any(re.search(r"(19|20)\d{2}|Q[1-4]|epoch|step|month|year", v, re.I)
               for v in vals)


def _echarts_option(cols, body, numeric, chart_type) -> tuple[dict, str]:
    label_col = next((i for i in range(len(cols)) if i not in numeric), 0)
    labels = [r[label_col] if len(r) > label_col else f"row{i+1}"
              for i, r in enumerate(body)]
    palette = ["#6366f1", "#22d3ee", "#f59e0b", "#f472b6", "#34d399", "#a78bfa"]

    def num(row, idx):
        try:
            return float(str(row[idx]).replace(",", "").replace("%", ""))
        except (ValueError, IndexError):
            return 0.0

    if chart_type == "radar":
        indicators = [{"name": cols[i], "max": max(
            [num(r, i) for r in body] + [1]) * 1.1} for i in numeric[:8]]
        return {
            "radar": {"indicator": indicators},
            "series": [{
                "type": "radar", "areaStyle": {"opacity": 0.15},
                "data": [{"name": labels[j], "value": [num(r, i) for i in numeric[:8]]}
                         for j, r in enumerate(body[:8])],
            }],
            "legend": {"show": True}, "color": palette,
        }, "radar"

    series = [{
        "name": cols[i], "type": "line" if chart_type == "line" else "bar",
        "smooth": chart_type == "line", "data": [num(r, i) for r in body],
        **({"areaStyle": {"opacity": 0.15}} if chart_type == "line" else
           {"itemStyle": {"borderRadius": [4, 4, 0, 0]}}),
    } for i in numeric[:6]]
    return {
        "tooltip": {"trigger": "axis"},
        "legend": {"show": len(series) > 1},
        "grid": {"left": 40, "right": 20, "top": 40, "bottom": 50},
        "xAxis": {"type": "category", "data": labels, "axisLabel": {"rotate": 30}},
        "yAxis": {"type": "value"},
        "series": series, "color": palette,
    }, chart_type


def _chart_series(cols, body, numeric) -> tuple[list[str], list[dict]]:
    """提取分类标签与各数值列，供 TikZ / Mermaid 复用。"""
    label_col = next((i for i in range(len(cols)) if i not in numeric), 0)
    labels = []
    for j, row in enumerate(body):
        val = row[label_col] if len(row) > label_col else ""
        labels.append(str(val).strip() or f"row{j + 1}")

    def num(row, idx):
        try:
            return float(str(row[idx]).replace(",", "").replace("%", ""))
        except (ValueError, IndexError):
            return 0.0

    series = [{"name": cols[i], "values": [num(r, i) for r in body]}
              for i in numeric[:6]]
    return labels, series


_TEX_SPECIAL = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
    "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def _tex_escape(text: str) -> str:
    return "".join(_TEX_SPECIAL.get(ch, ch) for ch in str(text))


def _tikz_label(label: str) -> str:
    """symbolic x coords 用逗号分隔，标签里的逗号/换行必须清掉。"""
    return _tex_escape(str(label).replace(",", " ").replace("\n", " ").strip())


def _tikz_chart(filename: str, cols, body, numeric, chart_type) -> str:
    """生成可直接编译的 pgfplots 源码（radar 退化为分组柱状图）。"""
    labels, series = _chart_series(cols, body, numeric)
    name = filename.rsplit(".", 1)[0] if filename else "data"
    kind = "line" if chart_type == "line" else "bar"
    lines = ["% 需在导言区加载：\\usepackage{pgfplots}\\pgfplotsset{compat=1.18}"]
    if chart_type == "radar":
        lines.append("% 雷达图在 pgfplots 中无原生支持，这里用分组柱状图表达各指标")
    lines += [
        "\\begin{tikzpicture}",
        "\\begin{axis}[",
        f"  width=12cm, height=7cm, {'ybar,' if kind == 'bar' else ''}",
        "  xlabel={类别}, ylabel={数值},",
        f"  symbolic x coords={{{','.join(_tikz_label(x) for x in labels)}}},",
        "  xtick=data,",
        "  x tick label style={rotate=25, anchor=east, font=\\small},",
        *(["  ymin=0,"] if kind == "bar" else []),
        "  legend style={at={(0.5,-0.28)}, anchor=north, legend columns=-1},",
        "  enlarge x limits=0.08,",
        f"  title={{{_tex_escape(name)}}},",
        "]",
    ]
    for s in series:
        coords = " ".join(f"({_tikz_label(lb)},{v:.6g})"
                          for lb, v in zip(labels, s["values"]))
        lines.append(f"\\addplot coordinates {{{coords}}};")
        lines.append(f"\\addlegendentry{{{_tex_escape(s['name'])}}}")
    lines += ["\\end{axis}", "\\end{tikzpicture}"]
    return "\n".join(lines)


def _mermaid_chart(filename: str, cols, body, numeric, chart_type) -> str:
    """生成 Mermaid xychart-beta 源码（bar / line，radar 退化为 bar）。"""
    labels, series = _chart_series(cols, body, numeric)
    max_rows = 24
    labels = labels[:max_rows]
    series = [{"name": s["name"], "values": s["values"][:max_rows]} for s in series[:3]]
    values = [v for s in series for v in s["values"]] or [0.0]
    top, bottom = max(values), min(values)
    top = top if top > bottom else bottom + 1
    name = (filename or "data").replace('"', "'")
    xlabels = ", ".join('"' + str(x).replace('"', "'").replace(",", " ")
                        .replace("[", " ").replace("]", " ") + '"' for x in labels)
    mark = "line" if chart_type == "line" else "bar"
    lines = [
        "xychart-beta",
        f'    title "{name}"',
        f"    x-axis [{xlabels}]",
        f'    y-axis "数值" {bottom:g} --> {top:g}',
    ]
    for s in series:
        lines.append(f"    {mark} [{', '.join(f'{v:g}' for v in s['values'])}]")
    if len(series) > 1:
        lines.append("% 多系列：xychart-beta 按声明顺序叠加绘制（"
                     + " / ".join(str(s["name"]) for s in series) + "）")
    return "\n".join(lines)


def _describe(cols, body, numeric) -> str:
    if not numeric:
        return f"共 {len(body)} 行、{len(cols)} 列，未检测到数值列"
    parts = [f"共 {len(body)} 行、{len(cols)} 列，数值列 {len(numeric)} 个"]
    for i in numeric[:3]:
        vals = [float(str(r[i]).replace(",", "").replace("%", "")) for r in body
                if len(r) > i and _is_num(r[i])]
        if vals:
            parts.append(f"{cols[i]} 范围 {min(vals):.4g}–{max(vals):.4g}，均值 {sum(vals)/len(vals):.4g}")
    return "；".join(parts)


def _is_num(v: str) -> bool:
    try:
        float(str(v).replace(",", "").replace("%", ""))
        return True
    except ValueError:
        return False


def _caption(cols, body, numeric, chart_type) -> str:
    if not numeric:
        return "Table 1. Summary of the provided dataset."
    col = cols[numeric[0]]
    vals = [float(str(r[numeric[0]]).replace(",", "").replace("%", ""))
            for r in body if len(r) > numeric[0] and _is_num(r[numeric[0]])]
    trend = "increase" if vals and vals[-1] >= vals[0] else "decrease"
    kind = {"line": "trend", "bar": "comparison", "radar": "multi-dimensional profile"}[chart_type]
    return (f"Figure 1. {kind.capitalize()} of {col} across {len(body)} samples, "
            f"showing an overall {trend} (range {min(vals):.4g}–{max(vals):.4g})."
            if vals else "Figure 1. Overview of the dataset.")
