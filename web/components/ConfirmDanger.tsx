"use client";
/** 全站统一的危险操作确认组件：禁止各页面再写 window.confirm。 */
import { useEffect, useState, type ReactNode } from "react";

export default function ConfirmDanger({
  title, detail, requireText, confirmLabel = "确认删除",
  onConfirm, onCancel, busy = false, err = null,
}: {
  title: string;
  detail: ReactNode;
  requireText?: string;
  confirmLabel?: string;
  onConfirm: () => void;
  onCancel: () => void;
  busy?: boolean;
  err?: string | null;
}) {
  const [typed, setTyped] = useState("");
  useEffect(() => { setTyped(""); }, [title, requireText]);
  const ok = !requireText || typed.trim() === requireText;

  return (
    <div role="dialog" aria-modal="true" aria-label={title} onClick={onCancel}
      style={{ position: "fixed", inset: 0, zIndex: 100, background: "rgba(15,23,42,.45)",
        display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }}>
      <div className="card" onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 460, width: "100%", margin: 0, maxHeight: "90dvh", overflow: "auto" }}>
        <h3 style={{ marginTop: 0, fontSize: 17 }}>⚠ {title}</h3>
        <div style={{ fontSize: 13, color: "var(--ink-3)", lineHeight: 1.8 }}>{detail}</div>
        {requireText && (
          <div style={{ marginTop: 12 }}>
            <div style={{ fontSize: 12, marginBottom: 6 }}>
              此操作不可撤销。请输入「{requireText}」以确认：
            </div>
            <input autoFocus value={typed} onChange={(e) => setTyped(e.target.value)}
              placeholder={requireText} style={{ width: "100%" }} />
          </div>
        )}
        {err && <div style={{ marginTop: 10, fontSize: 12, color: "#dc2626" }}>操作失败：{err}</div>}
        <div className="row" style={{ justifyContent: "flex-end", gap: 8, marginTop: 18,
          flexWrap: "wrap" }}>
          <button className="btn ghost" onClick={onCancel} disabled={busy}>取消</button>
          <button className="btn" onClick={onConfirm} disabled={!ok || busy}
            aria-disabled={!ok || busy}
            style={{ background: "#dc2626", borderColor: "#dc2626", color: "#fff",
              opacity: !ok || busy ? 0.55 : 1 }}>
            {busy ? "处理中…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
