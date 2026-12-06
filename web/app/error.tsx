"use client";

export default function ErrorPage({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <div className="grid">
      <section className="card" style={{ textAlign: "center", padding: "40px 24px" }}>
        <div style={{ fontSize: 40, lineHeight: 1.2 }}>⚠️</div>
        <h2 style={{ margin: "12px 0 6px" }}>页面出错了</h2>
        <p style={{ color: "var(--ink-3)", fontSize: 14, margin: 0 }}>
          {error?.message || "发生了未知错误，可以重试或返回文库。"}
        </p>
        <div className="row" style={{ justifyContent: "center", gap: 10, marginTop: 18 }}>
          <button className="btn" onClick={reset}>重试</button>
          <a className="btn ghost" href="/">返回文库</a>
        </div>
        {error?.digest && (
          <div style={{ fontSize: 11, color: "var(--ink-3)", marginTop: 12 }}>
            错误编号：{error.digest}
          </div>
        )}
      </section>
    </div>
  );
}
