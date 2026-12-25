"use client";
import { apiBase } from "../../lib/apiBase";
import { useEffect, useState } from "react";
import { ErrorState, SkeletonCard } from "../../components/State";
import { PaperCascadeSelect } from "../../components/PaperCascade";

type ChartData = {
  chart: any;
  type: string;
  caption: string;
  table: { columns: string[]; rows: string[][] };
  summary: string;
  filename: string;
  target?: string;
  code?: string;
};

// 轻量 SVG 图表渲染（零第三方依赖，支持 bar / line / radar）
function MiniChart({ data }: { data: ChartData }) {
  const W = 520, H = 300, pad = { l: 50, r: 20, t: 20, b: 50 };
  const opt = data.chart || {};

  if (data.type === "radar") {
    const indicators = opt.radar?.indicator || [];
    const series = opt.series?.[0]?.data || [];
    if (!indicators.length) return <div>无雷达图数据</div>;
    const cx = W / 2, cy = H / 2, R = 100;
    const N = indicators.length;
    const angle = (i: number) => (Math.PI * 2 * i) / N - Math.PI / 2;
    const maxVal = Math.max(...indicators.map((i: any) => i.max || 1), 1);
    const point = (i: number, v: number) => {
      const r = (Math.min(v, maxVal) / maxVal) * R;
      return [cx + r * Math.cos(angle(i)), cy + r * Math.sin(angle(i))];
    };
    // 三维透视雷达：把二维雷达面沿 y 轴抬升，并画出与底面的连接侧壁，
    // 形成可读的 3D 立体图（不引入 three.js，保持零依赖与 SSR 安全）。
    const DEPTH = 22;
    const lift = (pt: number[], d: number) => [pt[0], pt[1] - d];
    const ringPoints = (sc: number, d: number) =>
      indicators.map((_, i) => lift(point(i, maxVal * sc), d).join(",")).join(" ");
    const seriesPoints = (values: number[], d: number) =>
      (values || []).map((v: number, i: number) => lift(point(i, v), d).join(",")).join(" ");
    return (
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", maxHeight: 320 }}>
        <defs>
          <linearGradient id="radarFace" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#fff" stopOpacity="0.25" />
            <stop offset="100%" stopColor="#e89076" stopOpacity="0.45" />
          </linearGradient>
        </defs>
        {/* 底面网格（半透明，表现雷达的“地面”） */}
        {[0.25, 0.5, 0.75, 1].map((sc, k) => (
          <polygon key={`base-${k}`} points={ringPoints(sc, 0)}
            fill="none" stroke="#cbd5e1" strokeWidth={1} strokeDasharray="3 3" />
        ))}
        {indicators.map((_, i: number) => {
          const p = point(i, maxVal);
          return <line key={`base-axis-${i}`} x1={cx} y1={cy} x2={p[0]} y2={p[1]}
            stroke="#cbd5e1" strokeWidth={1} />;
        })}
        {/* 抬升后的顶面网格 */}
        {[0.25, 0.5, 0.75, 1].map((sc, k) => (
          <polygon key={`top-${k}`} points={ringPoints(sc, DEPTH)}
            fill="none" stroke="#e2e8f0" strokeWidth={1} />
        ))}
        {/* 立体侧壁：顶面→底面的四条垂线 + 半透明侧面 */}
        {indicators.map((_, i: number) => {
          const top = lift(point(i, maxVal), DEPTH), bottom = point(i, maxVal);
          const next = (i + 1) % indicators.length;
          const top2 = lift(point(next, maxVal), DEPTH), bottom2 = point(next, maxVal);
          return (
            <g key={`wall-${i}`}>
              <polygon points={`${top.join(",")} ${top2.join(",")} ${bottom2.join(",")} ${bottom.join(",")}`}
                fill="url(#radarFace)" stroke="#e2e8f0" strokeWidth={1} />
              <line x1={top[0]} y1={top[1]} x2={bottom[0]} y2={bottom[1]}
                stroke="#cbd5e1" strokeWidth={1} />
            </g>
          );
        })}
        {/* 数据面：抬升的顶面 + 半透明投影到底面 */}
        {series.map((s: any, k: number) => {
          const color = opt.color?.[k] || "#e89076";
          return (
            <g key={k}>
              <polygon points={seriesPoints(s.value || [], 0)} fill={color + "1f"}
                stroke={color} strokeOpacity={0.35} strokeWidth={1} />
              <polygon points={seriesPoints(s.value || [], DEPTH)} fill={color + "33"}
                stroke={color} strokeWidth={2} />
            </g>
          );
        })}
        {indicators.map((ind: any, i: number) => {
          const [x, y] = lift(point(i, maxVal * 1.25), DEPTH);
          return <text key={`label-${i}`} x={x} y={y} fontSize={10} fill="#64748b" textAnchor="middle"
            dominantBaseline="middle">{ind?.name || ""}</text>;
        })}
      </svg>
    );
  }

  // bar / line
  const labels = opt.xAxis?.data || [];
  const series = opt.series || [];
  const allVals = series.flatMap((s: any) => s.data || []);
  const maxV = Math.max(...allVals, 1);
  const minV = Math.min(...allVals, 0);
  const range = maxV - minV || 1;
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const bw = labels.length ? iw / labels.length : 0;
  const y = (v: number) => pad.t + ih - ((v - minV) / range) * ih;

  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", maxHeight: 320 }}>
      {[0, 0.25, 0.5, 0.75, 1].map((f, k) => {
        const yy = pad.t + ih - f * ih;
        const val = minV + f * range;
        return (
          <g key={k}>
            <line x1={pad.l} y1={yy} x2={W - pad.r} y2={yy} stroke="#e2e8f0" strokeWidth={1} />
            <text x={pad.l - 6} y={yy + 4} fontSize={9} fill="#94a3b8" textAnchor="end">
              {val.toFixed(1)}
            </text>
          </g>
        );
      })}
      {labels.map((lb: string, i: number) => (
        <text key={i} x={pad.l + i * bw + bw / 2} y={H - pad.b + 16} fontSize={9}
          fill="#94a3b8" textAnchor="middle" transform={`rotate(25 ${pad.l + i * bw + bw / 2} ${H - pad.b + 16})`}>
          {lb.length > 8 ? lb.slice(0, 7) + "…" : lb}
        </text>
      ))}
      {series.map((s: any, k: number) => {
        const color = opt.color?.[k] || "#e89076";
        const sw = Math.min(bw * 0.7, 24);
        if (s.type === "line") {
          const pts = (s.data || []).map((v: number, i: number) =>
            `${pad.l + i * bw + bw / 2},${y(v)}`).join(" ");
          return (
            <g key={k}>
              <polyline points={pts} fill="none" stroke={color} strokeWidth={2} />
              {(s.data || []).map((v: number, i: number) => (
                <circle key={i} cx={pad.l + i * bw + bw / 2} cy={y(v)} r={3} fill={color} />
              ))}
            </g>
          );
        }
        return (s.data || []).map((v: number, i: number) => {
          const x = pad.l + i * bw + (bw - sw) / 2;
          const yh = y(v);
          return <rect key={`${k}-${i}`} x={x} y={yh} width={sw} height={pad.t + ih - yh}
            fill={color} rx={3} />;
        });
      })}
    </svg>
  );
}


