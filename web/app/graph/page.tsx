"use client";
import { apiBase } from "../../lib/apiBase";
import { useEffect, useMemo, useRef, useState } from "react";
import { Empty, ErrorState, Skeleton } from "../../components/State";

type Node = {
  id: string; title?: string; label?: string; year?: number | null;
  authors?: string[]; pagerank: number; in_degree: number; out_degree?: number;
  role: string; size: number; num_pages?: number; arxiv_id?: string;
};
type Link = { source: string; target: string; title?: string; kind?: string };
type FutureItem = {
  paper_id: string; paper_title: string; year?: number | null; page: number;
  text: string; status: string; resolved_by?: { id: string; title: string } | null;
};

const W = 1080; // 首帧未测量时的兜底画布尺寸
const H = 620;

export default function GraphPage() {
  const [nodes, setNodes] = useState<Node[]>([]);
  const [links, setLinks] = useState<Link[]>([]);
  const [stats, setStats] = useState<any>(null);
  const [future, setFuture] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [hover, setHover] = useState<string | null>(null);
  const [hoverLink, setHoverLink] = useState<Link | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [hidden, setHidden] = useState<Record<string, boolean>>({});
  const [query, setQuery] = useState("");
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });
  // 文库选取：图谱支持只看选中的论文（后端 /api/graph 接受 paper_ids）
  const [pickerOpen, setPickerOpen] = useState(false);
  const [library, setLibrary] = useState<any[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [activeIds, setActiveIds] = useState<string[]>([]);
  const [pickerQuery, setPickerQuery] = useState("");
  const [pickerLoading, setPickerLoading] = useState(false);
  const [survey, setSurvey] = useState<any>(null);
  const [surveyLoading, setSurveyLoading] = useState(false);
  const [surveyErr, setSurveyErr] = useState<string | null>(null);
  const [showSurvey, setShowSurvey] = useState(false);
  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);
  // 画布实际尺寸：让 viewBox 与容器同尺寸，1 单位 = 1 CSS 像素，
  // 避免等比缩放把节点和文字整体缩小（1440 宽下节点看起来过小）
  const wrapRef = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const measure = () => {
      const r = el.getBoundingClientRect();
      setBox(prev => (Math.abs(prev.w - r.width) < 2 && Math.abs(prev.h - r.height) < 2)
        ? prev : { w: r.width, h: r.height });
    };
    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [loading, nodes.length]);
  const VW = Math.max(320, Math.round(box.w) || W);
  const VH = Math.max(240, Math.round(box.h) || H);

  async function load(ids: string[] = activeIds) {
    setLoading(true); setErr(null);
    const qs = ids.length ? `?paper_ids=${encodeURIComponent(ids.join(","))}` : "";
    try {
      const g = await fetch(`${apiBase()}/api/graph${qs}`).then(r => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      });
      setNodes(g.nodes || []); setLinks(g.links || []); setStats(g.stats);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
    // 前沿 Idea 计算较慢，独立加载，不阻塞图谱主体
    fetch(`${apiBase()}/api/future${qs}`)
      .then(r => r.ok ? r.json() : null)
      .then(data => setFuture(Array.isArray(data?.items) ? data : null))
      .catch(() => setFuture(null));
  }

  useEffect(() => { load(); }, []);

  async function openPicker() {
    setPickerOpen(true); setPickerLoading(true);
    setPicked(activeIds); setPickerQuery("");
    try {
      const r = await fetch(`${apiBase()}/api/papers?limit=100`).then(x => {
        if (!x.ok) throw new Error(`HTTP ${x.status}`);
        return x.json();
      });
      setLibrary(Array.isArray(r.papers) ? r.papers : []);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setPickerLoading(false);
    }
  }

  async function confirmPicker() {
    setPickerOpen(false);
    setActiveIds(picked);
    setSelected(null);
    await load(picked);
  }

  async function genSurvey() {
    setShowSurvey(true); setSurveyLoading(true); setSurveyErr(null);
    try {
      const r = await fetch(`${apiBase()}/api/survey`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ topic: query.trim() || undefined }),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      setSurvey(await r.json());
    } catch (e) {
      setSurveyErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSurveyLoading(false);
    }
  }

  const positions = useMemo(() => layoutForce(nodes, links, VW, VH), [nodes, links, VW, VH]);
  const byId = useMemo(() => Object.fromEntries(nodes.map(n => [n.id, n])), [nodes]);

  const visible = (n: Node) => !hidden[n.role];
  const visNodes = nodes.filter(visible);
  const visLinks = links.filter(l => {
    const a = byId[l.source]; const b = byId[l.target];
    return a && b && visible(a) && visible(b);
  });

  const neighbors = useMemo(() => {
    const map: Record<string, Set<string>> = {};
    for (const l of links) {
      (map[l.source] ||= new Set()).add(l.target);
      (map[l.target] ||= new Set()).add(l.source);
    }
    return map;
  }, [links]);

  const active = hover || selected;
  const isDim = (id: string) =>
    !!active && id !== active && !(neighbors[active]?.has(id));
  const labelVisible = (n: Node) =>
    !!active
      ? (n.id === active || neighbors[active]?.has(n.id) || queryMatch(n))
      : n.pagerank >= prCut(nodes) || queryMatch(n);
  function queryMatch(n: Node) {
    const q = query.trim().toLowerCase();
    return !!q && ((n.title || n.label || "").toLowerCase().includes(q));
  }

  const zoom = (factor: number, cx = VW / 2, cy = VH / 2) => {
    setView(v => {
      const k = Math.max(0.5, Math.min(3, v.k * factor));
      const ratio = k / v.k;
      return { k, x: cx - (cx - v.x) * ratio, y: cy - (cy - v.y) * ratio };
    });
  };

  // 标签错行：按 x 排序后奇偶两行交替，减少密集区域的文字互相压盖
  const labelRow: Record<string, number> = {};
  [...visNodes].filter(labelVisible)
    .sort((a, b) => (positions[a.id]?.x ?? 0) - (positions[b.id]?.x ?? 0))
    .forEach((n, i) => { labelRow[n.id] = i % 2; });

  const onWheel = (e: React.WheelEvent<SVGSVGElement>) => {
    e.preventDefault();
    const rect = e.currentTarget.getBoundingClientRect();
    const cx = ((e.clientX - rect.left) / rect.width) * VW;
    const cy = ((e.clientY - rect.top) / rect.height) * VH;
    zoom(e.deltaY < 0 ? 1.12 : 1 / 1.12, cx, cy);
  };

  // 用 Pointer Events，鼠标 / 触屏 / 触控笔统一走同一套拖拽逻辑
  const startDrag = (e: React.PointerEvent<SVGSVGElement>) => {
    e.currentTarget.setPointerCapture?.(e.pointerId);
    drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
  };
  const onDrag = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!drag.current) return;
    const scale = W / e.currentTarget.getBoundingClientRect().width;
    setView(v => ({ ...v,
      x: drag.current!.vx + (e.clientX - drag.current!.x) * scale,
      y: drag.current!.vy + (e.clientY - drag.current!.y) * scale }));
  };
  const endDrag = () => { drag.current = null; };

  const sel = selected ? byId[selected] : null;

  return (
    <div className="graph-page">
      <section className="card graph-card">
        <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
          <h2 style={{ margin: 0 }}>🕸 局部引用图谱</h2>
          <div className="row" style={{ gap: 6 }}>
            <input type="text" placeholder="搜索论文标题…" value={query}
              onChange={e => setQuery(e.target.value)} style={{ width: 190 }} />
            <button className="btn" type="button" onClick={() => void openPicker()}>
              📚 从文库选取{activeIds.length ? `（${activeIds.length}）` : ""}
            </button>
            {activeIds.length > 0 && (
              <button className="btn ghost" type="button" onClick={() => { setActiveIds([]); setPicked([]); load([]); }}>
                清除选择
              </button>
            )}
            <button className="btn ghost" disabled={surveyLoading} onClick={genSurvey}>📝 领域综述</button>
            <button className="btn ghost" onClick={() => zoom(1.2)}>＋</button>
            <button className="btn ghost" onClick={() => zoom(1 / 1.2)}>－</button>
            <button className="btn ghost" onClick={() => setView({ k: 1, x: 0, y: 0 })}>重置</button>
          </div>
        </div>

        {stats && (
          <div className="row" style={{ gap: 8, flexWrap: "wrap", marginTop: 10 }}>
            <span className="chip">节点 {stats.papers}</span>
            <span className="chip">边 {stats.edges}</span>
            <span className="chip ok" style={{ cursor: "pointer", opacity: hidden.bedrock ? 0.4 : 1 }}
              onClick={() => setHidden(h => ({ ...h, bedrock: !h.bedrock }))}>
              基石论文 {stats.bedrock}
            </span>
            <span className="chip warn" style={{ cursor: "pointer", opacity: hidden.frontier ? 0.4 : 1 }}
              onClick={() => setHidden(h => ({ ...h, frontier: !h.frontier }))}>
              前沿论文 {stats.frontier}
            </span>
            <span className="chip" style={{ cursor: "pointer", opacity: hidden.normal ? 0.4 : 1 }}
              onClick={() => setHidden(h => ({ ...h, normal: !h.normal }))}>
              普通 {stats.papers - stats.bedrock - stats.frontier}
            </span>
            <span className="chip">匹配率 {stats.refs_total ? ((stats.matched / stats.refs_total) * 100).toFixed(0) + "%" : "-"}</span>
          </div>
        )}

        {loading ? (
          <div style={{ marginTop: 16 }}>
            <div className="sk-label">正在构建引用图谱…</div>
            <Skeleton rows={7} />
          </div>
        ) : err ? (
          <div style={{ marginTop: 12 }}>
            <ErrorState title="图谱载入失败" message={err} onRetry={load} />
          </div>
        ) : nodes.length === 0 ? (
          <Empty icon="🕸" title="图谱还是空的"
            desc="上传论文后，系统会自动从参考文献构建引用关系、计算 PageRank 并识别前沿 Idea。"
            action={<a className="btn ghost" href="/">前往文库</a>} />
        ) : (
        <>
        <div className="graph-fill">
        <div className="graph-scroll" ref={wrapRef}>
        <svg width="100%" viewBox={`0 0 ${VW} ${VH}`}
          style={{ marginTop: 12, border: "1px solid var(--line)", borderRadius: 10,
            background: "#fcfcfd", cursor: drag.current ? "grabbing" : "grab", touchAction: "none" }}
          onWheel={onWheel} onPointerDown={startDrag} onPointerMove={onDrag}
          onPointerUp={endDrag} onPointerLeave={endDrag} onPointerCancel={endDrag}
          onClick={() => setSelected(null)}>
          <defs>
            <marker id="arrow" markerWidth="8" markerHeight="8" refX="8" refY="4" orient="auto">
              <path d="M0,0 L8,4 L0,8" fill="#cbd5e1" />
            </marker>
            <marker id="arrow-hi" markerWidth="9" markerHeight="9" refX="9" refY="4.5" orient="auto">
              <path d="M0,0 L9,4.5 L0,9" fill="#f59e0b" />
            </marker>
          </defs>

          <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
            {visLinks.map((l, i) => {
              const a = positions[l.source]; const b = positions[l.target];
              if (!a || !b) return null;
              const hi = !!active && (l.source === active || l.target === active);
              const isVersion = l.kind === "version";
              return (
                <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y}
                  stroke={hi ? "#f59e0b" : isVersion ? "#a78bfa" : "#cbd5e1"}
                  strokeWidth={hi ? 2 : isVersion ? 1.8 : 1}
                  strokeDasharray={isVersion ? "6 4" : undefined}
                  opacity={active && !hi ? 0.25 : 1}
                  markerEnd={hi ? "url(#arrow-hi)" : "url(#arrow)"}
                  onMouseEnter={() => setHoverLink(l)} onMouseLeave={() => setHoverLink(null)}
                  style={{ cursor: "pointer" }} />
              );
            })}

            {visNodes.map(n => {
              const p = positions[n.id];
              if (!p) return null;
              const color = n.role === "bedrock" ? "#f59e0b"
                : n.role === "frontier" ? "#10b981" : "#e89076";
              const r = Math.max(6, Math.min(19, n.size * 0.36));
              const dim = isDim(n.id);
              return (
                <g key={n.id} opacity={dim ? 0.25 : 1}
                  style={{ cursor: "pointer" }}
                  onMouseEnter={() => setHover(n.id)} onMouseLeave={() => setHover(null)}
                  onClick={(e) => { e.stopPropagation(); setSelected(n.id); }}>
                  <circle cx={p.x} cy={p.y} r={r + 9} fill="transparent" />
                  {selected === n.id && (
                    <circle cx={p.x} cy={p.y} r={r + 5} fill="none" stroke={color} strokeWidth={2} />
                  )}
                  <circle cx={p.x} cy={p.y} r={r} fill={color} fillOpacity={0.35}
                    stroke={color} strokeWidth={1.5} />
                  {(hover === n.id || selected === n.id || queryMatch(n)) && (
                    <circle cx={p.x} cy={p.y} r={r} fill={color} fillOpacity={0.85} />
                  )}
                  {labelVisible(n) && (
                    <text x={p.x + r + 4} y={p.y + (labelRow[n.id] === 1 ? -r - 5 : r + 12)}
                      fontSize={11.5}
                      fill={queryMatch(n) ? "#b45309" : "#334155"}
                      fontWeight={n.role === "bedrock" ? 600 : 400}
                      style={{ pointerEvents: "none" }}>
                      {(n.label || n.title || "").slice(0, 14)}{n.year ? ` · ${n.year}` : ""}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        </svg>
        </div>

        <div className="row" style={{ justifyContent: "space-between", marginTop: 6, flexWrap: "wrap" }}>
          <div style={{ fontSize: 12, color: "var(--ink-3)" }}>
            ● 金=基石（PageRank 高/被引多）　● 绿=前沿（年份新/入度低）　● 蓝=普通
            　·虚线紫=版本关联　·滚轮缩放 / 拖动平移
          </div>
          {hoverLink && (
            <div className="chip" style={{ fontSize: 12 }}>
              {hoverLink.kind === "version" ? "版本关联" : "引用"}：
              {(byId[hoverLink.source]?.label || "").slice(0, 18)} → {(byId[hoverLink.target]?.label || "").slice(0, 18)}
              {hoverLink.title ? `（${hoverLink.title.slice(0, 26)}）` : ""}
            </div>
          )}
        </div>
        </div>

        {sel && (
          <div className="card graph-detail" style={{ background: "#f8fafc" }}>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <h3 style={{ margin: 0, fontSize: 15 }}>{sel.title}</h3>
              <button className="btn ghost" onClick={() => setSelected(null)}>关闭</button>
            </div>
            <div style={{ fontSize: 12, color: "var(--ink-3)", marginTop: 6 }}>
              {(sel.authors || []).slice(0, 6).join(", ")} · {sel.year || "n.d."} · {sel.arxiv_id || ""} · {sel.num_pages || "?"} 页
            <br />
              角色 <strong>{sel.role}</strong>　PageRank <strong>{sel.pagerank}</strong>
              　被引 <strong>{sel.in_degree}</strong>　引用 <strong>{sel.out_degree ?? 0}</strong>
            </div>
            <div className="row" style={{ marginTop: 10, gap: 8 }}>
              <a className="btn ghost" href={`/reader?id=${sel.id}`}>📖 打开阅读器</a>
              <a className="btn ghost" href={`/reader?id=${sel.id}&page=1`}>📄 第 1 页</a>
            </div>
          </div>
        )}

        </>
        )}

        {showSurvey && (
          <div className="card" style={{
            position: "absolute", right: 16, top: 64, width: 620,
            maxWidth: "calc(100% - 32px)", maxHeight: "calc(100% - 80px)",
            overflow: "auto", zIndex: 7, margin: 0, background: "#fff",
            boxShadow: "var(--shadow-md)",
          }}>
            <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0, fontSize: 16 }}>📝 领域综述</h3>
              <div className="row" style={{ gap: 6, alignItems: "center" }}>
                {survey && (
                  <span className="chip">
                    {survey.mode === "llm" ? "在线生成" : "离线抽取式"}
                  </span>
                )}
                <button className="btn ghost" onClick={() => setShowSurvey(false)}>关闭</button>
              </div>
            </div>
            {surveyLoading ? (
              <div style={{ marginTop: 12 }}>
                <div className="sk-label">正在基于引用图谱与库内元数据生成综述…</div>
                <Skeleton rows={6} />
              </div>
            ) : surveyErr ? (
              <div style={{ marginTop: 12 }}>
                <ErrorState title="综述生成失败" message={surveyErr} onRetry={genSurvey} />
              </div>
            ) : survey ? (
              <>
                <pre style={{ background: "#f8fafc", padding: 14, borderRadius: 10,
                  overflow: "auto", whiteSpace: "pre-wrap", fontSize: 13,
                  lineHeight: 1.7, marginTop: 12 }}>
{survey.markdown}
                </pre>
                <div style={{ fontSize: 12, color: "var(--ink-3)", marginTop: 6 }}>
                  数据范围：{survey.stats?.papers ?? 0} 篇 · 引用边 {survey.stats?.edges ?? 0}
                  　开放问题 {survey.stats?.open_questions ?? 0}
                  {survey.dropped_citations
                    ? ` · 已剔除无效引用 ${survey.dropped_citations} 处` : ""}
                </div>
              </>
            ) : null}
          </div>
        )}
      </section>

      <div className="graph-bottom">
        {nodes.length > 0 && (
          <section className="card graph-list-card">
            <div style={{ fontSize: 13, color: "var(--ink-3)", marginBottom: 6 }}>
              论文列表（按 PageRank 排序，点击即选中节点）
            </div>
            <div className="graph-list" style={{ border: "1px solid var(--line)", borderRadius: 8 }}>
              {nodes.filter(visible).map((n, idx) => (
                <div key={n.id}
                  onClick={() => { setSelected(n.id); setHover(n.id); }}
                  style={{ padding: "7px 10px", fontSize: 13, cursor: "pointer",
                    borderBottom: "1px solid var(--line)",
                    background: selected === n.id ? "#fef3c7" : "transparent",
                    display: "flex", gap: 8, alignItems: "center" }}>
                  <span style={{ color: "var(--ink-3)", width: 22, flex: "0 0 auto" }}>{idx + 1}</span>
                  <span style={{ width: 8, height: 8, borderRadius: "50%", flex: "0 0 auto",
                    background: n.role === "bedrock" ? "#f59e0b"
                      : n.role === "frontier" ? "#10b981" : "#e89076" }} />
                  <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {n.label || n.title}
                  </span>
                  <span style={{ color: "var(--ink-3)", fontSize: 12 }}>
                    {n.year || ""} · PR {n.pagerank}
                  </span>
                </div>
              ))}
            </div>
          </section>
        )}

      {future && (
        <section className="card graph-side">
          <h3 style={{ marginTop: 0 }}>🔮 前沿 Idea（{future.open_count}/{future.total} 未被解决）</h3>
          <div style={{ flex: 1, minHeight: 0, overflowY: "auto", marginTop: 8 }}>
            {future.items.map((it: FutureItem, i: number) => (
              <div key={i} style={{
                borderLeft: `3px solid ${it.status === "open" ? "#10b981" : "#cbd5e1"}`,
                padding: "6px 10px", margin: "6px 0", background: "#f8fafc", fontSize: 13 }}>
                <strong>[{it.status === "open" ? "OPEN" : "SOLVED"}]</strong> {it.text}
                <div style={{ color: "var(--ink-3)", fontSize: 12 }}>
                  — <a href={`/reader?id=${it.paper_id}&page=${it.page}`} style={{ color: "inherit" }}>
                    {it.paper_title}（第 {it.page} 页）
                  </a>
                  {it.status !== "open" && it.resolved_by
                    && `，已由 ${it.resolved_by.title.slice(0, 36)} 解决`}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
      </div>

      {pickerOpen && (
        <div role="dialog" aria-modal="true" aria-label="从文库选取论文"
          style={{ position: "fixed", inset: 0, zIndex: 80, background: "rgba(15,23,42,.55)",
            display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }}>
          <div className="card" style={{ width: "min(640px, 100%)", maxHeight: "82vh",
            display: "flex", flexDirection: "column", padding: 18 }}>
            <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>从文库选取论文</h3>
              <button className="btn ghost" type="button" aria-label="关闭"
                onClick={() => setPickerOpen(false)}>✕</button>
            </div>
            <p style={{ color: "var(--ink-3)", fontSize: 13, margin: "8px 0" }}>
              勾选要纳入图谱的论文，点「确认选取」后图谱会按所选论文重新构建。不选则使用整个文库。
            </p>
            <input type="text" placeholder="搜索论文标题…" value={pickerQuery}
              onChange={e => setPickerQuery(e.target.value)}
              aria-label="搜索文库论文" style={{ marginBottom: 8 }} />
            <div style={{ flex: 1, minHeight: 120, overflowY: "auto",
              border: "1px solid var(--line)", borderRadius: 8 }}>
              {pickerLoading ? <div className="sk-label" style={{ padding: 16 }}>正在载入文库…</div>
                : library.length === 0 ? <div style={{ padding: 16, fontSize: 13 }}>文库里还没有论文。</div>
                : library.filter(p => !pickerQuery.trim()
                    || (p.title || "").toLowerCase().includes(pickerQuery.trim().toLowerCase()))
                  .map(p => (
                    <label key={p.id} style={{ display: "flex", gap: 8, alignItems: "flex-start",
                      padding: "8px 10px", borderBottom: "1px solid var(--line)", cursor: "pointer" }}>
                      <input type="checkbox" checked={picked.includes(p.id)}
                        onChange={() => setPicked(ids => ids.includes(p.id)
                          ? ids.filter(x => x !== p.id) : [...ids, p.id])} />
                      <span style={{ flex: 1, fontSize: 13 }}>{p.title || "(未命名)"}</span>
                      <span className="chip">{p.category || "other"}</span>
                    </label>
                  ))}
            </div>
            <div className="row" style={{ justifyContent: "space-between", marginTop: 12, gap: 8 }}>
              <span style={{ fontSize: 12, color: "var(--ink-3)" }}>
                已选 {picked.length} 篇
                <button className="btn ghost" type="button" style={{ marginLeft: 8, padding: "2px 8px" }}
                  onClick={() => setPicked(library.map(p => p.id))}>全选</button>
                <button className="btn ghost" type="button" style={{ marginLeft: 4, padding: "2px 8px" }}
                  onClick={() => setPicked([])}>清空</button>
              </span>
              <span className="row" style={{ gap: 8 }}>
                <button className="btn ghost" type="button" onClick={() => setPickerOpen(false)}>取消</button>
                <button className="btn" type="button" onClick={() => void confirmPicker()}>
                  ✓ 确认选取
                </button>
              </span>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ---- 小型力导向布局（不引入 d3） ----
function seeded(i: number) {
  const x = Math.sin(i * 127.1 + 311.7) * 43758.5453;
  return x - Math.floor(x);
}

function prCut(nodes: Node[]) {
  if (!nodes.length) return 0;
  const arr = nodes.map(n => n.pagerank).sort((a, b) => b - a);
  return arr[Math.min(arr.length - 1, Math.floor(arr.length * 0.3))];
}

function layoutForce(nodes: Node[], links: Link[], W: number, H: number) {
  const n = Math.max(nodes.length, 1);
  const k = Math.sqrt((W * H) / n) * 1.15;
  const pos: Record<string, { x: number; y: number }> = {};
  nodes.forEach((nd, i) => {
    const ang = 2 * Math.PI * seeded(i);
    const rad = 0.28 * Math.min(W, H) * (0.55 + 0.45 * seeded(i + 100));
    pos[nd.id] = { x: W / 2 + Math.cos(ang) * rad * 1.5, y: H / 2 + Math.sin(ang) * rad };
  });

  // Fruchterman-Reingold：每轮重置位移 + 温度退火，避免速度累积把节点弹到边界
  let temp = W / 8;
  for (let iter = 0; iter < 240; iter++) {
    const disp: Record<string, { x: number; y: number }> = {};
    for (const nd of nodes) disp[nd.id] = { x: 0, y: 0 };

    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = pos[nodes[i].id], b = pos[nodes[j].id];
        let dx = a.x - b.x, dy = a.y - b.y;
        let dist = Math.sqrt(dx * dx + dy * dy);
        if (dist < 0.01) { dx = seeded(i + j) - 0.5; dy = seeded(i * 7 + j) - 0.5; dist = 0.01; }
        // 大节点（基石论文）互相排斥更强，减少堆叠
        const w = 0.8 + Math.min(0.8, (nodes[i].pagerank + nodes[j].pagerank) * 3);
        const rep = ((k * k) / dist) * w;
        const ux = dx / dist, uy = dy / dist;
        disp[nodes[i].id].x += ux * rep; disp[nodes[i].id].y += uy * rep;
        disp[nodes[j].id].x -= ux * rep; disp[nodes[j].id].y -= uy * rep;
      }
    }

    for (const l of links) {
      const a = pos[l.source], b = pos[l.target];
      if (!a || !b) continue;
      const dx = b.x - a.x, dy = b.y - a.y;
      const dist = Math.max(0.01, Math.sqrt(dx * dx + dy * dy));
      const att = (dist * dist) / k;
      const ux = dx / dist, uy = dy / dist;
      disp[l.source].x += ux * att; disp[l.source].y += uy * att;
      disp[l.target].x -= ux * att; disp[l.target].y -= uy * att;
    }

    for (const nd of nodes) {
      const p = pos[nd.id], d = disp[nd.id];
      p.x += (W / 2 - p.x) * 0.006;
      p.y += (H / 2 - p.y) * 0.006;
      const len = Math.max(0.01, Math.sqrt(d.x * d.x + d.y * d.y));
      const step = Math.min(len, temp);
      p.x += (d.x / len) * step;
      p.y += (d.y / len) * step;
      p.x = Math.max(50, Math.min(W - 50, p.x));
      p.y = Math.max(40, Math.min(H - 40, p.y));
    }
    temp = Math.max(0.6, temp * 0.965);
  }

  // 自适应铺满画布：横纵分别缩放，避免被容器高度限制导致整体缩在中间
  const vals = Object.values(pos);
  const x0 = Math.min(...vals.map(p => p.x)), x1 = Math.max(...vals.map(p => p.x));
  const y0 = Math.min(...vals.map(p => p.y)), y1 = Math.max(...vals.map(p => p.y));
  const spanX = Math.max(1, x1 - x0), spanY = Math.max(1, y1 - y0);
  const sx = Math.min(6, (W - 200) / spanX), sy = Math.min(6, (H - 110) / spanY);
  for (const p of vals) {
    p.x = W / 2 + (p.x - (x0 + x1) / 2) * sx;
    p.y = H / 2 + (p.y - (y0 + y1) / 2) * sy;
  }

  // 重叠消解：距离过近的节点对按半径推开
  const minGap = Math.min(140, Math.max(40, (W * H) / (n * 260)));
  for (let pass = 0; pass < 40; pass++) {
    let moved = false;
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = pos[nodes[i].id], b = pos[nodes[j].id];
        let dx = b.x - a.x, dy = b.y - a.y;
        let dist = Math.sqrt(dx * dx + dy * dy);
        if (dist < 0.01) { dx = seeded(i + j * 3) - 0.5; dy = seeded(i * 5 + j) - 0.5; dist = 0.01; }
        if (dist < minGap) {
          const push = (minGap - dist) / 2;
          const ux = dx / dist, uy = dy / dist;
          a.x = Math.max(50, Math.min(W - 50, a.x - ux * push));
          a.y = Math.max(40, Math.min(H - 40, a.y - uy * push));
          b.x = Math.max(50, Math.min(W - 50, b.x + ux * push));
          b.y = Math.max(40, Math.min(H - 40, b.y + uy * push));
          moved = true;
        }
      }
    }
    if (!moved) break;
  }

  return pos;
}
