"use client";
/**
 * 单篇论文卡片：独立 Hook 懒加载封面。
 *
 * 从 `app/page.tsx` 抽出来的原因很实际：它自带 3 个 state、1 个
 * IntersectionObserver、1 个降级路径，塞在页面里既撑大主组件，也让
 * 「封面怎么加载」这件事散落在列表逻辑中间。抽出后页面只负责传 `p`。
 */
import { useEffect, useRef, useState } from "react";

import { loadCover, peekCover } from "../../lib/covers";
import type { Paper } from "../../lib/library";

export default function PaperCard({ p, onDelete, selected, onToggle }: {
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
    let started = false;
    const cached = peekCover(p.id);
    if (cached) { setCoverUrl(cached); setCoverLoading(false); return; }
    const load = () => {
      if (started || !alive) return;
      started = true;
      loadCover(p.id).then(u => {
        if (!alive) return;
        if (u) setCoverUrl(u); else setCoverFailed(true);
        setCoverLoading(false);
      });
    };
    // 视口懒加载：封面进入视口（提前 200px 预热）才发起请求；
    // 视口外的卡片完全不占用请求配额，避免首屏 N 个并发。
    const el = coverRef.current;
    if (typeof IntersectionObserver !== "undefined" && el) {
      const io = new IntersectionObserver((entries) => {
        if (entries.some(e => e.isIntersecting)) { io.disconnect(); load(); }
      }, { rootMargin: "200px" });
      io.observe(el);
      return () => { alive = false; io.disconnect(); };
    }
    // 老浏览器降级：浏览器空闲时加载
    if ("requestIdleCallback" in window) {
      (window as any).requestIdleCallback(load, { timeout: 3000 });
    } else {
      setTimeout(load, 200);
    }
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
    <article className="paper" data-scanned={scanned}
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
