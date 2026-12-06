import Link from "next/link";

export default function NotFound() {
  return (
    <div className="grid">
      <section className="card" style={{ textAlign: "center", padding: "40px 24px" }}>
        <div style={{ fontSize: 40, lineHeight: 1.2 }}>🔍</div>
        <h2 style={{ margin: "12px 0 6px" }}>页面不存在</h2>
        <p style={{ color: "var(--ink-3)", fontSize: 14, margin: 0 }}>
          链接可能已失效，或论文 id 不正确。
        </p>
        <div className="row" style={{ justifyContent: "center", gap: 10, marginTop: 18 }}>
          <Link className="btn" href="/">返回文库</Link>
          <Link className="btn ghost" href="/chat">去问答</Link>
        </div>
      </section>
    </div>
  );
}
