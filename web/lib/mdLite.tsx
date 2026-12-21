import type { ReactNode } from "react";

/**
 * 轻量 Markdown 渲染（纯 React 元素，不用 dangerouslySetInnerHTML，防注入）：
 * 支持 **加粗**、### 标题、- / -- 列表、空行分段。
 * 离线问答 / Agent 结论里的 "**综合结论**"、"-- xxx" 原样星号问题都在这里消化。
 */
function inline(s: string, keyBase: string): ReactNode[] {
  const parts = s.split(/(\*\*[^*\n]+\*\*)/g);
  return parts.map((p, i) =>
    p.startsWith("**") && p.endsWith("**") && p.length > 4
      ? <strong key={`${keyBase}-${i}`}>{p.slice(2, -2)}</strong>
      : <span key={`${keyBase}-${i}`}>{p}</span>
  );
}

export function renderMdLite(text: string): ReactNode[] {
  const lines = (text || "").split("\n");
  const out: ReactNode[] = [];
  let bullets: string[] = [];
  let para: string[] = [];
  let k = 0;

  const flushPara = () => {
    if (!para.length) return;
    const body = para.join("\n");
    out.push(
      <div key={`p-${k++}`} style={{ whiteSpace: "pre-wrap", marginBottom: 10, lineHeight: 1.75 }}>
        {inline(body, `p${k}`)}
      </div>
    );
    para = [];
  };
  const flushBullets = () => {
    if (!bullets.length) return;
    out.push(
      <ul key={`u-${k++}`} style={{ margin: "0 0 10px", paddingLeft: 20 }}>
        {bullets.map((b, i) => (
          <li key={i} style={{ marginBottom: 4, lineHeight: 1.7 }}>{inline(b, `b${k}-${i}`)}</li>
        ))}
      </ul>
    );
    bullets = [];
  };

  for (const raw of lines) {
    const t = raw.trim();
    if (!t) { flushPara(); flushBullets(); continue; }
    const h = t.match(/^#{1,4}\s+(.*)$/);
    if (h) {
      flushPara(); flushBullets();
      out.push(
        <div key={`h-${k++}`} style={{ fontWeight: 700, fontSize: 14.5, margin: "12px 0 6px" }}>
          {inline(h[1], `h${k}`)}
        </div>
      );
      continue;
    }
    const b = t.match(/^(?:--?|[–—*])\s+(.*)$/);
    if (b) { flushPara(); bullets.push(b[1]); continue; }
    flushBullets();
    para.push(raw.trimEnd());
  }
  flushPara(); flushBullets();
  return out;
}
