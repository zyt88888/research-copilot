"use client";
import { apiBase } from "../lib/apiBase";
import { apiFetch, apiJson, errorMessage, errorAdvice, subscribeJobEvents } from "../lib/http";
import { caps } from "../lib/compat";
import ConfirmDanger from "../components/ConfirmDanger";
import CategoryBadge, { CATEGORY_LABELS } from "../components/CategoryBadge";
import { useEffect, useState, useRef } from "react";
import { Empty, ErrorState, Skeleton } from "../components/State";

/** 列表行（阶段 A 瘦身后的 9 个字段）。 */
type Paper = {
  id: string; title: string; year: number | null; num_pages: number;
  created_at: string; status: string;
  category?: string; category_source?: string; category_confidence?: number;
  is_scanned?: boolean; has_translation?: boolean;
  // 以下字段只有展开行时由 /api/papers/{id}/summary 补齐
  authors?: string[]; venue?: string; arxiv_id?: string | null;
  abstract?: string; abstract_short?: string;
  page_flags?: Record<number, string>;
};

type PaperPage = { papers: Paper[]; total: number; limit: number;
  next_cursor: string | null };

// 全局缩略图 URL 缓存——避免同一 paper_id 重复请求
const coverCache = new Map<string, string>();
const coverPending = new Map<string, Promise<string | null>>();

// 封面请求并发闸门：首屏 N 张卡片不再一次性打满后端，最多同时 4 个请求。
// 视口外的卡片由 IntersectionObserver 拦住，不进入队列。
const COVER_MAX_CONCURRENT = 4;
let coverActive = 0;
const coverQueue: Array<() => void> = [];

function pumpCoverQueue() {
  while (coverActive < COVER_MAX_CONCURRENT && coverQueue.length) {
    const run = coverQueue.shift()!;
    coverActive++;
    run();
  }
}

function withCoverSlot<T>(task: () => Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    coverQueue.push(() => {
      task().then(resolve, reject).finally(() => {
        coverActive--;
        pumpCoverQueue();
      });
    });
    pumpCoverQueue();
  });
}

async function listPapers(opts: { category?: string; cursor?: string;
                                    limit?: number } = {}): Promise<PaperPage> {
  const qs = new URLSearchParams();
  qs.set("limit", String(opts.limit ?? 30));
  if (opts.category && opts.category !== "all") qs.set("category", opts.category);
  if (opts.cursor) qs.set("cursor", opts.cursor);
  const j = await apiJson<PaperPage>(`/api/papers?${qs.toString()}`);
  return { papers: j.papers || [], total: j.total ?? 0,
           limit: j.limit ?? 30, next_cursor: j.next_cursor ?? null };
}

async function loadCover(paperId: string): Promise<string | null> {
  if (coverCache.has(paperId)) return coverCache.get(paperId)!;
  if (coverPending.has(paperId)) return coverPending.get(paperId)!;
  const p = withCoverSlot(async () => {
    try {
      const r = await apiFetch(`/api/thumbnails/${paperId}`, { cache: "force-cache" });
      if (!r.ok) return null;
      const j = await r.json();
      const url = j.image_url ? `${apiBase()}${j.image_url}` : null;
      if (url) coverCache.set(paperId, url);
      return url;
    } catch { return null; }
  });
  coverPending.set(paperId, p);
  return p;
}

/** 单篇论文卡片：独立 Hook 懒加载封面。 */
function PaperCard({ p, onDelete, selected, onToggle }: {
  p: Paper; onDelete?: (p: Paper) => void;
  selected?: boolean; onToggle?: (id: string) => void;
}) {
  const [coverUrl, setCoverUrl] = useState<string | null>(null);
  const [coverLoading, setCoverLoading] = useState(true);
  const [coverFailed, setCoverFailed] = useState(false);
  const coverRef = useRef<HTMLDivElement>(null);
  const scanned = Object.keys(p.page_flags || {}).length > 0;

  useEffect(() => {
    let alive = true;
    const url = coverCache.get(p.id);
    if (url) { setCoverUrl(url); setCoverLoading(false); return; }
    // 视口懒加载：封面进入视口（提前 200px 预热）才发起请求；
    // 视口外的卡片完全不占用请求配额，避免首屏 N 个并发。
    let started = false;
    const load = () => {
      if (started || !alive) return;
      started = true;
      loadCover(p.id).then(u => {
        if (!alive) return;
        if (u) setCoverUrl(u); else setCoverFailed(true);
        setCoverLoading(false);
      });
    };
    const el = coverRef.current;
    if (typeof IntersectionObserver !== "undefined" && el) {
      const io = new IntersectionObserver((entries) => {
        if (entries.some(e => e.isIntersecting)) { io.disconnect(); load(); }
      }, { rootMargin: "200px" });
      io.observe(el);
      return () => { alive = false; io.disconnect(); };
    }
    // 老浏览器降级：浏览器空闲时加载
    const fallback = () => {
      if ("requestIdleCallback" in window) {
        (window as any).requestIdleCallback(load, { timeout: 3000 });
      } else {
        setTimeout(load, 200);
      }
    };
    fallback();
    return () => { alive = false; };
  }, [p.id]);

  // 占位字母：取标题第一个大写字母（跳过 "The"/"A"/"An"/"On"/"Towards"/"A New" 等冠词）
  const phLetter = (() => {
    const skip = /^(the|a|an|on|in|towards|toward|a new|a survey of|beyond|exploring|rethinking)/i;
    const t = (p.title || "").trim().replace(skip, "").trim();
    const m = t.match(/[A-Za-z]/);
    return m ? m[0].toUpperCase() : "📄";
  })();

  return (
    <article key={p.id} className="paper" data-scanned={scanned}
      style={{ position: "relative" }}>
      {onToggle && (
        <label title="选中以批量删除"
          style={{ position: "absolute", top: 8, left: 8, zIndex: 2,
            background: "rgba(255,255,255,.92)", borderRadius: 6, padding: "2px 4px" }}>
          <input type="checkbox" checked={!!selected} onChange={() => onToggle(p.id)}
            aria-label={`选中 ${p.title || p.id}`} />
        </label>
      )}
      {/* 封面 */}
      <div className="cover" ref={coverRef}>
        {coverLoading && <div className="cover-sk" />}
        {coverUrl && (
          <img
            src={coverUrl}
            alt={`${p.title} 第一页封面`}
            className={scanned ? "scanned" : ""}
            loading="lazy"
            decoding="async"
            onError={() => { setCoverUrl(null); setCoverFailed(true); }}
          />
        )}
        {!coverLoading && (coverFailed || !coverUrl) && (
          <span className="cover-ph">{phLetter}</span>
        )}
      </div>

      {/* 内容 */}
      <div className="body">
        <h3>{p.title || "(未命名)"}</h3>
        <div className="meta">
          {(p.authors || []).slice(0, 3).join(", ")} · {p.year || "n.d."}
          {p.venue && ` · ${p.venue}`}
        </div>
        <div className="stats">
          {p.arxiv_id && <span className="chip">{p.arxiv_id}</span>}
          <span className="chip">{p.num_pages} 页</span>
          {p.has_translation && <span className="chip" title="已生成中文译文，点击阅读可对照查看">🇨🇳 双语</span>}
          {scanned
            ? <span className="chip warn">含扫描页</span>
            : <span className="chip ok">原生文本</span>}
        </div>
        <div className="row" style={{ marginTop: 10, gap: 6 }}>
          <a className="btn ghost" style={{ flex: 1, textAlign: "center" }}
            href={`/chat?id=${p.id}`}>💬 问答</a>
          <a className="btn ghost" style={{ flex: 1, textAlign: "center" }}
            href={`/reader?id=${p.id}`}>📖 阅读</a>
          {onDelete && (
            <button className="btn ghost" title="从文库删除这篇论文"
              aria-label={`删除 ${p.title || p.id}`}
              onClick={() => onDelete(p)}
              style={{ flex: "0 0 auto", padding: "4px 10px", color: "#dc2626",
                borderColor: "#fecaca", whiteSpace: "nowrap" }}>
              删除
            </button>
          )}
        </div>
      </div>
    </article>
  );
}


