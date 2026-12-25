"use client";
import { apiBase } from "../../lib/apiBase";
import { apiFetch, errorMessage } from "../../lib/http";
import ConfirmDanger from "../../components/ConfirmDanger";
import { useEffect, useState } from "react";
import { Empty, ErrorState, Skeleton } from "../../components/State";
import { renderMdLite } from "../../lib/mdLite";

type Event = { type: string; [k: string]: any };

type RunSummary = {
  id: string; kind: string; task: string; paper_ids?: string[];
  status: string; created_at: string; finished_at: string; duration_ms: number | null;
};

type RunDetail = RunSummary & { final_text?: string; trace?: any[]; payload?: any };

const SAMPLES = [
  "帮我对比 Attention 与 Transformer 中 self-attention 和 cross-attention 的区别",
  "从 Attention Is All You Need 里抽取 Future Work 并判断哪些已被后续论文解决",
  "列出库中引用最多的 5 篇核心论文，并给出它们的 PageRank",
  "基于库中文献写一份关于 RAG 抗幻觉策略的论文框架",
];

export default function AgentPage() {
  const [tab, setTab] = useState<"run" | "history">("run");
  const [task, setTask] = useState(SAMPLES[0]);
  const [events, setEvents] = useState<Event[]>([]);
  const [running, setRunning] = useState(false);
  const [offline, setOffline] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  // 最终结论双语：后端产出中文原文，点按钮再生成英文译文并列显示
  const [conclEn, setConclEn] = useState<string[]>([]);
  const [conclShowEn, setConclShowEn] = useState(false);
  const [conclLoading, setConclLoading] = useState(false);
  const [conclNotice, setConclNotice] = useState<string | null>(null);

  async function run() {
    setRunning(true); setEvents([]); setErr(null);
    setConclEn([]); setConclShowEn(false); setConclLoading(false); setConclNotice(null);
    try {
      const resp = await fetch(`${apiBase()}/api/agent/run`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ task }),
      });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let finished = false;
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx: number;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          const m = chunk.match(/^data:\s*(.*)$/m);
          if (m) {
            try {
              const ev = JSON.parse(m[1]);
              setEvents(prev => [...prev, ev]);
              if (ev.type === "start") setOffline(ev.offline);
              if (ev.type === "final") finished = true;
            } catch { /* ignore malformed */ }
          }
        }
        // 后端已给出最终结论时主动收流，避免连接保持打开、按钮一直显示「执行中」
        if (finished) {
          try { await reader.cancel(); } catch { /* ignore */ }
          break;
        }
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally { setRunning(false); }
  }

  const finalAnswer = events.find(e => e.type === "final")?.answer || "";
  const tokens = events.filter(e => e.type === "token").map(e => e.text).join("");
  const lastPlan = events.find(e => e.type === "plan")?.steps || [];
  const planTitle = events.find(e => e.type === "plan");
  const specialist = events.find(e => e.type === "plan")?.specialist
    || events.find(e => e.type === "start")?.specialist;

  const conclParas = (tokens || finalAnswer || "").split(/\n{2,}/).filter((p: string) => p.trim());

  async function toggleConclEn() {
    if (conclShowEn) { setConclShowEn(false); return; }
    if (conclEn.length) { setConclShowEn(true); return; }
    if (!conclParas.length) { setConclShowEn(true); return; }
    setConclLoading(true); setConclNotice(null);
    try {
      const res = await Promise.all(conclParas.map(async (p) => {
        try {
          const r = await fetch(`${apiBase()}/api/translate`, {
            method: "POST", headers: { "content-type": "application/json" },
            body: JSON.stringify({ mode: "text", text: p, target: "en" }),
          });
          if (!r.ok) return { text: "", notice: `HTTP ${r.status}` };
          const j = await r.json();
          return { text: j.text || j.translation || "", notice: j.notice || "" };
        } catch (e: any) { return { text: "", notice: String(e?.message || e) }; }
      }));
      const texts = res.map((x) => x.text);
      const notice = res.find((x) => x.notice)?.notice || "";
      setConclEn(texts);
      // 全部段落都没拿到译文时给出原因，而不是显示空白
      setConclNotice(texts.some((t) => t && t.trim()) ? "" : (notice || "暂时无法生成英文译文"));
      setConclShowEn(true);
    } finally { setConclLoading(false); }
  }

  return (
    <div className="grid">
      {/* Tab 切换 */}
      <div className="card" style={{ padding: "8px 12px" }}>
        <div className="row" style={{ gap: 8 }}>
          <button
            className={`btn ghost ${tab === "run" ? "chip" : ""}`}
            style={tab === "run" ? { background: "var(--ink)", color: "#fff" } : {}}
            onClick={() => setTab("run")}>
            🤖 执行 Agent
          </button>
          <button
            className={`btn ghost ${tab === "history" ? "chip" : ""}`}
            style={tab === "history" ? { background: "var(--ink)", color: "#fff" } : {}}
            onClick={() => setTab("history")}>
            📜 执行历史
          </button>
        </div>
      </div>

      {tab === "run" && (
        <>
          <section className="card">
            <h2 style={{ marginTop: 0 }}>🤖 科研 Agent（Task Planning + Tool Calling）</h2>
            {events.find(e => e.type === "start")?.mode_label && (
              <div style={{ marginTop: 6, fontSize: 12, color: "var(--ink-3)" }}>
                运行模式：{events.find(e => e.type === "start")!.mode_label}
                {specialist?.label && ` · 专家：${specialist.label}`}
              </div>
            )}
            <div className="row grow" style={{ marginTop: 12 }}>
              <input type="text" value={task} onChange={(e) => setTask(e.target.value)} />
              <button className="btn" disabled={running} onClick={run}>
                {running ? "执行中…" : "▶ 执行"}
              </button>
            </div>
            <div style={{ marginTop: 10, display: "flex", gap: 6, flexWrap: "wrap" }}>
              {SAMPLES.map((s, i) => (
                <button key={i} className="chip ghost"
                  style={{ cursor: "pointer", padding: "4px 10px", fontSize: 12,
                    border: "1px solid var(--line)" }}
                  onClick={() => setTask(s)}>{s.slice(0, 48)}</button>
              ))}
            </div>
          </section>

          {err && (
            <div className="card">
              <ErrorState title="Agent 执行失败" message={err} onRetry={run} />
            </div>
          )}

          <section className="card">
            <h3 style={{ marginTop: 0 }}>
              🧭 规划与工具调用链
              {specialist?.label && (
                <span className="chip" title={specialist.role}
                  style={{ marginLeft: 8, background: "#fdf0ea", borderColor: "#f0d9cf" }}>
                  🎓 {specialist.label}
                </span>
              )}
            </h3>
            {specialist && (
              <div style={{ fontSize: 12, color: "var(--ink-3)", marginTop: 4 }}>
                多专家路由：{specialist.role}
                {Array.isArray(specialist.tools) && `（可用工具 ${specialist.tools.length} 个）`}
              </div>
            )}
            {planTitle ? (
              <div>
                <div style={{ fontSize: 12, color: "var(--ink-3)" }}>计划：</div>
                <ol style={{ marginTop: 4, paddingLeft: 20 }}>
                  {lastPlan.map((s: any, i: number) => (
                    <li key={i} style={{ fontSize: 13 }}>
                      <strong>{s.title}</strong> · 工具 <code>{s.tool}</code>
                    </li>
                  ))}
                </ol>
              </div>
            ) : (
              <Empty compact icon="🧭" title={running ? "正在规划…" : "等待执行"}
                desc="执行任务后，这里会显示 Task Planning 步骤与每次工具调用的返回。" />
            )}

            <div style={{ marginTop: 10 }}>
              {events.filter(e => e.type === "step_start").map((e, i) => {
                const finished = events.find(v => v.type === "tool_result" && v.index === e.index);
                const ms = finished?.at && e.at
                  ? Math.max(0, new Date(finished.at).getTime() - new Date(e.at).getTime()) : null;
                return (
                  <div key={i} style={{ margin: "6px 0", padding: "6px 10px",
                    border: "1px solid var(--line)", borderRadius: 8, fontSize: 13 }}>
                    <strong>Step {e.index}.</strong> {e.title}
                    <span className="chip" style={{ marginLeft: 8 }}>{e.tool}</span>
                    <span className="chip" style={{ marginLeft: 6,
                      color: finished ? (finished.ok === false ? "var(--err)" : "var(--ok)") : "var(--ink-3)" }}>
                      {finished ? (finished.ok === false ? "失败" : "完成") : "执行中"}
                    </span>
                    {ms !== null && <span style={{ marginLeft: 8, color: "var(--ink-3)", fontSize: 12 }}>{ms} ms</span>}
                    {e.thought && <div style={{ marginTop: 4, color: "var(--ink-3)", fontSize: 12 }}>💭 {e.thought}</div>}
                    {e.args && Object.keys(e.args).length > 0 && (
                      <div style={{ marginTop: 4, color: "var(--ink-3)", fontSize: 11.5 }}>
                        参数 <code>{JSON.stringify(e.args).slice(0, 160)}</code>
                      </div>
                    )}
                  </div>
                );
              })}
              {events.filter(e => e.type === "tool_result").map((e, i) => (
                <details key={i} style={{ marginBottom: 6, fontSize: 12 }}>
                  <summary>📤 Step {e.index} · {e.tool} 返回{e.ok === false ? "（失败）" : ""}</summary>
                  <pre style={{ background: "#f8fafc", padding: 8, borderRadius: 6,
                    fontSize: 12, maxHeight: 240, overflow: "auto" }}>
{JSON.stringify(e.result, null, 2).slice(0, 1500)}
                  </pre>
                  {(e.result?.images || []).filter((img: any) => img && img.url)
                    .map((img: any, k: number) => (
                    <div key={img.url || k} style={{ marginTop: 8 }}>
                      <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>🖼 {img.name || "图"}</div>
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img src={`${apiBase()}${img.url}`} alt={img.name || "图"}
                        style={{ maxWidth: "100%", border: "1px solid var(--line)",
                          borderRadius: 8, marginTop: 4 }} />
                    </div>
                  ))}
                </details>
              ))}
            </div>
          </section>

          <section className="card">
            <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>💡 最终结论</h3>
              {(tokens || finalAnswer) && (
                <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 12 }}
                  onClick={toggleConclEn} disabled={conclLoading}>
                  {conclLoading ? "⏳ 翻译中…" : conclShowEn ? "🙈 隐藏英文译文" : "🌐 显示英文译文"}
                </button>
              )}
            </div>
            {running && !tokens && !finalAnswer ? (
              <div style={{ marginTop: 12 }}><Skeleton rows={4} /></div>
            ) : tokens || finalAnswer ? (
              <div className="answer" style={{ marginTop: 12 }}>
                {conclNotice && (
                  <div style={{ marginTop: 8, fontSize: 12.5, color: "var(--ink-3)" }}>{conclNotice}</div>
                )}
                {conclParas.map((p, i) => (
                  <div key={i} style={{ marginBottom: conclShowEn && conclEn[i] && conclEn[i] !== p ? 16 : 0 }}>
                    {renderMdLite(p)}
                    {conclShowEn && conclEn[i] && conclEn[i] !== p && (
                      <div style={{ marginTop: 4, color: "var(--ink-3)", fontSize: 13, paddingLeft: 8,
                        borderLeft: "3px solid var(--brand)" }}>
                        🇬🇧 {renderMdLite(conclEn[i])}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <Empty compact icon="💡" title="等待执行"
                desc="运行结束后，这里会显示 Agent 汇总的最终结论。" />
            )}
          </section>
        </>
      )}

      {tab === "history" && <HistoryPanel />}
    </div>
  );
}

// ---------------------------------------------------------------------------
// 执行历史面板（P2-3 前端）
// ---------------------------------------------------------------------------
function HistoryPanel() {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [delId, setDelId] = useState<string | null>(null);
  const [clearAll, setClearAll] = useState(false);
  const [delStep, setDelStep] = useState<0 | 1 | 2>(0);
  const [deleting, setDeleting] = useState(false);
  const [delErr, setDelErr] = useState<string | null>(null);

  useEffect(() => {
    setRuns(null); setErr(null);
    fetch(`${apiBase()}/api/agent/runs?limit=30`).then(r => {
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    }).then(j => setRuns(j.runs || []))
      .catch(e => setErr(e instanceof Error ? e.message : String(e)));
  }, [refreshKey]);

  useEffect(() => {
    if (!selectedId) { setDetail(null); return; }
    setLoadingDetail(true); setDetail(null);
    fetch(`${apiBase()}/api/agent/runs/${selectedId}`).then(r => {
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    }).then(j => setDetail(j))
      .catch(e => setDetail(null))
      .finally(() => setLoadingDetail(false));
  }, [selectedId]);

  async function performDelete() {
    setDeleting(true); setDelErr(null);
    try {
      await apiFetch(clearAll ? "/api/agent/runs" : `/api/agent/runs/${delId}`,
        { method: "DELETE" });
      if (!clearAll && selectedId === delId) setSelectedId(null);
      setDelStep(0); setDelId(null); setClearAll(false);
      setRefreshKey(k => k + 1);
    } catch (e) { setDelErr(errorMessage(e)); }
    finally { setDeleting(false); }
  }

  if (err) return <ErrorState title="历史加载失败" message={err} />;
  if (runs === null) return <Skeleton rows={5} />;
  if (runs.length === 0) return (
    <div className="card">
      <Empty icon="📜" title="还没有执行记录"
        desc="执行几次 Agent 任务后，这里会自动保留历史。" />
    </div>
  );

  return (
    <>
      <section className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>📜 最近 {runs.length} 次执行</h3>
          <div className="row" style={{ gap: 8 }}>
            <button className="btn ghost" disabled={deleting || !runs.length}
              onClick={() => { setDelErr(null); setClearAll(true); setDelId(null); setDelStep(1); }}
              style={{ color: "#dc2626", borderColor: "#fecaca" }}>清空全部</button>
            <button className="btn ghost" onClick={() => setRefreshKey(k => k + 1)}>↻ 刷新</button>
          </div>
        </div>
        <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 6 }}>
          {runs.map(r => (
            <div key={r.id}
              onClick={() => setSelectedId(selectedId === r.id ? null : r.id)}
              style={{
                padding: "10px 12px",
                border: "1px solid var(--line)",
                borderRadius: 8,
                cursor: "pointer",
                background: selectedId === r.id ? "#f1f5f9" : "#fff",
              }}>
              <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
                <div style={{ fontSize: 14, fontWeight: 500 }}>
                  {r.task || "(无任务名)"}
                </div>
                <div className="row" style={{ gap: 8, fontSize: 12, color: "var(--ink-3)" }}>
                  <span className="chip" style={{
                    background: r.status === "running" ? "#fef3c7"
                      : r.status === "done" ? "#dcfce7" : "#fee2e2",
                    fontSize: 11, padding: "1px 8px", borderRadius: 10,
                  }}>{r.status}</span>
                  {r.duration_ms != null && `${(r.duration_ms / 1000).toFixed(1)}s`}
                  {r.finished_at && new Date(r.finished_at).toLocaleString()}
                  <button className="btn ghost"
                    style={{ padding: "0 6px", fontSize: 11 }}
                    onClick={(e) => { e.stopPropagation(); setDelErr(null); setClearAll(false);
                      setDelId(r.id); setDelStep(1); }}>删除</button>
                </div>
              </div>
            </div>
          ))}
        </div>
      </section>

      {selectedId && (
        <section className="card">
          <h3 style={{ marginTop: 0 }}>🔎 执行详情 · {selectedId}</h3>
          {loadingDetail && <Skeleton rows={6} />}
          {detail && (
            <div>
              {detail.final_text && (
                <details open style={{ marginBottom: 12 }}>
                  <summary><strong>💡 最终结论</strong></summary>
                  <div className="answer" style={{ marginTop: 8 }}>
                    {renderMdLite(detail.final_text)}
                  </div>
                </details>
              )}
              <details>
                <summary><strong>🧭 完整调用链 ({detail.trace?.length || 0} steps)</strong></summary>
                <pre style={{ marginTop: 8, background: "#f8fafc", padding: 10, borderRadius: 6,
                  fontSize: 12, maxHeight: 400, overflow: "auto" }}>
{JSON.stringify(detail.trace, null, 2).slice(0, 4000)}
                </pre>
              </details>
            </div>
          )}
        </section>
      )}

      {delStep === 1 && (
        <ConfirmDanger title={clearAll ? "清空全部执行历史？" : "删除这条执行记录？"}
          confirmLabel="继续" busy={deleting} err={delErr}
          detail={clearAll ? `将删除全部 ${runs?.length || 0} 条 Agent 执行历史。`
            : <>即将删除执行记录：<strong>{delId}</strong>
              <div>不影响已入库论文与任务。</div></>}
          onCancel={() => { setDelStep(0); setDelId(null); setClearAll(false); setDelErr(null); }}
          onConfirm={() => { setDelErr(null); setDelStep(2); }} />
      )}
      {delStep === 2 && (
        <ConfirmDanger title="最后确认"
          confirmLabel={clearAll ? "确认清空" : "确认删除"}
          requireText={clearAll ? "清空" : (delId || "").slice(-6)}
          busy={deleting} err={delErr}
          detail="这是第二步确认，请输入上方文字后按钮才会点亮。"
          onCancel={() => { setDelStep(0); setDelId(null); setClearAll(false); setDelErr(null); }}
          onConfirm={performDelete} />
      )}
    </>
  );
}