export default function CopilotPage() {
  const [idea, setIdea] = useState("基于稀疏检索与稠密重排的学术问答 RAG 系统");
  const [outline, setOutline] = useState<any>(null);
  const [diagram, setDiagram] = useState<any>(null);
  // 当前选中的生成工具（选项卡高亮跟随实际点击，不再固定第一个亮）
  const [activeTool, setActiveTool] = useState<"outline" | "mermaid" | "tikz" | "graphviz" | "matplotlib" | null>(null);
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [csvTarget, setCsvTarget] = useState("echarts");
  const [chart, setChart] = useState<ChartData | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  // 中→英学术翻译
  const [papers, setPapers] = useState<any[]>([]);
  const [paperId, setPaperId] = useState("");
  const [zhText, setZhText] = useState("");
  const [enResult, setEnResult] = useState<any>(null);
  const [transLoading, setTransLoading] = useState(false);
  const [loadNote, setLoadNote] = useState("");

  useEffect(() => {
    fetch(`${apiBase()}/api/papers?limit=100`)
      .then(r => r.json()).then(d => setPapers(d.papers || []))
      .catch(() => setPapers([]));
  }, []);

  // 选中论文即自动载入摘要，避免「选了论文但按钮仍灰」的困惑
  useEffect(() => {
    if (paperId) loadAbstract();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paperId]);

  async function loadAbstract() {
    if (!paperId) return;
    setErr(null);
    try {
      const r = await fetch(`${apiBase()}/api/papers/${paperId}`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const meta = await r.json();
      const abs = (meta.abstract || "").trim();
      if (!abs) { setErr("该论文未解析出摘要，请直接粘贴中文文本"); return; }
      setZhText(abs);
      setEnResult(null);
      setLoadNote(/[\u4e00-\u9fff]/.test(abs)
        ? "已载入中文摘要，可直接翻译"
        : "已载入英文原文摘要；中→英通常用于中文稿件，可直接在下方粘贴中文段落");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function translateToEn() {
    if (!zhText.trim()) return;
    setTransLoading(true); setErr(null);
    try {
      const r = await fetch(`${apiBase()}/api/translate`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ text: zhText, target: "en" }),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      setEnResult(await r.json());
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setEnResult(null);
    } finally {
      setTransLoading(false);
    }
  }

  async function run(endpoint: string, body: any) {
    setLoading(true); setErr(null);
    try {
      const r = await fetch(`${apiBase()}/api/copilot/${endpoint}`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}));
        throw new Error(`HTTP ${r.status}${detail?.detail ? ": " + detail.detail : ""}`);
      }
      return await r.json();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      return null;
    } finally {
      setLoading(false);
    }
  }

  async function runCsv() {
    if (!csvFile) { setErr("请先选择一个 CSV 文件"); return; }
    setLoading(true); setErr(null);
    try {
      const text = await csvFile.text();
      const result = await run("csv", { content: text, filename: csvFile.name, target: csvTarget });
      // 渲染期会访问 chart.table.rows.length / chart.table.columns.length，
      // 表格结构缺失就是整块渲染崩溃。这里补成安全形状再进 state。
      if (result) {
        setChart({
          ...result,
          table: {
            ...(result.table || {}),
            rows: Array.isArray(result.table?.rows) ? result.table.rows : [],
            columns: Array.isArray(result.table?.columns) ? result.table.columns : [],
          },
        });
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  // 提供一个内置示例 CSV，一键生成
  const sampleCsv = "model,accuracy,latency_ms,params_B\nA,0.88,12,1.5\nB,0.92,18,3.0\nC,0.95,30,7.0\nD,0.90,15,2.0\nE,0.93,22,4.0";

  function copyText(t?: string) {
    navigator.clipboard?.writeText(t || "");
  }

  function download(name: string, content: string) {
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  }

  const TOOLS: { key: "outline" | "mermaid" | "tikz" | "graphviz" | "matplotlib"; label: string }[] = [
    { key: "outline", label: "📄 生成论文框架" },
    { key: "mermaid", label: "🖼 Mermaid 架构图" },
    { key: "tikz", label: "📐 TikZ 架构图" },
    { key: "graphviz", label: "🔷 Graphviz (DOT)" },
    { key: "matplotlib", label: "🐍 Matplotlib 脚本" },
  ];

  return (
    <div className="grid">
      <section className="card">
        <h2 style={{ marginTop: 0 }}>✨ 写作 Copilot</h2>
        <label>研究 Idea / 方向</label>
        <input type="text" value={idea} onChange={(e) => setIdea(e.target.value)} style={{ marginTop: 6 }} />
        <div className="row" style={{ marginTop: 12, flexWrap: "wrap", gap: 8 }}>
          {TOOLS.map(t => (
            <button key={t.key}
              className={activeTool === t.key ? "btn" : "btn ghost"}
              disabled={loading}
              onClick={async () => {
                setActiveTool(t.key);
                if (t.key === "outline") setOutline(await run("outline", { idea }));
                else setDiagram(await run("diagram", { idea, kind: t.key }));
              }}>
              {t.label}
            </button>
          ))}
        </div>
        <div style={{ marginTop: 8, fontSize: 12, color: "var(--ink-3)", lineHeight: 1.6 }}>
          离线模式说明：当前部署未接入大模型密钥时，论文框架与架构图使用<b>系统内置模板</b>生成
          （标注「内置模板 · 离线可用」）——不依赖任何外部服务，所有访客打开都能用、结果一致；
          接入密钥后无需改代码，自动升级为「在线生成」。阅读器的中文翻译用的是内置离线翻译模型，同样人人可用。
        </div>
      </section>

      {err && (
        <div className="card">
          <ErrorState title="生成失败" message={err} />
        </div>
      )}

      {loading && <SkeletonCard rows={5} label="正在调用模型生成…" />}

      {outline && (
        <section className="card">
          <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
            <h3 style={{ margin: 0 }}>
              论文框架（{outline.mode === "llm" ? "在线生成" : "内置模板 · 离线可用"}）
            </h3>
            <div className="row" style={{ gap: 8 }}>
              <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 12 }}
                onClick={() => copyText(outline.markdown)}>复制 Markdown</button>
              <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 12 }}
                onClick={() => download("论文框架.md", outline.markdown || "")}>保存 .md</button>
            </div>
          </div>
          <pre style={{ background: "#f8fafc", padding: 14, borderRadius: 10,
            overflow: "auto", whiteSpace: "pre-wrap", fontSize: 13, lineHeight: 1.6 }}>
{outline.markdown}
          </pre>
          <div style={{ fontSize: 12, color: "var(--ink-3)", marginTop: 8 }}>
            可用参考文献 {outline.references?.length || 0} 条
            {outline.dropped_references ? `，剔除虚构引用 ${outline.dropped_references} 条` : ""}
            {typeof outline.notice === "string" && outline.notice
              ? ` · 注意：${outline.notice.slice(0, 80)}` : ""}
          </div>
        </section>
      )}

      {diagram && (
        <section className="card">
          <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
            <h3 style={{ margin: 0 }}>
              架构图（{diagram.mode === "llm" ? "在线生成" : "内置模板 · 离线可用"}
              {diagram.kind ? ` · ${diagram.kind}` : ""}）
            </h3>
            <div className="row" style={{ gap: 8 }}>
              <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 12 }}
                onClick={() => copyText(diagram.code)}>复制源码</button>
              <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 12 }}
                onClick={() => {
                  const ext = diagram.kind === "matplotlib" ? "py"
                    : diagram.kind === "graphviz" ? "dot"
                    : diagram.kind === "tikz" ? "tex" : "mmd";
                  download(`架构图.${ext}`, diagram.code || "");
                }}>
                {diagram.kind === "matplotlib" ? "保存 .py" : `保存 .${diagram.kind === "graphviz" ? "dot" : diagram.kind === "tikz" ? "tex" : "mmd"}`}
              </button>
            </div>
          </div>
          <pre style={{ background: "#0f172a", color: "#e2e8f0", padding: 14, borderRadius: 10,
            overflow: "auto", maxHeight: 400, fontSize: 12 }}>
{diagram.code}
          </pre>
          <div style={{ marginTop: 8, fontSize: 12, color: "var(--ink-3)" }}>
            {diagram.kind === "graphviz" ? (
              <>点「保存 .dot」后可执行 <code>dot -Tpng graph.dot -o graph.png</code>，或复制到 <a href="https://dreampuf.github.io/GraphvizOnline/" target="_blank" rel="noreferrer">Graphviz Online</a> 预览。</>
            ) : diagram.kind === "matplotlib" ? (
              <>点「保存 .py」下载脚本后执行 <code>python 架构图.py</code>，即输出 pipeline.png，无需联网。</>
            ) : diagram.kind === "tikz" ? (
              <>复制或保存 .tex 后在 LaTeX 编辑器编译（需 tikz 宏包）。</>
            ) : (
              <>可复制到 <a href="https://mermaid.live" target="_blank" rel="noreferrer">Mermaid Live</a> 预览。</>
            )}
          </div>
        </section>
      )}

      <section className="card">
        <h3 style={{ marginTop: 0 }}>🌐 学术英译（中 → 英）</h3>
        <div style={{ fontSize: 12, color: "var(--ink-3)" }}>
          公式、引用编号 [12]、URL 原样保留。该功能依赖在线大模型；未接入密钥时会明确提示
          （内置离线词库只做词语级对照，不会用机器直译冒充学术英文）。
        </div>
        <div style={{ marginTop: 10 }}>
          <PaperCascadeSelect papers={papers} value={paperId} onChange={setPaperId}
            placeholder="— 选论文 —" compact />
          <div className="row" style={{ gap: 8, justifyContent: "flex-end", marginTop: 8 }}>
            <span style={{ fontSize: 12, color: "var(--ink-3)" }}>按学科、方向挑选论文后载入摘要</span>
            <button className="btn ghost" disabled={!paperId || transLoading} onClick={loadAbstract}>
              {transLoading ? "载入中…" : "载入摘要"}
            </button>
          </div>
        </div>
        {loadNote && (
          <div style={{ fontSize: 12, color: "var(--ink-3)", marginTop: 6 }}>{loadNote}</div>
        )}
        <textarea rows={6} value={zhText} placeholder="粘贴中文摘要 / 段落…"
          onChange={(e) => setZhText(e.target.value)}
          style={{ width: "100%", marginTop: 8 }} />
        <div className="row" style={{ gap: 8, marginTop: 8, alignItems: "center" }}>
          <button className="btn" disabled={transLoading || !zhText.trim()} onClick={translateToEn}>
            {transLoading ? "翻译中…" : "翻译为学术英文"}
          </button>
          <button className="btn ghost" onClick={() => { setZhText(""); setEnResult(null); setLoadNote(""); }}>清空</button>
          <span style={{ fontSize: 12, color: "var(--ink-3)" }}>{zhText.length} 字符</span>
        </div>
        {enResult && (
          <div style={{ marginTop: 12, display: "grid", gap: 8 }}>
            {enResult.mode !== "llm" && (
              <div className="chip warn" style={{ whiteSpace: "normal", lineHeight: 1.5 }}>
                {enResult.notice || "当前未接入大模型（离线模式），未生成学术英文译文；所有访客环境一致，接入密钥后自动可用。"}
              </div>
            )}
            {enResult.text && (
              <pre style={{ background: "#f8fafc", padding: 14, borderRadius: 10,
                overflow: "auto", whiteSpace: "pre-wrap", fontSize: 13, lineHeight: 1.6 }}>
{enResult.text}
              </pre>
            )}
            <div style={{ fontSize: 12, color: "var(--ink-3)" }}>
              模式：{enResult.mode === "llm" ? "在线大模型" : enResult.mode}
            </div>
          </div>
        )}
      </section>

      <section className="card">
        <h3 style={{ marginTop: 0 }}>📊 CSV → 图表 + Figure Caption</h3>
        <div className="row grow" style={{ alignItems: "center", gap: 8 }}>
          <input type="file" accept=".csv,text/csv"
            onChange={(e) => setCsvFile(e.target.files?.[0] || null)}
            style={{ flex: 1 }} />
          <select value={csvTarget} onChange={(e) => setCsvTarget(e.target.value)}
            style={{ padding: 8, borderRadius: 6, border: "1px solid var(--line)" }}>
            <option value="echarts">ECharts 预览</option>
            <option value="tikz">TikZ（LaTeX）</option>
            <option value="mermaid">Mermaid</option>
          </select>
          <button className="btn ghost" disabled={loading || !csvFile} onClick={runCsv}>生成图表</button>
          <button className="btn ghost" disabled={loading}
            onClick={() => {
              const blob = new Blob([sampleCsv], { type: "text/csv" });
              const f = new File([blob], "sample_models.csv", { type: "text/csv" });
              setCsvFile(f);
            }}>
            载入示例数据
          </button>
        </div>
        {csvFile && (
          <div style={{ marginTop: 6, fontSize: 12, color: "var(--ink-3)" }}>
            已选择：{csvFile.name}（{(csvFile.size / 1024).toFixed(1)} KB）
          </div>
        )}

        {chart && (
          <div style={{ marginTop: 16, display: "grid", gap: 12 }}>
            <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
              <span className="chip">图表类型：{chart.type} · 数据 {chart.table.rows.length} 行 × {chart.table.columns.length} 列</span>
              <span style={{ fontSize: 12, color: "var(--ink-3)" }}>{chart.summary}</span>
            </div>
            <div style={{ background: "#fff", border: "1px solid var(--line)", borderRadius: 10, padding: 12 }}>
              <MiniChart data={chart} />
            </div>
            <div style={{ background: "#f8fafc", padding: 10, borderRadius: 8, fontSize: 13, fontStyle: "italic" }}>
              📝 {chart.caption}
            </div>
            {chart.code && (
              <div style={{ background: "#fff", border: "1px solid var(--line)", borderRadius: 10, padding: 10 }}>
                <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontSize: 12, color: "var(--ink-3)" }}>
                    {chart.target === "tikz"
                      ? "LaTeX / TikZ 源码（\\usepackage{pgfplots} 后可直接编译）"
                      : "Mermaid 源码（可直接粘贴到 Markdown）"}
                  </span>
                  <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 11 }}
                    onClick={() => { navigator.clipboard?.writeText(chart.code || ""); }}>
                    复制源码
                  </button>
                </div>
                <pre style={{ margin: "8px 0 0", background: "#f8fafc", padding: 10,
                  borderRadius: 8, fontSize: 12, maxHeight: 320, overflow: "auto" }}>
{chart.code}
                </pre>
              </div>
            )}
            <details>
              <summary style={{ cursor: "pointer", fontSize: 12, color: "var(--ink-3)" }}>查看原始数据</summary>
              <pre style={{ fontSize: 11, maxHeight: 200, overflow: "auto" }}>
{JSON.stringify(chart.table, null, 2)}
              </pre>
            </details>
          </div>
        )}
      </section>
    </div>
  );
}