/** 列表行的状态标签：只保留用户能理解的四种，其余归为「处理中」。 */
function statusLabel(status?: string): string {
  switch (status) {
    case "ready": return "可阅读";
    case "processing": return "处理中";
    case "failed": return "失败";
    case "duplicate": return "重复";
    default: return "处理中";
  }
}

export default function LibraryPage() {
  const [papers, setPapers] = useState<Paper[]>([]);
  // 折叠列表（阶段 A）：一次只拉 30 条，滚到底再续；total 用来显示「已显示 X / 共 Y」
  const [total, setTotal] = useState(0);
  const [cursor, setCursor] = useState<string | null>(null);
  const [category, setCategory] = useState<string>("all");
  const [expanded, setExpanded] = useState<string | null>(null);   // accordion：同时只开一行
  const [summaries, setSummaries] = useState<Record<string, Paper>>({});
  const [loadingMore, setLoadingMore] = useState(false);
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [batchMsg, setBatchMsg] = useState<string | null>(null);
  const [jobs, setJobs] = useState<any[]>([]);       // 顶部「处理中」任务条
  const [jobsMin, setJobsMin] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [toast, setToast] = useState<string | null>(null);
  const [uploadErr, setUploadErr] = useState<string | null>(null);
  const [uploadDone, setUploadDone] = useState<string | null>(null);  // 完成提示
  // 派生缓存清理：两步确认，translate/figure/thumb 三类
  const [cacheKind, setCacheKind] = useState<"figures" | "translations" | "thumbnails" | null>(null);
  const [cacheStep, setCacheStep] = useState<0 | 1 | 2>(0);
  const [cacheBusy, setCacheBusy] = useState(false);
  const [cacheErr, setCacheErr] = useState<string | null>(null);
  const [cacheMsg, setCacheMsg] = useState<string | null>(null);
  const [dup, setDup] = useState<any>(null);
  const [diff, setDiff] = useState<any>(null);
  const [drag, setDrag] = useState(false);
  // 触摸设备不支持 HTML5 拖放：挂载后探测一次，拖拽入口自动换成「点选」文案。
  // 放在 effect 里而不是 useState 初值，是为了避免 SSR 与首帧 hydration 不一致。
  const [touch, setTouch] = useState(false);
  useEffect(() => { setTouch(caps().touch); }, []);
  const inputRef = useRef<HTMLInputElement>(null);

  // 在线学术检索 / 下载（arXiv + Semantic Scholar 双源）
  const [arxivQ, setArxivQ] = useState("");
  const [arxivBusy, setArxivBusy] = useState(false);
  const [arxivMsg, setArxivMsg] = useState<string | null>(null);
  const [arxivCands, setArxivCands] = useState<any[] | null>(null);
  const [searchSrc, setSearchSrc] = useState<"arxiv" | "s2" | "both">("arxiv");

  async function searchArxiv() {
    const q = arxivQ.trim();
    if (!q) return;
    setArxivBusy(true); setArxivMsg(null); setArxivCands(null);
    try {
      const r = await fetch(`${apiBase()}/api/papers/discover?query=${encodeURIComponent(q)}&limit=8&source=${searchSrc}`);
      if (!r.ok) throw new Error(`检索失败（HTTP ${r.status}）`);
      const j = await r.json();
      setArxivCands(j.candidates || []);
      if (!(j.candidates || []).length) setArxivMsg("没有找到匹配的论文，换个关键词试试。");
    } catch (e) {
      setArxivMsg(e instanceof Error ? e.message : String(e));
    } finally { setArxivBusy(false); }
  }

  async function fetchArxiv(id: string) {
    setArxivBusy(true); setArxivMsg(null);
    try {
      const fd = new FormData();
      fd.append("arxiv_id", id);
      const r = await fetch(`${apiBase()}/api/papers/fetch-arxiv`, { method: "POST", body: fd });
      const j = await r.json();
      if (!r.ok) throw new Error(j.detail || `下载失败（HTTP ${r.status}）`);
      if (j.status === "ok") {
        setArxivMsg(`✅ 已入库：${j.title?.slice(0, 60)}（${j.num_pages} 页，${j.refs_count} 条参考文献）`);
        setArxivCands(null); setArxivQ("");
        await refresh(true);
      } else if (j.status === "exists") {
        setArxivMsg(`ℹ 库中已有这篇论文：${j.title?.slice(0, 60)}`);
      } else if (j.status === "duplicate") {
        setArxivMsg(`⚠ 内容与库内论文重复：${j.suggestion || ""}`);
      } else {
        setArxivMsg(JSON.stringify(j).slice(0, 200));
      }
    } catch (e) {
      setArxivMsg(e instanceof Error ? e.message : String(e));
    } finally { setArxivBusy(false); }
  }

  /** 按论文名称直接下钻：arXiv 标题检索 + 相似度校验 + 下载入库。 */
  async function drillByTitle() {
    const q = arxivQ.trim();
    if (!q) return;
    setArxivBusy(true); setArxivMsg(null); setArxivCands(null);
    try {
      const fd = new FormData();
      fd.append("title", q);
      const r = await fetch(`${apiBase()}/api/papers/drill-title`, { method: "POST", body: fd });
      const j = await r.json();
      if (!r.ok) throw new Error(j.detail || `下钻失败（HTTP ${r.status}）`);
      if (j.status === "ok") {
        setArxivMsg(`✅ 已按标题匹配入库：${j.title?.slice(0, 60)}（相似度 ${Math.round((j.similarity || 0) * 100)}%，${j.num_pages} 页，${j.refs_count} 条参考文献）`);
        setArxivQ("");
        await refresh(true);
      } else if (j.status === "exists") {
        setArxivMsg(`ℹ 库中已有这篇论文：${j.title?.slice(0, 60)}`);
      } else if (j.status === "duplicate") {
        setArxivMsg(`⚠ 内容与库内论文重复：${j.suggestion || ""}`);
      } else if (j.status === "not_found") {
        setArxivMsg(`未找到标题足够接近的论文（阈值 0.55）。可先点「检索」查看候选，再手动入库。`);
      } else {
        setArxivMsg(JSON.stringify(j).slice(0, 200));
      }
    } catch (e) {
      setArxivMsg(e instanceof Error ? e.message : String(e));
    } finally { setArxivBusy(false); }
  }

  async function refresh(silent = false) {
    if (!silent) setLoading(true);
    setLoadErr(null);
    try {
      const page = await listPapers({ category, limit: 30 });
      setPapers(page.papers);
      setTotal(page.total);
      setCursor(page.next_cursor);
    } catch (e) {
      setLoadErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (!silent) setLoading(false);
    }
  }

  // 换分类就重新取第一页。分类过滤放在服务端而不是前端：
  // 文库一页只加载 30 条，纯前端筛选只能在「已加载」里筛，200 篇时会漏。
  useEffect(() => {    refresh();    setExpanded(null);  }, [category]);

  async function loadMore() {
    if (!cursor || loadingMore || loading) return;
    setLoadingMore(true);
    try {
      const page = await listPapers({ category, cursor, limit: 30 });
      setPapers(prev => {
        const seen = new Set(prev.map(p => p.id));
        return [...prev, ...page.papers.filter(p => !seen.has(p.id))];
      });
      setTotal(page.total);
      setCursor(page.next_cursor);
    } catch {
      /* 续页失败不覆盖已展示内容，滚动可以重试 */
    } finally {
      setLoadingMore(false);
    }
  }

  // 滚动到底部前 300px 自动续页（IntersectionObserver，不引入虚拟列表库）
  useEffect(() => {
    if (!cursor) return;
    const el = sentinelRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some(e => e.isIntersecting)) loadMore();
    }, { rootMargin: "300px" });
    io.observe(el);
    return () => io.disconnect();
  }, [cursor, loadingMore, loading, papers.length]);

  // 展开行：同一时间只开一篇（accordion），展开时才请求封面与摘要
  async function toggleExpand(p: Paper) {
    if (expanded === p.id) { setExpanded(null); return; }
    setExpanded(p.id);
    if (summaries[p.id]) return;
    try {
      const s = await apiJson<Paper>(`/api/papers/${p.id}/summary`);
      setSummaries(prev => ({ ...prev, [p.id]: s }));
    } catch {
      /* 摘要失败只影响展开内容，不影响列表本身 */
    }
  }

  async function changeCategory(id: string, next: string) {
    const prev = papers.find(p => p.id === id)?.category;
    setPapers(list => list.map(p => p.id === id
      ? { ...p, category: next, category_source: "manual" } : p));
    setSummaries(map => map[id]
      ? { ...map, [id]: { ...map[id], category: next, category_source: "manual" } }
      : map);
    try {
      const r = await apiFetch(`/api/papers/${id}/category`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ category: next }),
      });
      if (!r.ok) {
        const j = await r.json().catch(() => ({} as any));
        throw new Error(j.detail || `HTTP ${r.status}`);
      }
    } catch (e) {
      // 回滚乐观更新，并把原因说清楚
      setPapers(list => list.map(p => p.id === id
        ? { ...p, category: prev } : p));
      setToast(`分类保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }

  // 删除：单篇 / 批量 / 清空，均需「两个独立交互」确认
  const [delTarget, setDelTarget] = useState<Paper | null>(null);
  const [delIds, setDelIds] = useState<string[] | null>(null);
  const [clearAll, setClearAll] = useState(false);
  const [delStep, setDelStep] = useState<0 | 1 | 2>(0);
  const [deleting, setDeleting] = useState(false);
  const [delErr, setDelErr] = useState<string | null>(null);

  function openDeleteOne(p: Paper) {
    setDelTarget(p); setDelIds(null); setClearAll(false); setDelStep(1); setDelErr(null);
  }
  function openDeleteMany(ids: string[], clear = false) {
    setDelTarget(null); setDelIds(ids); setClearAll(clear); setDelStep(1); setDelErr(null);
  }
  function titlePrefix(p: Paper): string {
    const t = (p.title || "").trim();
    return t.length >= 6 ? t.slice(0, 6) : p.id.slice(-6);
  }
  const delRequireText = clearAll ? "清空"
    : delTarget ? titlePrefix(delTarget)
    : delIds ? `删除 ${delIds.length} 篇` : "";

  async function performDelete() {
    const ids = delTarget ? [delTarget.id] : (delIds || []);
    if (!ids.length) return;
    setDeleting(true); setDelErr(null);
    const snapshot = papers;
    // 乐观更新：先移出列表；失败时整表回滚并显示后端原因
    setPapers(ps => ps.filter(p => !ids.includes(p.id)));
    setSelected([]);
    try {
      if (delTarget && !clearAll) {
        await apiJson(`/api/papers/${delTarget.id}`, { method: "DELETE" });
        coverCache.delete(delTarget.id);
      } else if (clearAll) {
        await apiJson("/api/papers", { method: "DELETE" });
        coverCache.clear();
      } else {
        const j = await apiJson<{ results: { id: string; ok: boolean; error?: string }[] }>(
          "/api/papers/batch-delete",
          { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ids }) });
        const failed = j.results.filter(r => !r.ok);
        failed.forEach(r => coverCache.delete(r.id));
        if (failed.length) {
          setPapers(ps => [...ps, ...snapshot.filter(p => failed.some(f => f.id === p.id))]);
          throw new Error(failed.map(f => `${f.id}: ${f.error}`).join("；"));
        }
        ids.forEach(id => coverCache.delete(id));
      }
      setToast(`✓ 已删除 ${ids.length} 篇论文`);
      setDelStep(0); setDelTarget(null); setDelIds(null); setClearAll(false);
      setTimeout(() => setToast(null), 6000);
    } catch (e) {
      setPapers(snapshot);
      setDelErr(errorMessage(e));
    } finally { setDeleting(false); }
  }

  const cacheLabels: Record<string, string> = {
    figures: "图表裁剪缓存", translations: "中文译文缓存", thumbnails: "封面缩略图缓存",
  };
  function openCacheClear(kind: "figures" | "translations" | "thumbnails") {
    setCacheKind(kind); setCacheStep(1); setCacheErr(null); setCacheMsg(null);
  }
  async function performCacheClear() {
    if (!cacheKind) return;
    setCacheBusy(true); setCacheErr(null);
    try {
      const j = await apiJson<any>(`/api/cache/clear?kind=${cacheKind}`, { method: "POST" });
      const n = j.deleted_rows ?? j.files ?? 0;
      setCacheMsg(`✓ 已清理${cacheLabels[cacheKind]}：${n}${j.deleted_rows != null ? " 行" : " 个文件"}`);
      setCacheStep(0); setCacheKind(null);
      if (cacheKind === "thumbnails") coverCache.clear();
      if (cacheKind === "translations") await refresh(true);
      setTimeout(() => setCacheMsg(null), 6000);
    } catch (e) {
      setCacheErr(errorMessage(e));
    } finally { setCacheBusy(false); }
  }

  // 任务条：DB 持久化，刷新/切页后仍在。
  // 活跃任务优先订阅 SSE（实时进度 + eta），SSE 不可用时自动降级为
  // 1s → 2s → 3s 退避轮询；非活跃时保持 10s 低频兜底。
  const [progressMode, setProgressMode] = useState<"sse" | "poll" | "idle">("idle");
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pollDelay = 1000;
    let sseDisabled = false;
    const subscriptions = new Map<string, () => void>();
    const listAbort = new AbortController();
    const activeStatus = ["queued", "running", "parsing"];

    function stopAll() {
      subscriptions.forEach(stop => stop());
      subscriptions.clear();
    }

    function syncSubscriptions(list: any[]) {
      if (sseDisabled) return;
      const activeIds = list.filter(j => activeStatus.includes(j.status))
        .map(j => j.job_id as string).slice(0, 3);   // 最多 3 条 SSE 长连接
      subscriptions.forEach((stop, id) => {
        if (!activeIds.includes(id)) { stop(); subscriptions.delete(id); }
      });
      for (const id of activeIds) {
        if (subscriptions.has(id)) continue;
        const stop = subscribeJobEvents(id, {
          onProgress: (view) => {
            if (!alive) return;
            setProgressMode("sse");
            setJobs(js => js.map(j => j.job_id === id ? { ...j, ...view } : j));
          },
          onDone: (view) => {
            if (!alive) return;
            setJobs(js => js.map(j => j.job_id === id ? { ...j, ...view } : j));
            setToast(`✓ ${view.filename || "论文"} 已处理完成`);
            setTimeout(() => setToast(null), 6000);
            refresh(true);   // 完成后原地更新文库列表
          },
          onFallback: () => {
            if (!alive || sseDisabled) return;
            sseDisabled = true;      // SSE 不可用，整段会话退回轮询
            stopAll();
            setProgressMode("poll");
            pollDelay = 1000;
            schedule(pollDelay);
          },
        }, { signal: listAbort.signal });
        subscriptions.set(id, stop);
      }
      if (activeIds.length && subscriptions.size) setProgressMode("sse");
      else if (!activeIds.length) setProgressMode("idle");
    }

    function schedule(delay: number) {
      if (timer) clearTimeout(timer);
      timer = setTimeout(load, delay);
    }

    async function load() {
      try {
        const j = await apiJson<{ jobs: any[] }>("/api/jobs?limit=20");
        if (!alive) return;
        const list = j.jobs || [];
        setJobs(list);
        syncSubscriptions(list);
        const hasActive = list.some((x: any) => activeStatus.includes(x.status));
        if (sseDisabled && hasActive) {
          schedule(pollDelay);
          pollDelay = Math.min(3000, pollDelay + 1000);  // 1 → 2 → 3 → 3
        } else {
          schedule(hasActive ? 3000 : 10000);  // SSE 正常时低频兜底；无活跃任务 10s
        }
      } catch {
        if (!alive) return;
        schedule(Math.min(3000, pollDelay));
        pollDelay = Math.min(3000, pollDelay + 1000);
      }
    }
    load();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      listAbort.abort();
      stopAll();
    };
  }, []);

  async function removeJob(jobId: string, purge: boolean) {
    try {
      await apiFetch(`/api/jobs/${jobId}?purge=${purge ? "true" : "false"}`,
        { method: "DELETE" });
      setJobs(js => js.filter(j => j.job_id !== jobId));
      await refresh(true);
    } catch (e) { setToast(`✗ ${errorMessage(e)}`); }
  }

  // 批量上传：只做受理，不在这里等待解析；任务条统一显示进度
  async function handleBatch(list: File[]) {
    setUploading(true); setDup(null); setDiff(null); setUploadErr(null);
    setUploadDone(null);
    let accepted = 0;
    const failures: string[] = [];
    for (const [i, file] of list.entries()) {
      setBatchMsg(`批量受理 ${i + 1}/${list.length}：${file.name}`);
      const fd = new FormData();
      fd.append("file", file);
      try {
        const j = await apiJson<any>("/api/papers/upload", { method: "POST", body: fd });
        if (j.status === "ok") { accepted++; continue; }
        if (j.job_id) {
          accepted++;
          setJobs(js => [{ job_id: j.job_id, filename: file.name, status: "queued",
            stage: "上传成功，等待解析", progress: 0, pages_done: 0, pages_total: 0,
            elapsed: 0, error_code: null }, ...js]);
        } else {
          failures.push(`${file.name}: ${j.detail || "未知错误"}`);
        }
      } catch (e) {
        failures.push(`${file.name}: ${errorMessage(e)}`);
      }
    }
    setBatchMsg(null);
    setUploadDone(`已受理 ${accepted} 个上传任务，可在上方「处理中」查看进度` +
      (failures.length ? `；失败 ${failures.length} 个` : ""));
    if (failures.length) setUploadErr(failures.slice(0, 5).join("；"));
    setUploading(false);
    setTimeout(() => setUploadDone(null), 12000);
  }

  async function handleFiles(files: FileList | null) {
    if (!files || !files.length) return;
    if (files.length > 1) { await handleBatch(Array.from(files)); return; }
    setUploading(true); setDup(null); setDiff(null); setUploadErr(null);
    setUploadDone(null);
    try {
      const fd = new FormData();
      fd.append("file", files[0]);
      // 上传受理后立即返回，不再有 for(1800) 阻塞轮询
      const j = await apiJson<any>("/api/papers/upload", { method: "POST", body: fd });
      if (j.status === "ok") {
        setUploadDone(`✓ 已入库：${j.title?.slice(0, 50)}（${j.num_pages} 页，${j.refs_count} 条参考文献）`);
        await refresh(true);
        return;
      }
      if (j.status === "duplicate") { await resolveDuplicate(j.job_id, j.duplicate, j.version_diff); return; }
      if (!j.job_id) throw new Error(j.detail || JSON.stringify(j).slice(0, 200));
      setJobs(js => [{ job_id: j.job_id, filename: files[0].name, status: "queued",
        stage: "上传成功，等待解析", progress: 0, pages_done: 0, pages_total: 0,
        elapsed: 0, error_code: null }, ...js]);
      setUploadDone(`✓ ${files[0].name} 已受理，任务在上方「处理中」自己跑，可离开页面`);
      setTimeout(() => setUploadDone(null), 6000);
    } catch (e) {
      setUploadErr(errorMessage(e));
    } finally { setUploading(false); }
  }

  // 重复文献确认：同 arXiv family 让用户选「覆盖 / 并存 / 不入库」，
  // 落库复用后台已完成的解析结果（commit），不再重新解析。
  async function resolveDuplicate(jobId: string | undefined, d: any, diff: any) {
    setDup({ duplicate: d, version_diff: diff, suggestion: d?.suggestion });
    setDiff(diff);
    if (!d?.same_arxiv_family) { await refresh(true); return; }
    const isSameVer = (d.incoming_version || 0) <= (d.existing_version || 0);
    const head = isSameVer
      ? `库中已有 arXiv ${d.arxiv_id} v${d.existing_version}，这与它是同一版本（相似度 ${Math.round((d.similarity || 0) * 100)}%）。要用这份文件覆盖旧记录吗？`
      : `检测到 arXiv ${d.arxiv_id} 的更新版本 v${d.incoming_version}（库中现有 v${d.existing_version}）。要用新版覆盖旧版吗？`;
    const overwrite = await confirm(`${head}\n点确定=覆盖旧记录，点取消=保留旧记录`);
    const fd = new FormData();
    if (overwrite) {
      fd.append("overwrite_id", d.paper_id);
    } else {
      const keepBoth = await confirm(
        `要把这一份也作为独立条目并存吗？\n点确定=并存（可在版本比对里对比），点取消=不入库`);
      if (!keepBoth) { await refresh(true); return; }
      fd.append("force", "true");
    }
    if (!jobId) throw new Error("任务已过期，请重新上传该文件");
    const r = await fetch(`${apiBase()}/api/papers/jobs/${jobId}/commit`,
      { method: "POST", body: fd });
    if (!r.ok) throw new Error(`入库失败（HTTP ${r.status}）`);
    await refresh(true);
  }

  return (
    <div className="grid">
      {toast && (
        <div role="status" style={{ padding: 10, borderRadius: 8, background: "#ecfdf5",
          border: "1px solid #a7f3d0", color: "#047857", fontSize: 13 }}>{toast}</div>
      )}

      {/* 全局任务条：任务在数据库里，切页 / 刷新后依然可见 */}
      {jobs.length > 0 && (
        <section className="card" style={{ padding: 12 }}>
          <div className="row" style={{ justifyContent: "space-between", gap: 8 }}>
            <strong style={{ fontSize: 14 }}>
              📦 处理中（{jobs.filter(j => ["queued", "running", "parsing"].includes(j.status)).length}）
              <span title={progressMode === "sse" ? "SSE 实时进度" : progressMode === "poll" ? "SSE 不可用，已降级轮询" : "无活跃任务"}
                style={{ marginLeft: 8, fontSize: 11, fontWeight: 400,
                  color: progressMode === "sse" ? "#047857" : "var(--ink-3)" }}>
                {progressMode === "sse" ? "● SSE 实时" : progressMode === "poll" ? "○ 轮询" : ""}
              </span>
            </strong>
            <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 12 }}
              onClick={() => setJobsMin(v => !v)}>{jobsMin ? "展开" : "最小化"}</button>
          </div>
          {!jobsMin && (
            <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 8 }}>
              {jobs.map(j => {
                const active = ["queued", "running", "parsing"].includes(j.status);
                const label = j.status === "done" ? "已完成" : j.status === "duplicate"
                  ? "检测到重复，等待确认" : j.status === "failed" ? "解析失败"
                  : j.status === "canceled" ? "已取消" : j.stage || "等待解析";
                return (
                  <div key={j.job_id} style={{ border: "1px solid var(--line)",
                    borderRadius: 8, padding: "8px 10px" }}>
                    <div className="row" style={{ justifyContent: "space-between", gap: 8,
                      flexWrap: "wrap" }}>
                      <span style={{ fontSize: 13, minWidth: 0, overflowWrap: "anywhere" }}>
                        {j.filename || "论文"} · {label}
                        {active && j.stage_total > 0 && j.stage_index > 0 &&
                          ` · 步骤 ${j.stage_index}/${j.stage_total}`}
                        {j.pages_total > 0 && ` · ${j.pages_done}/${j.pages_total} 页`}
                        {j.elapsed != null && ` · ${j.elapsed}s`}
                        {active && j.eta_seconds != null && ` · 预计还需 ${j.eta_seconds}s`}
                      </span>
                      <span className="row" style={{ gap: 6 }}>
                        {active && (
                          <button className="btn ghost" style={{ padding: "2px 8px", fontSize: 12 }}
                            onClick={() => removeJob(j.job_id, false)}>取消</button>
                        )}
                        {!active && (
                          <button className="btn ghost" style={{ padding: "2px 8px", fontSize: 12 }}
                            onClick={() => removeJob(j.job_id, true)}>清除</button>
                        )}
                      </span>
                    </div>
                    {active && (
                      <div style={{ height: 5, borderRadius: 99, background: "#eef2ff",
                        marginTop: 6, overflow: "hidden" }}>
                        <div style={{ height: "100%", width: `${Math.min(100, j.progress || 0)}%`,
                          background: "var(--brand-grad, var(--brand))", transition: "width .3s" }} />
                      </div>
                    )}
                    {j.error_code && (
                      <div style={{ fontSize: 12, color: "#b45309", marginTop: 5 }}>
                        {errorAdvice(j.error_code)}
                        {(j.status === "failed" || j.error_code === "WORKER_LOST") && (
                          <a href={`${apiBase()}/api/jobs/${j.job_id}/log`} target="_blank"
                            rel="noreferrer" style={{ marginLeft: 8 }}>
                            查看失败日志 →
                          </a>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}

      <section className="card">
        <h2 style={{ marginTop: 0 }}>上传 PDF 到文库</h2>
        <p style={{ color: "var(--ink-3)", fontSize: 13 }}>
          拖拽或选择 PDF；系统会自动做版式解析、参考文献抽取、语义去重、版本比对。
        </p>
        <div
          className={`dropzone ${drag ? "active" : ""}`}
          role="button"
          tabIndex={0}
          aria-label="选择或拖入 PDF 文件上传"
          // iOS / Android 不支持 HTML5 拖放：触摸设备上不挂 dragover/drop，
          // 点击与键盘回车都能打开文件选择器，避免「只能拖、点了没反应」。
          onDragOver={touch ? undefined : (e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={touch ? undefined : () => setDrag(false)}
          onDrop={touch ? undefined : (e) => {
            e.preventDefault(); setDrag(false); handleFiles(e.dataTransfer.files);
          }}
          onClick={() => inputRef.current?.click()}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              inputRef.current?.click();
            }
          }}
        >
          {touch
            ? "📂 点这里选择 PDF（支持一次选择多个批量上传）"
            : "📂 把 PDF 拖到这里，或点选文件（支持一次选择多个批量上传）"}
          <input ref={inputRef} type="file" accept="application/pdf" multiple hidden
            onChange={(e) => { handleFiles(e.target.files); e.target.value = ""; }} />
        </div>
        {batchMsg && (
          <div className="sk-label" style={{ marginTop: 10 }}>{batchMsg}</div>
        )}
        {uploading && (
          <div style={{ marginTop: 12, padding: 12, background: "#eef2ff",
            borderRadius: 8, fontSize: 13, color: "#3730a3" }}>
            ⏳ 正在提交文件… 受理后任务会出现在上方「处理中」条，可离开页面继续做别的事。
            <div style={{ fontSize: 12, color: "var(--ink-3)", marginTop: 6 }}>
              请求 10 秒无响应会明确提示，不会无限转圈。
            </div>
          </div>
        )}
        {uploadDone && !uploading && (
          <div style={{ marginTop: 12, padding: 10, background: "#ecfdf5",
            border: "1px solid #a7f3d0", borderRadius: 8,
            fontSize: 13, color: "#047857" }}>
            ✓ {uploadDone}
          </div>
        )}
        {uploadErr && (
          <div style={{ marginTop: 12 }}>
            <ErrorState title="上传失败" message={uploadErr} />
          </div>
        )}
        {dup && <DuplicateNotice dup={dup} diff={diff} />}

        <div style={{ marginTop: 16, paddingTop: 14, borderTop: "1px dashed var(--line)" }}>
          <div style={{ fontSize: 13, color: "var(--ink-2)", marginBottom: 8 }}>
            🔎 或在线检索并下载（支持 arXiv / Semantic Scholar 双源）
          </div>
          <div className="row grow">
            <input type="text" value={arxivQ} onChange={(e) => setArxivQ(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") searchArxiv(); }}
              placeholder="输入关键词检索，或直接填 arXiv id（如 1706.03762 / 2205.14135v2）" />
            <select value={searchSrc} onChange={(e) => setSearchSrc(e.target.value as any)}
              style={{ width: 150, flexShrink: 0 }} title="选择检索源">
              <option value="arxiv">arXiv</option>
              <option value="s2">Semantic Scholar</option>
              <option value="both">双源合并</option>
            </select>
            <button className="btn" disabled={arxivBusy || !arxivQ.trim()} onClick={searchArxiv}>
              {arxivBusy ? "处理中…" : "🔍 检索"}
            </button>
            {/\d{4}\.\d{4,5}/.test(arxivQ) && (
              <button className="btn ghost" disabled={arxivBusy}
                onClick={() => {
                  const m = arxivQ.match(/\d{4}\.\d{4,5}(v\d+)?/);
                  if (m) fetchArxiv(m[0]);
                }}>↓ 直接入库</button>
            )}
            {!/\d{4}\.\d{4,5}/.test(arxivQ) && arxivQ.trim().length >= 8 && (
              <button className="btn ghost" disabled={arxivBusy} onClick={drillByTitle}
                title="按论文名称自动检索 arXiv，标题相似度 ≥ 0.55 才下载入库">
                ⤓ 按标题入库
              </button>
            )}
          </div>
          {arxivMsg && (
            <div style={{ marginTop: 8, fontSize: 12.5,
              color: arxivMsg.startsWith("✅") ? "var(--ok)" :
                     arxivMsg.startsWith("⚠") ? "var(--warn)" : "var(--ink-3)" }}>
              {arxivMsg}
            </div>
          )}
          {arxivCands && arxivCands.length > 0 && (
            <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 6 }}>
              {arxivCands.map((c, i) => (
                <div key={c.arxiv_id || `s2-${i}`} style={{ padding: "8px 10px",
                  border: "1px solid var(--line)", borderRadius: 8 }}>
                  <div className="row" style={{ justifyContent: "space-between", gap: 10 }}>
                    <div style={{ fontSize: 13, fontWeight: 500 }}>{c.title}</div>
                    {c.arxiv_id ? (
                      <button className="btn ghost" style={{ padding: "2px 10px", fontSize: 12,
                        whiteSpace: "nowrap" }} disabled={arxivBusy}
                        onClick={() => fetchArxiv(c.arxiv_id)}>↓ 加入文库</button>
                    ) : (
                      <span style={{ fontSize: 11.5, color: "var(--ink-3)",
                        whiteSpace: "nowrap" }}>无 arXiv 源，暂不可一键入库</span>
                    )}
                  </div>
                  <div style={{ fontSize: 11.5, color: "var(--ink-3)", marginTop: 3 }}>
                    {c.arxiv_id || (c.source === "semanticscholar" ? "Semantic Scholar" : "")}
                    {c.source === "semanticscholar" && c.arxiv_id ? " · S2" : ""}
                    {" · "}{(c.authors || []).slice(0, 3).join(", ")}
                    {c.authors?.length > 3 ? " 等" : ""} · {c.year || "n.d."}
                    {c.citations != null ? ` · 被引 ${c.citations}` : ""}
                    {c.venue ? ` · ${String(c.venue).slice(0, 30)}` : ""}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      <section className="card">
        <h3 style={{ marginTop: 0 }}>🧹 维护 / 清理派生缓存</h3>
        <p style={{ color: "var(--ink-3)", fontSize: 12.5 }}>
          缓存均可从原文重建；清理译文会删除库中全部中文译文，需两步确认。
        </p>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button className="btn ghost" disabled={cacheBusy}
            onClick={() => openCacheClear("figures")}>清理图表缓存</button>
          <button className="btn ghost" disabled={cacheBusy}
            onClick={() => openCacheClear("translations")}>清理译文缓存</button>
          <button className="btn ghost" disabled={cacheBusy}
            onClick={() => openCacheClear("thumbnails")}>清理封面缓存</button>
        </div>
        {cacheMsg && (
          <div style={{ marginTop: 10, fontSize: 12.5, color: "#047857" }}>{cacheMsg}</div>
        )}
      </section>

      <section className="card">
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
          <h3 style={{ margin: 0 }}>文库（{papers.length}）</h3>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            {selected.length > 0 && (
              <>
                <span style={{ fontSize: 13, color: "var(--ink-2)" }}>已选 {selected.length} 篇</span>
                <button className="btn ghost" disabled={deleting}
                  onClick={() => openDeleteMany(selected)}
                  style={{ color: "#dc2626", borderColor: "#fecaca" }}>删除所选</button>
                <button className="btn ghost" onClick={() => setSelected([])}>取消选择</button>
              </>
            )}
            {papers.length > 0 && (
              <button className="btn ghost" disabled={loading || deleting}
                onClick={() => openDeleteMany(papers.map(p => p.id), true)}
                style={{ color: "#dc2626", borderColor: "#fecaca" }}>
                清空文库
              </button>
            )}
            <button className="btn ghost" disabled={loading} onClick={() => refresh()}>刷新</button>
          </div>
        </div>
        {loading ? (
          <div style={{ marginTop: 16 }}>
            <div className="sk-label">正在载入文库…</div>
            <Skeleton rows={5} />
          </div>
        ) : loadErr ? (
          <div style={{ marginTop: 12 }}>
            <ErrorState title="文库载入失败" message={loadErr} onRetry={() => refresh()} />
          </div>
        ) : (
        <>
          <div className="cat-bar" role="tablist" aria-label="按分类筛选">
            <button role="tab" aria-selected={category === "all"}
              className={`cat-tab${category === "all" ? " active" : ""}`}
              onClick={() => setCategory("all")}>全部</button>
            {Object.entries(CATEGORY_LABELS).map(([key, label]) => (
              <button key={key} role="tab" aria-selected={category === key}
                className={`cat-tab${category === key ? " active" : ""}`}
                onClick={() => setCategory(key)}>{label}</button>
            ))}
          </div>

          <div className="paper-list" style={{ marginTop: 10 }}>
            {papers.map((p, idx) => {
              const open = expanded === p.id;
              const full: Paper = {
                ...p, ...(summaries[p.id] || {}),
                // 瘦列表只带 is_scanned 布尔；卡片组件读的是 page_flags，
                // 这里补一层映射，免得「含扫描页」徽标在展开后消失
                page_flags: p.is_scanned ? { 0: "scanned" } : {},
              };
              return (
                <div key={p.id} className="paper-row" data-open={open}>
                  <button className="paper-row-head" onClick={() => toggleExpand(p)}
                    aria-expanded={open} aria-controls={`row-${p.id}`}>
                    <span className="row-idx">{idx + 1}</span>
                    <span className="row-caret" aria-hidden>{open ? "▾" : "▸"}</span>
                    <span className="row-title">{p.title || "(未命名)"}</span>
                    <CategoryBadge category={p.category} source={p.category_source} short />
                    <span className="row-pages">{p.num_pages} 页</span>
                    <span className="row-status" data-s={p.status}>{statusLabel(p.status)}</span>
                  </button>
                  {open && (
                    <div className="paper-row-body" id={`row-${p.id}`}>
                      {summaries[p.id] ? (
                        <>
                          <PaperCard p={full} onDelete={openDeleteOne}
                            selected={selected.includes(p.id)}
                            onToggle={(id) => setSelected(ids => ids.includes(id)
                              ? ids.filter(x => x !== id) : [...ids, id])} />
                          <div className="row-extra">
                            <div className="row-cat-line">
                              <span className="row-cat-label">分类</span>
                              <CategoryBadge category={full.category}
                                source={full.category_source} />
                              <select className="row-cat-select" value={full.category || "other"}
                                aria-label="修改分类"
                                onChange={e => changeCategory(p.id, e.target.value)}>
                                {Object.entries(CATEGORY_LABELS).map(([key, label]) => (
                                  <option key={key} value={key}>{label}</option>
                                ))}
                              </select>
                              <span className="row-cat-src">
                                {full.category_source === "manual" ? "手动指定"
                                  : full.category_source === "llm" ? "模型判定"
                                  : "关键词规则"}
                                {typeof full.category_confidence === "number"
                                  && full.category_confidence > 0
                                  ? ` · 置信度 ${(full.category_confidence * 100).toFixed(0)}%` : ""}
                              </span>
                            </div>
                            {full.abstract_short && (
                              <p className="row-abstract">{full.abstract_short}
                                {full.abstract && full.abstract.length > 200 ? "…" : ""}</p>
                            )}
                          </div>
                        </>
                      ) : (
                        <div className="sk-label">正在载入摘要…</div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
            {papers.length === 0 && (
              <Empty icon="📚" title={category === "all" ? "文库还是空的" : "该分类下还没有论文"}
                desc={category === "all"
                  ? "上传第一篇 PDF，系统会自动完成版式解析、参考文献抽取、语义去重与自动分类。"
                  : "换个分类看看，或用「全部」查看整库。"}
                action={category === "all"
                  ? <button className="btn ghost" onClick={() => inputRef.current?.click()}>上传第一篇 PDF</button>
                  : <button className="btn ghost" onClick={() => setCategory("all")}>查看全部</button>} />
            )}
          </div>

          <div className="row-count" aria-live="polite">
            已显示 {papers.length} / 共 {total} 篇
            {papers.length < total ? " · 继续向下滚动加载" : ""}
            {loadingMore ? " · 正在加载…" : ""}
          </div>
          <div ref={sentinelRef} style={{ height: 1 }} />
        </>
        )}
      </section>

      {delStep === 1 && (
        <ConfirmDanger
          title={clearAll ? "清空整个文库？" : delTarget ? "删除这篇论文？" : "删除所选论文？"}
          confirmLabel="继续"
          busy={deleting} err={delErr}
          onCancel={() => { setDelStep(0); setDelTarget(null); setDelIds(null); setClearAll(false); setDelErr(null); }}
          onConfirm={() => { setDelErr(null); setDelStep(2); }}
          detail={<>
            <div>{clearAll ? `文库内共 ${papers.length} 篇论文将被全部删除。`
              : delTarget ? <>即将从文库删除：<strong>{delTarget.title || delTarget.id}</strong>
                <div style={{ marginTop: 4 }}>作者：{(delTarget.authors || []).slice(0, 3).join(", ") || "未知"}
                  · 页数：{delTarget.num_pages} · 最近入库：{delTarget.created_at || "未知"}</div></>
              : <>即将删除所选 <strong>{delIds?.length || 0}</strong> 篇论文。</>}</div>
            <div style={{ marginTop: 6 }}>
              将同时删除 PDF、解析分块、参考文献、中文译文、封面缓存；删除后不可恢复。
            </div>
          </>}
        />
      )}
      {delStep === 2 && (
        <ConfirmDanger
          title="最后确认"
          confirmLabel={clearAll ? "确认清空全部" : "确认删除"}
          requireText={delRequireText}
          busy={deleting} err={delErr}
          onCancel={() => { setDelStep(0); setDelTarget(null); setDelIds(null); setClearAll(false); setDelErr(null); }}
          onConfirm={performDelete}
          detail={<>
            请输入「<strong>{delRequireText}</strong>」后按钮才会点亮。
            {delTarget && !clearAll && (
              <div style={{ marginTop: 6, fontSize: 12 }}>
                提示：标题不足 6 个字时请输入论文 id 后 6 位。
              </div>
            )}
          </>}
        />
      )}
      {cacheStep === 1 && cacheKind && (
        <ConfirmDanger
          title={`清理${cacheLabels[cacheKind]}？`}
          confirmLabel="继续"
          busy={cacheBusy} err={cacheErr}
          onCancel={() => { setCacheStep(0); setCacheKind(null); setCacheErr(null); }}
          onConfirm={() => { setCacheErr(null); setCacheStep(2); }}
          detail={<>
            将清理全部{cacheLabels[cacheKind]}
            {cacheKind === "translations" && "（论文正文与 PDF 不受影响）"}。
            派生数据可按需重建。
          </>}
        />
      )}
      {cacheStep === 2 && cacheKind && (
        <ConfirmDanger
          title="最后确认"
          confirmLabel="确认清理"
          requireText="清理"
          busy={cacheBusy} err={cacheErr}
          onCancel={() => { setCacheStep(0); setCacheKind(null); setCacheErr(null); }}
          onConfirm={performCacheClear}
          detail={<>请输入「清理」以确认清理{cacheLabels[cacheKind]}。</>}
        />
      )}
    </div>
  );
}

function DuplicateNotice({ dup, diff }: { dup: any; diff: any }) {
  return (
    <div style={{ marginTop: 12, padding: 14, border: "1px solid var(--warn)",
      background: "#fffbeb", borderRadius: 10 }}>
      <strong>⚠ 检测到重复 / 同系列版本</strong>
      <div style={{ fontSize: 13, marginTop: 6 }}>
        <div>库内已有论文：{dup.duplicate?.title}（v{dup.duplicate?.existing_version ?? "?"}）</div>
        <div>相似度：{(dup.duplicate?.similarity * 100).toFixed(1)}% · arXiv 同系列：{dup.duplicate?.same_arxiv_family ? "是" : "否"}</div>
        <div><em>{dup.duplicate?.suggestion}</em></div>
      </div>
      {diff && (
        <div style={{ fontSize: 12, marginTop: 8 }}>
          <strong>修订差异摘要：</strong> {diff.summary} · 正文重合度 {(diff.text_similarity * 100).toFixed(0)}%
          {diff.added_sections?.length > 0 && <div>新增章节：{diff.added_sections.join("、")}</div>}
          {diff.removed_sections?.length > 0 && <div>移除章节：{diff.removed_sections.join("、")}</div>}
        </div>
      )}
    </div>
  );
}
