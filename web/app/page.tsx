"use client";
import { apiBase } from "../lib/apiBase";
import { apiFetch, apiJson, errorMessage, errorAdvice, subscribeJobEvents } from "../lib/http";
import { caps } from "../lib/compat";
import ConfirmDanger from "../components/ConfirmDanger";
import CategoryBadge from "../components/CategoryBadge";
import CategoryEditor from "../components/CategoryEditor";
import { PencilIcon, SparkIcon, TagIcon } from "../components/icons";
import CategoryBar from "../components/library/CategoryBar";
import PaperCard from "../components/library/PaperCard";
import MaintenancePanel, { type CacheKind } from "../components/library/MaintenancePanel";
import { listPapers, statusLabel, type Paper } from "../lib/library";
import { categoryName } from "../lib/taxonomy";
import { forgetCovers } from "../lib/covers";
import { useEffect, useState, useRef } from "react";
import { Empty, ErrorState, Skeleton } from "../components/State";

// 列表、卡片、筛选条都拆到了独立模块：这个文件只负责「组合 + 编排」。
// 类型与请求在 lib/library.ts，封面在 lib/covers.ts，
// 单卡与两级筛选条在 components/library/ 下。

export default function LibraryPage() {
  const [papers, setPapers] = useState<Paper[]>([]);
  // 各一级学科的篇数（全库口径）：分类条上的计数徽标 + 空态引导。
  // 没有它，用户上传的论文若被归到当前视图之外的分类，列表会是空的，
  // 用户完全看不出「论文其实在别的分类里」。
  const [categoryCounts, setCategoryCounts] = useState<Record<string, number>>({});
  // 折叠列表（阶段 A）：一次只拉 30 条，滚到底再续；total 用来显示「已显示 X / 共 Y」
  const [total, setTotal] = useState(0);
  const [totalAll, setTotalAll] = useState(0);
  const [perCategory, setPerCategory] = useState<number | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  // 默认落在「计算机科学」：一级学科条不再提供「全部」，
  // 进来先看文库里最实的一个学科，而不是一份跨学科散列表。
  const [category, setCategory] = useState<string>("cs");
  // 二级方向：只在一级学科选中且该学科有方向时才有意义
  const [subcategory, setSubcategory] = useState<string>("");
  // 库内筛选（默认每类最多 5 篇做概览；分类切换不解除上限，
  // 关键词/年份/状态/译文/扫描件才解除）
  const [q, setQ] = useState<string>("");          // 标题/作者关键词
  const [qInput, setQInput] = useState<string>(""); // 输入框即时值，回车/点搜索才提交
  const [years, setYears] = useState<number[]>([]);          // 年份多选：可同时选几年
  // 全库 distinct 年份（后端 available_years 给），不随当前筛选变化——
  // 否则「选了 2026 → 结果为空 → 下拉只剩 2026 → 换不回别的年份」会锁死。
  const [availableYears, setAvailableYears] = useState<number[]>([]);
  const [yearsOpen, setYearsOpen] = useState(false);          // 年份浮层下拉
  const [yearsDropUp, setYearsDropUp] = useState(false);      // 下方空间不够就向上弹
  const yearsBtnRef = useRef<HTMLButtonElement | null>(null);
  const yearsPanelRef = useRef<HTMLDivElement | null>(null);

  // 打开前先量一下按钮下方的空间：不够就把浮层翻到上方，
  // 否则在页面上方点开时浮层会落到视口外、根本看不见（同原生 select）。
  function toggleYears() {
    if (yearsOpen) { setYearsOpen(false); return; }
    const btn = yearsBtnRef.current;
    if (btn) {
      const r = btn.getBoundingClientRect();
      setYearsDropUp(window.innerHeight - r.bottom < 300);
    }
    setYearsOpen(true);
  }

  // 年份浮层下拉：点外部或按 Esc 关闭（同原生 select 的行为）
  useEffect(() => {
    if (!yearsOpen) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (yearsPanelRef.current?.contains(t) || yearsBtnRef.current?.contains(t)) return;
      setYearsOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setYearsOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [yearsOpen]);
  const [paperStatus, setPaperStatus] = useState<string>("");
  const [hasTranslation, setHasTranslation] = useState<boolean | null>(null);
  const [isScanned, setIsScanned] = useState<boolean | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);   // accordion：同时只开一行
  const [editCat, setEditCat] = useState<string | null>(null);     // 正在编辑分类的论文 id
  const [summaries, setSummaries] = useState<Record<string, Paper>>({});
  const [loadingMore, setLoadingMore] = useState(false);
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  // 筛选条（sticky 固定在视口顶）：筛选后据此把视口拉回筛选条下方
  const filterBarRef = useRef<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(true);
  // 筛选中（保留旧列表、不换骨架屏）：只做一个轻量提示，避免整块内容替换
  const [refreshing, setRefreshing] = useState(false);
  const firstLoadRef = useRef(true);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [batchMsg, setBatchMsg] = useState<string | null>(null);
  const [dupBusy, setDupBusy] = useState<string | null>(null); // 正在提交重复确认的任务
  const [jobs, setJobs] = useState<any[]>([]);       // 顶部「处理中」任务条
  const [jobsMin, setJobsMin] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [toast, setToast] = useState<string | null>(null);
  const [uploadErr, setUploadErr] = useState<string | null>(null);
  const [uploadDone, setUploadDone] = useState<string | null>(null);  // 完成提示
  const [uploadNotice, setUploadNotice] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const jobStatusSeen = useRef<Record<string, string>>({});
  // 任务真实经过时间：前端按 Date.now 每秒自算，不用估算值冒充。
  // key 为 job_id，value 为首次见到该任务的时间戳（毫秒）。
  const jobSeenAt = useRef<Record<string, number>>({});
  const [nowTick, setNowTick] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNowTick(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  // 派生缓存清理：两步确认，translate/figure/thumb 三类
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

  // 是否处于「概览模式」：没有额外限制条件时，按一级学科每类最多 5 篇。
  // 分类（一级学科、二级方向）只是「在哪一类里看」的浏览维度，不解除上限：
  // 选中「自然语言处理」也仍是概览（该类最多 5 篇），不会把整类铺开。
  // 只有关键词/年份/状态/译文/扫描件这类限制条件才展开全部。
  const isBare = !q.trim() && !years.length && !paperStatus
    && hasTranslation === null && isScanned === null;
  const filters = {
    category, subcategory, q, year: years, status: paperStatus,
    hasTranslation, isScanned,
    perCategory: (isBare ? 5 : null) as number | null,
  };

  // 筛选后保持在原地，不要弹回页面顶部。
  // 内容变短时浏览器会把滚动位置截断（看起来就是「跳回最开始的位置」），
  // 这时把视口拉回筛选条下方，让筛选结果直接出现在眼前。
  function restoreScroll(before: number) {
    requestAnimationFrame(() => {
      const maxY = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
      if (before <= maxY) { window.scrollTo(0, before); return; }
      const bar = filterBarRef.current;
      // 吸顶时 rect.top 是视口坐标，加上 scrollY 得到「筛选条当前所在」的
      // 文档坐标；用它把视口留在筛选条处，结果就在它正下方。
      const top = bar ? Math.max(0, bar.getBoundingClientRect().top + window.scrollY - 8) : 0;
      window.scrollTo(0, Math.min(top, maxY));
    });
  }

  async function refresh(silent = false) {
    // 只有「首次加载」才用骨架屏；改筛选条件时保留旧列表、只加一个轻量
    // 「筛选中」提示——骨架屏会把列表整块换掉，内容高度突变，视觉上就是
    // 一次跳屏（用户反馈的「刷新跳屏」根因就在这里）。
    const firstLoad = !silent && firstLoadRef.current;
    if (firstLoad) setLoading(true);
    else if (!silent) setRefreshing(true);
    setLoadErr(null);
    const before = typeof window === "undefined" ? 0 : window.scrollY;
    try {
      const page = await listPapers({ ...filters, limit: 30 });
      setPapers(page.papers);
      setTotal(page.total);
      setTotalAll(page.total_all);
      setPerCategory(page.per_category);
      setCursor(page.next_cursor);
      // 年份选项来自全库（后端 available_years），不随当前筛选变化
      if (page.available_years.length) setAvailableYears(page.available_years);
      // 各分类篇数同理：全库口径，不随当前筛选变化
      setCategoryCounts(page.category_counts || {});
      if (!silent) restoreScroll(before);
    } catch (e) {
      setLoadErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (firstLoad) { setLoading(false); firstLoadRef.current = false; }
      else if (!silent) setRefreshing(false);
    }
  }

  // 换分类或任一筛选条件就重新取第一页。过滤全在服务端（数据库层）做：
  // 前端只加载第一页，纯前端筛选会在 200 篇时漏掉未加载的论文。
  // years 是数组，用 join 后的字符串做依赖，避免每次渲染都触发。
  const yearKey = years.join(",");
  useEffect(() => {    refresh();    setExpanded(null);  },
    [category, subcategory, q, yearKey, paperStatus, hasTranslation, isScanned]);

  // 缓存清理完成后的连带效应：封面 URL 变了要丢缓存，译文没了「双语」徽标要消失。
  async function onCacheCleared(kind: CacheKind) {
    if (kind === "thumbnails") forgetCovers();
    if (kind === "translations") await refresh(true);
  }

  async function loadMore() {
    if (!cursor || loadingMore || loading) return;
    setLoadingMore(true);
    try {
      const page = await listPapers({ ...filters, cursor, limit: 30 });
      setPapers(prev => {
        const seen = new Set(prev.map(p => p.id));
        return [...prev, ...page.papers.filter(p => !seen.has(p.id))];
      });
      setTotal(page.total);
      setTotalAll(page.total_all);
      setCursor(page.next_cursor);
    } catch {
      /* 续页失败不覆盖已展示内容，滚动可以重试 */
    } finally {
      setLoadingMore(false);
    }
  }

  // 一键清空所有筛选，回到「每类最多 5 篇」的概览。
  // 分类不回到固定的「计算机」——回到**论文最多的那个分类**才是用户想看的：
  // 新用户的论文常被分到「其他」或别的学科，硬切到计算机会得到一个空列表，
  // 看起来像「清空筛选把论文弄丢了」。
  function clearFilters() {
    setQInput(""); setQ("");
    const best = Object.keys(categoryCounts)
      .filter(k => (categoryCounts[k] || 0) > 0)
      .sort((a, b) => (categoryCounts[b] || 0) - (categoryCounts[a] || 0))[0];
    setCategory(best || "cs");
    setSubcategory("");
    setYears([]); setPaperStatus(""); setHasTranslation(null); setIsScanned(null);
  }
  // 「清除筛选」按钮的可见性：只看真正的限制条件。一级学科是浏览维度
  //（默认就落在计算机），切换学科不算「筛选」，也不该触发清空。
  const hasFilter = !!(q.trim() || years.length
    || paperStatus || hasTranslation !== null || isScanned !== null);

  // 当前视图之外的分类各有多少篇：用于空态引导（「你的论文在别的分类里」）。
  // 排序按篇数降序，第一个就是最该引导用户去看的分类。
  const otherCatKeys = Object.keys(categoryCounts)
    .filter(k => k !== category && (categoryCounts[k] || 0) > 0)
    .sort((a, b) => (categoryCounts[b] || 0) - (categoryCounts[a] || 0));
  const otherCountTotal = otherCatKeys.reduce((s, k) => s + (categoryCounts[k] || 0), 0);
  const otherCountLabels = otherCatKeys
    .map(k => `${categoryName(k)}（${categoryCounts[k]} 篇）`).join("、");
  // **全库**总篇数：判断「文库是真空的」还是「只是当前分类没有」必须用它。
  // totalAll 是当前分类内的命中数——切到一个空分类时它就是 0，用它判断会
  // 得出「文库还是空的」，于是明明有论文却让用户去上传第一篇（死循环）。
  const libraryTotal = Object.values(categoryCounts)
    .reduce((s, n) => s + (n || 0), 0);
  // 当前分类内确实有论文、但被筛掉了（关键词/年份等）→ 属于「筛选无结果」
  const currentHasPapers = (categoryCounts[category] || 0) > 0;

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
    if (expanded === p.id) { setExpanded(null); setEditCat(null); return; }
    setExpanded(p.id);
    setEditCat(null);
    if (summaries[p.id]) return;
    try {
      const s = await apiJson<Paper>(`/api/papers/${p.id}/summary`);
      setSummaries(prev => ({ ...prev, [p.id]: s }));
    } catch {
      /* 摘要失败只影响展开内容，不影响列表本身 */
    }
  }

  async function changeCategory(id: string, next: string, nextSub: string) {
    const prevRow = papers.find(p => p.id === id);
    const prev = prevRow?.category;
    const prevSub = prevRow?.subcategory;
    const patch = { category: next, subcategory: nextSub,
                    category_source: "manual" as const };
    setPapers(list => list.map(p => p.id === id ? { ...p, ...patch } : p));
    setSummaries(map => map[id] ? { ...map, [id]: { ...map[id], ...patch } } : map);
    try {
      const r = await apiFetch(`/api/papers/${id}/category`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ category: next, subcategory: nextSub }),
      });
      if (!r.ok) {
        const j = await r.json().catch(() => ({} as any));
        throw new Error(j.detail || `HTTP ${r.status}`);
      }
    } catch (e) {
      // 回滚乐观更新，并把原因说清楚
      setPapers(list => list.map(p => p.id === id
        ? { ...p, category: prev, subcategory: prevSub } : p));
      setToast(`分类保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }

  async function reclassify(id: string) {
    try {
      const r = await apiFetch(`/api/papers/${id}/reclassify`, { method: "POST" });
      if (!r.ok) {
        const j = await r.json().catch(() => ({} as any));
        throw new Error(j.detail || `HTTP ${r.status}`);
      }
      const j = await r.json();
      setToast(j.applied
        ? `已重新识别：${j.category}${j.subcategory ? " · " + j.subcategory : ""}（${j.reason}）`
        : "该论文的分类由你手动指定，已保留，未自动覆盖");
      await refresh(true);
    } catch (e) {
      setToast(`识别失败：${e instanceof Error ? e.message : String(e)}`);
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
        forgetCovers([delTarget.id]);
      } else if (clearAll) {
        await apiJson("/api/papers", { method: "DELETE" });
        forgetCovers();
      } else {
        const j = await apiJson<{ results: { id: string; ok: boolean; error?: string }[] }>(
          "/api/papers/batch-delete",
          { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ids }) });
        const failed = j.results.filter(r => !r.ok);
        forgetCovers(failed.map(r => r.id));
        if (failed.length) {
          setPapers(ps => [...ps, ...snapshot.filter(p => failed.some(f => f.id === p.id))]);
          throw new Error(failed.map(f => `${f.id}: ${f.error}`).join("；"));
        }
        forgetCovers(ids);
      }
      setToast(`✓ 已删除 ${ids.length} 篇论文`);
      setDelStep(0); setDelTarget(null); setDelIds(null); setClearAll(false);
      setTimeout(() => setToast(null), 6000);
    } catch (e) {
      setPapers(snapshot);
      setDelErr(errorMessage(e));
    } finally { setDeleting(false); }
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
            // SSE 的 done 事件覆盖所有终态（done / duplicate / failed / canceled），
            // 不能一律报「✓ 已处理完成」——重复与失败必须给出可操作的提示。
            if (view.status === "duplicate") {
              setUploadNotice({ kind: "err",
                text: `⚠ ${view.filename || "论文"} 与库内论文重复，请在「处理中」任务条选择覆盖、并存或不入库` });
            } else if (view.status === "failed") {
              setUploadNotice({ kind: "err",
                text: `✗ ${view.filename || "论文"} 解析失败：${view.message || view.error_code || "未知错误"}` });
            } else if (view.status === "done") {
              setToast(`✓ ${view.filename || "论文"} 已处理完成`);
              setTimeout(() => setToast(null), 6000);
            }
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

  // 上传经同源代理 + 平台网关，大 PDF 可能耗时超过 10s；给受理请求单独更长超时，
  // 避免「后端其实已受理、前端却报失败，刷新后论文又冒出来」的假失败。
  const UPLOAD_TIMEOUT_MS = 120000;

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
        const j = await apiJson<any>("/api/papers/upload",
          { method: "POST", body: fd }, UPLOAD_TIMEOUT_MS);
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
    setUploadNotice({ kind: failures.length ? "err" : "ok",
      text: failures.length
        ? `上传完成：成功 ${accepted} 个，失败 ${failures.length} 个。${failures.slice(0, 2).join("；")}`
        : `✓ 成功上传 ${accepted} 篇论文，正在后台解析，完成后会再次提示` });
    setUploading(false);
    setTimeout(() => setUploadDone(null), 12000);
  }

  async function handleFiles(files: FileList | null) {
    // 致命坑：FileList 是 live 对象，调用方清空 input.value 后它会立即变空，
    // 导致 await 之后 files[0] 变成 undefined —— 正是「Cannot read properties
    // of undefined (reading 'name')」页面崩溃的根因。进入函数先做静态快照。
    const picked = files ? Array.from(files) : [];
    if (!picked.length) return;
    if (picked.length > 1) { await handleBatch(picked); return; }
    const file = picked[0];
    setUploading(true); setDup(null); setDiff(null); setUploadErr(null);
    setUploadDone(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      // 上传受理后立即返回，不再有 for(1800) 阻塞轮询
      const j = await apiJson<any>("/api/papers/upload",
        { method: "POST", body: fd }, UPLOAD_TIMEOUT_MS);
      if (j.status === "ok") {
        setUploadDone(`✓ 已入库：${j.title?.slice(0, 50)}（${j.num_pages} 页，${j.refs_count} 条参考文献）`);
        setUploadNotice({ kind: "ok", text: `✓ 已入库：${j.title?.slice(0, 50)}（${j.num_pages} 页，自动分类：${j.category || "已识别"}）` });
        // 同步入库同样要切到它所在的分类：默认视图（计算机）里可能看不到它。
        if (j.category && j.category !== category) {
          setCategory(j.category);
          setSubcategory("");
          setUploadNotice({ kind: "ok",
            text: `✓ 已入库并归入「${categoryName(j.category)}」，已为你切换到该分类` });
        }
        await refresh(true);
        return;
      }
      if (j.status === "duplicate") { resolveDuplicate(j.job_id, j.duplicate, j.version_diff); return; }
      if (!j.job_id) throw new Error(j.detail || JSON.stringify(j).slice(0, 200));
      setJobs(js => [{ job_id: j.job_id, filename: file.name, status: "queued",
        stage: "上传成功，等待解析", progress: 0, pages_done: 0, pages_total: 0,
        elapsed: 0, error_code: null }, ...js]);
      setUploadDone(`✓ ${file.name} 已受理，任务在上方「处理中」自己跑，可离开页面`);
      setUploadNotice({ kind: "ok", text: `✓ ${file.name} 上传成功，正在后台解析；完成后会再次提示` });
      setTimeout(() => setUploadDone(null), 6000);
    } catch (e) {
      setUploadErr(errorMessage(e));
      setUploadNotice({ kind: "err", text: `✗ ${file.name} 上传失败：${errorMessage(e)}` });
    } finally { setUploading(false); }
  }

  // 重复文献确认：同 arXiv family 让用户选「覆盖 / 并存 / 不入库」。
  // 用页面内真实按钮（不再用浏览器 confirm——沙箱/无头环境会被拦截，用户看不到按钮）。
  function resolveDuplicate(jobId: string | undefined, d: any, diff: any) {
    setDup({ duplicate: d, version_diff: diff, suggestion: d?.suggestion, jobId });
    setDiff(diff);
  }

  /** 重复论文决策：overwrite / keep / skip。
   *  单文件同步返回和任务条异步进入 duplicate 共用同一条提交路径。 */
  async function commitDuplicate(
    jobId: string, action: "overwrite" | "keep" | "skip", d: any,
  ) {
    if (action === "skip") {
      // 不入库：保留旧记录，purge=true 才真正删掉这条待确认任务，刷新后不会重现
      if (jobId) await apiFetch(`/api/jobs/${jobId}?purge=true`,
        { method: "DELETE" }).catch(() => null);
      setDup(null); setDiff(null);
      setJobs(js => js.filter(j => j.job_id !== jobId));
      setUploadErr(null);
      setUploadNotice({ kind: "ok", text: "已保留库内原有论文，本次上传未入库" });
      await refresh(true);
      return;
    }
    if (!jobId) { setUploadErr("任务已过期，请重新上传该文件"); return; }
    if (action === "overwrite" && !d?.paper_id) {
      setUploadErr("库内重复论文信息缺失，请选「并存入库」或重新上传");
      return;
    }
    const fd = new FormData();
    if (action === "overwrite") fd.append("overwrite_id", d.paper_id);
    else fd.append("force", "true");
    setDupBusy(jobId);
    try {
      const r = await apiFetch(`/api/papers/jobs/${jobId}/commit`,
        { method: "POST", body: fd }, UPLOAD_TIMEOUT_MS);
      if (!r.ok) {
        const j = await r.json().catch(() => ({}));
        throw new Error(j.detail || `入库失败（HTTP ${r.status}）`);
      }
      setDup(null); setDiff(null);
      setJobs(js => js.filter(j => j.job_id !== jobId));
      setUploadErr(null);
      setUploadNotice({ kind: "ok", text: action === "overwrite"
        ? "✓ 已用新文件覆盖库内旧记录" : "✓ 已并存入库，可在版本比对中对比" });
      await refresh(true);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setUploadErr(msg);
      setUploadNotice({ kind: "err", text: `✗ 重复确认失败：${msg}` });
    } finally { setDupBusy(null); }
  }

  function decideDuplicate(action: "overwrite" | "keep" | "skip") {
    void commitDuplicate(dup?.jobId || "", action, dup?.duplicate);
  }

  // 出现待确认的重复任务时自动展开「处理中」条，确保三个选择按钮始终可见
  useEffect(() => {
    if (jobsMin && jobs.some(j => j.status === "duplicate")) setJobsMin(false);
  }, [jobs, jobsMin]);

  // 任务终态也要给出可见提示：用户可能早就离开上传区，成功/失败都要能看见
  useEffect(() => {
    for (const j of jobs) {
      const prev = jobStatusSeen.current[j.job_id];
      jobStatusSeen.current[j.job_id] = j.status;
      if (prev === j.status) continue;
      if (j.status === "done") {
        // 上传完成后把视图切到这篇论文实际所在的分类。
        //
        // 为什么必须这么做：文库默认视图是「计算机科学」，而论文是按内容
        // 自动归类的——用户传一篇数学论文会被归到「数学」，默认视图下这篇
        // 论文**根本不出现**，列表看起来还是空的。界面同时提示「已加入文库」，
        // 用户只会得出「上传失败/论文丢了」的结论（这正是「别人用不了」的
        // 真实根因）。切到它所在的分类，等于把「刚传的论文」直接推到眼前。
        const cat = (j.result as any)?.category;
        if (cat && cat !== category) {
          setCategory(cat);
          setSubcategory("");
          setUploadNotice({ kind: "ok",
            text: `✓ ${j.filename || "论文"} 已加入文库（归入「${categoryName(cat)}」），已为你切换到该分类` });
        } else {
          setUploadNotice({ kind: "ok", text: `✓ ${j.filename || "论文"} 解析完成，已加入文库` });
        }
      } else if (j.status === "failed") {
        setUploadNotice({ kind: "err",
          text: `✗ ${j.filename || "论文"} 解析失败：${j.message || j.error_code || "未知错误"}` });
      }
    }
  }, [jobs]);

  return (
    <div className="grid">
      {uploadNotice && (
        <div role={uploadNotice.kind === "err" ? "alert" : "status"}
          style={{ position: "fixed", right: 18, top: 64, zIndex: 90, maxWidth: 420,
            padding: "12px 14px", borderRadius: 10, boxShadow: "0 12px 30px rgba(15,23,42,.18)",
            background: uploadNotice.kind === "err" ? "#fef2f2" : "#ecfdf5",
            border: `1px solid ${uploadNotice.kind === "err" ? "#fecaca" : "#a7f3d0"}`,
            color: uploadNotice.kind === "err" ? "#b91c1c" : "#047857",
            fontSize: 13, lineHeight: 1.6 }}>
          {uploadNotice.text}
          <button type="button" aria-label="关闭提示" onClick={() => setUploadNotice(null)}
            style={{ marginLeft: 12, border: 0, background: "transparent",
              color: "inherit", cursor: "pointer", fontWeight: 700 }}>✕</button>
        </div>
      )}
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
                if (!jobSeenAt.current[j.job_id]) jobSeenAt.current[j.job_id] = Date.now();
                // 真实经过时间：结束时间优先（后端 finished_at），否则用本地时钟此刻。
                const elapsedReal = j.finished_at
                  ? (new Date(j.finished_at).getTime() - jobSeenAt.current[j.job_id]) / 1000
                  : (nowTick - jobSeenAt.current[j.job_id]) / 1000;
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
                        <span title="从任务出现在列表起，按本地时钟真实计时"> · 已用 {Math.max(0, elapsedReal).toFixed(0)}s</span>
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
                      <div style={{ height: 5, borderRadius: 99, background: "#fdf0ea",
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
                    {/* 异步上传解析完成后才判重，重复任务会落到这里；
                        必须在任务条里直接给出「覆盖 / 并存 / 不入库」，否则论文永远卡在待确认。 */}
                    {j.status === "duplicate" && (
                      <div style={{ marginTop: 8, paddingTop: 8,
                        borderTop: "1px dashed var(--line)" }}>
                        {j.duplicate?.title && (
                          <div style={{ fontSize: 12, color: "var(--ink-2)", marginBottom: 6 }}>
                            库内已有：{j.duplicate.title}
                            {j.duplicate.similarity != null
                              && `（相似度 ${(j.duplicate.similarity * 100).toFixed(1)}%）`}
                          </div>
                        )}
                        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                          <button className="btn primary" type="button"
                            style={{ padding: "2px 10px", fontSize: 12 }}
                            disabled={dupBusy === j.job_id}
                            onClick={() => void commitDuplicate(j.job_id, "overwrite", j.duplicate)}>
                            覆盖旧记录（删旧留新）
                          </button>
                          <button className="btn accent" type="button"
                            style={{ padding: "2px 10px", fontSize: 12 }}
                            disabled={dupBusy === j.job_id}
                            onClick={() => void commitDuplicate(j.job_id, "keep", j.duplicate)}>
                            并存入库（两份都留）
                          </button>
                          <button className="btn ghost" type="button"
                            style={{ padding: "2px 10px", fontSize: 12 }}
                            disabled={dupBusy === j.job_id}
                            onClick={() => void commitDuplicate(j.job_id, "skip", j.duplicate)}>
                            不入库（留旧弃新）
                          </button>
                        </div>
                        <div style={{ fontSize: 11.5, color: "var(--ink-3)", marginTop: 6 }}>
                          覆盖＝删掉库内旧版、留下本次新文件；并存＝新旧两份都保留；不入库＝保留库内旧版、丢弃本次上传。
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}

      <section className="card" data-tour="upload">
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
          <div style={{ marginTop: 12, padding: 12, background: "#fdf0ea",
            borderRadius: 8, fontSize: 13, color: "#a35438" }}>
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
        {dup && <DuplicateNotice dup={dup} diff={diff} onDecide={decideDuplicate} />}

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

      <MaintenancePanel onCleared={onCacheCleared} />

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
          <CategoryBar category={category} subcategory={subcategory}
            counts={categoryCounts}
            onSelect={(nextCat, nextSub) => {
              setCategory(nextCat);
              setSubcategory(nextSub);
            }} />

          {/* 库内筛选条：默认每类最多 5 篇概览；切换一级/二级分类仍是概览，
              加关键词/年份/状态/译文/扫描件才看该条件下的全部。
              所有条件都下推到数据库层（API 参数），不在前端已加载数据里筛。 */}
          <div className="lib-filter" ref={filterBarRef} style={{ marginTop: 10 }}>
            <form className="lib-search" onSubmit={(e) => { e.preventDefault(); setQ(qInput); }}>
              <input type="search" value={qInput}
                onChange={(e) => setQInput(e.target.value)}
                placeholder="搜标题 / 作者，回车筛选" aria-label="库内搜索标题或作者" />
              <button className="btn ghost" type="submit">搜索</button>
            </form>
            {/* 年份多选：点开是浮层下拉（同「全部状态」那种原生菜单的观感），
                不撑开筛选条、不占整行；收起时按钮上直接显示已选年份。
                选项来自全库 distinct 年份（后端 available_years），不从当前
                列表里取——那会让人一筛空就再也换不回别的年份。 */}
            <div className="lib-years-wrap">
              <button ref={yearsBtnRef} type="button"
                className={`btn ghost lib-years-toggle${years.length ? " picked" : ""}`}
                aria-expanded={yearsOpen} aria-haspopup="true"
                onClick={toggleYears}>
                年份{years.length > 0
                  && `（${years.slice(0, 2).join("、")}${years.length > 2 ? "…" : ""}）`} ▾
              </button>
              {yearsOpen && (
                <div ref={yearsPanelRef}
                  className={`lib-years-pop${yearsDropUp ? " drop-up" : ""}`}
                  role="group" aria-label="按年份筛选，可多选">
                  <div className="lib-years-pop-title">按年份筛选（可多选）</div>
                  <div className="lib-years-pop-list">
                    {availableYears.map(y => (
                      <button key={y} type="button"
                        className={`year-chip${years.includes(y) ? " on" : ""}`}
                        aria-pressed={years.includes(y)}
                        onClick={() => setYears(prev =>
                          prev.includes(y) ? prev.filter(x => x !== y) : [...prev, y].sort((a, b) => b - a))}>
                        {y}
                      </button>
                    ))}
                  </div>
                  {years.length > 0 && (
                    <button className="btn ghost" type="button" onClick={() => setYears([])}>清空年份</button>
                  )}
                </div>
              )}
            </div>
            <select value={paperStatus} aria-label="按状态筛选"
              onChange={(e) => setPaperStatus(e.target.value)}>
              <option value="">全部状态</option>
              <option value="ready">可阅读</option>
              <option value="processing">处理中</option>
              <option value="failed">失败</option>
              <option value="duplicate">重复</option>
            </select>
            <select value={hasTranslation === null ? "" : String(hasTranslation)}
              aria-label="按译文筛选"
              onChange={(e) => setHasTranslation(e.target.value === "" ? null : e.target.value === "true")}>
              <option value="">译文不限</option>
              <option value="true">有中文译文</option>
              <option value="false">无译文</option>
            </select>
            <select value={isScanned === null ? "" : String(isScanned)}
              aria-label="按扫描件筛选"
              onChange={(e) => setIsScanned(e.target.value === "" ? null : e.target.value === "true")}>
              <option value="">扫描件不限</option>
              <option value="true">含扫描件</option>
              <option value="false">纯文本</option>
            </select>
            {hasFilter && (
              <button className="btn ghost" type="button" onClick={clearFilters}>清除筛选</button>
            )}
            {refreshing && <span className="lib-busy" role="status">筛选中…</span>}
          </div>
          {perCategory !== null && (
            <div className="lib-overview-hint" style={{ marginTop: 8 }}>
              当前为概览模式：每个分类最多显示 {perCategory} 篇（当前范围内共 {totalAll} 篇）。
              在搜索框输入关键词，或选择年份/状态/译文/扫描件，可查看符合条件的全部论文。
            </div>
          )}

          <div className="paper-list" style={{ marginTop: 10 }} data-tour="library">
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
                    <CategoryBadge category={p.category} subcategory={p.subcategory}
                      source={p.category_source} short />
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
                            <div className="row-cat-line cat-strip">
                              <span className="row-cat-label">
                                <TagIcon size={13} /> 分类
                              </span>
                              <CategoryBadge category={full.category}
                                subcategory={full.subcategory}
                                source={full.category_source} />
                              <button className="btn primary cat-btn" type="button"
                                aria-expanded={editCat === p.id}
                                onClick={() => setEditCat(editCat === p.id ? null : p.id)}>
                                <PencilIcon size={13} /> 修改分类
                              </button>
                              <button className="btn accent cat-btn" type="button"
                                title="按标题、摘要与章节重新识别分类；手动指定的分类不会被覆盖"
                                onClick={() => void reclassify(p.id)}>
                                <SparkIcon size={13} /> 重新识别
                              </button>
                              <span className="row-cat-src">
                                {full.category_source === "manual" ? "手动指定"
                                  : full.category_source === "llm" ? "模型判定"
                                  : "关键词规则"}
                                {typeof full.category_confidence === "number"
                                  && full.category_confidence > 0
                                  ? ` · 置信度 ${(full.category_confidence * 100).toFixed(0)}%` : ""}
                              </span>
                            </div>
                            {editCat === p.id && (
                              <div className="row-cat-line" style={{ marginTop: 8 }}>
                                <CategoryEditor
                                  category={full.category}
                                  subcategory={full.subcategory}
                                  papers={papers}
                                  onSave={(cat, sub) => void changeCategory(p.id, cat, sub)}
                                  onDone={() => setEditCat(null)}
                                />
                              </div>
                            )}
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
              <Empty icon="📚"
                title={libraryTotal === 0 ? "文库还是空的"
                  : otherCountTotal > 0 ? `「${categoryName(category)}」下还没有论文`
                  : currentHasPapers ? "该条件下没有论文"
                  : "文库还是空的"}
                desc={libraryTotal === 0
                  ? "上传第一篇 PDF，系统会自动完成版式解析、参考文献抽取、语义去重与自动分类。"
                  : otherCountTotal > 0
                  // 关键：论文其实在别的分类里。必须点名并给出一键跳转，
                  // 否则用户看着空列表会认定「上传没成功 / 论文丢了」。
                  ? `你的文库里有 ${otherCountTotal} 篇论文在其它学科：${otherCountLabels}。点下面的按钮直接过去看。`
                  : currentHasPapers
                  ? "换个学科或方向看看，或放宽年份等筛选条件。"
                  : "上传第一篇 PDF，系统会自动完成版式解析、参考文献抽取、语义去重与自动分类。"}
                action={libraryTotal === 0
                  ? <button className="btn ghost" onClick={() => inputRef.current?.click()}>上传第一篇 PDF</button>
                  : otherCountTotal > 0
                  ? <button className="btn primary"
                    onClick={() => {
                      const target = otherCatKeys[0];
                      if (target) { setCategory(target); setSubcategory(""); }
                    }}>
                    去看「{otherCatKeys[0] ? categoryName(otherCatKeys[0]) : ""}」里的 {otherCountTotal} 篇
                  </button>
                  : <button className="btn ghost" onClick={clearFilters}>清除筛选</button>} />
            )}
          </div>

          <div className="row-count" aria-live="polite">
            已显示 {papers.length} / 共 {total} 篇
            {perCategory !== null && totalAll > total
              ? ` · 当前范围内共 ${totalAll} 篇，加关键词等条件可查看全部` : ""}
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
    </div>
  );
}

function DuplicateNotice({ dup, diff, onDecide }: {
  dup: any; diff: any; onDecide: (a: "overwrite" | "keep" | "skip") => void;
}) {
  const sameFamily = !!dup.duplicate?.same_arxiv_family;
  return (
    <div style={{ marginTop: 12, padding: 14, border: "1px solid var(--warn)",
      background: "#fffbeb", borderRadius: 10 }} role="alertdialog"
      aria-label="重复论文处理">
      <strong>⚠ 检测到重复 / 同系列版本</strong>
      <div style={{ fontSize: 13, marginTop: 6 }}>
        <div>库内已有论文：{dup.duplicate?.title}（v{dup.duplicate?.existing_version ?? "?"}）</div>
        <div>相似度：{((dup.duplicate?.similarity || 0) * 100).toFixed(1)}% · arXiv 同系列：{sameFamily ? "是" : "否"}</div>
        <div><em>{dup.duplicate?.suggestion}</em></div>
      </div>
      {diff && (
        <div style={{ fontSize: 12, marginTop: 8 }}>
          <strong>修订差异摘要：</strong> {diff.summary} · 正文重合度 {((diff.text_similarity || 0) * 100).toFixed(0)}%
          {diff.added_sections?.length > 0 && <div>新增章节：{diff.added_sections.join("、")}</div>}
          {diff.removed_sections?.length > 0 && <div>移除章节：{diff.removed_sections.join("、")}</div>}
        </div>
      )}
      <div style={{ marginTop: 12, display: "flex", flexWrap: "wrap", gap: 8 }}>
        <button className="btn primary" type="button" onClick={() => onDecide("overwrite")}>
          覆盖旧记录（删旧留新）
        </button>
        <button className="btn accent" type="button" onClick={() => onDecide("keep")}>
          并存入库（两份都留）
        </button>
        <button className="btn ghost" type="button" onClick={() => onDecide("skip")}>
          不入库（留旧弃新）
        </button>
      </div>
      <div style={{ fontSize: 12, color: "var(--ink-3)", marginTop: 8 }}>
        {sameFamily
          ? "覆盖＝用新文件替换库内旧记录；并存＝作为独立条目保留（可在版本比对中对比）；不入库＝保留旧记录。"
          : "这是内容重复但非同系列版本：建议并存保留或选择不入库。"}
      </div>
    </div>
  );
}
