"use client";
/**
 * 维护 / 清理派生缓存。
 *
 * 这类「三个按钮 + 两步确认 + 结果提示」的区块留在页面里会连带 4 个 state
 * 和两段 async 一起撑大主组件，而它与列表数据唯一的耦合是「清完译文要刷新」，
 * 所以收成一个只需 `onCleared(kind)` 的组件。
 *
 * 确认框一律走全站统一的 `ConfirmDanger`（两步：先说明影响，再手打「清理」），
 * 不在这里另造内联确认——危险操作每处一种长相，用户就分不清哪一步是真的。
 */
import { useState } from "react";

import ConfirmDanger from "../ConfirmDanger";
import { apiJson, errorMessage } from "../../lib/http";

export type CacheKind = "figures" | "translations" | "thumbnails";

const LABELS: Record<CacheKind, string> = {
  figures: "图表裁剪缓存",
  translations: "中文译文缓存",
  thumbnails: "封面缩略图缓存",
};

export default function MaintenancePanel({ onCleared }: {
  /** 清理成功后通知页面（译文被清空时列表里的「双语」徽标要跟着消失） */
  onCleared?: (kind: CacheKind) => Promise<void> | void;
}) {
  const [kind, setKind] = useState<CacheKind | null>(null);
  const [step, setStep] = useState<0 | 1 | 2>(0);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  function open(k: CacheKind) {
    setKind(k); setStep(1); setErr(null); setMsg(null);
  }

  function close() { setStep(0); setKind(null); setErr(null); }

  async function perform() {
    if (!kind) return;
    setBusy(true); setErr(null);
    try {
      const j = await apiJson<any>(`/api/cache/clear?kind=${kind}`, { method: "POST" });
      const n = j.deleted_rows ?? j.files ?? 0;
      setMsg(`✓ 已清理${LABELS[kind]}：${n}${j.deleted_rows != null ? " 行" : " 个文件"}`);
      setStep(0); setKind(null);
      await onCleared?.(kind);
      setTimeout(() => setMsg(null), 6000);
    } catch (e) {
      setErr(errorMessage(e));
    } finally { setBusy(false); }
  }

  return (
    <section className="card">
      <h3 style={{ marginTop: 0 }}>🧹 维护 / 清理派生缓存</h3>
      <p style={{ color: "var(--ink-3)", fontSize: 12.5 }}>
        缓存均可从原文重建；清理译文会删除库中全部中文译文，需两步确认。
      </p>
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <button className="btn ghost" disabled={busy} onClick={() => open("figures")}>
          清理图表缓存</button>
        <button className="btn ghost" disabled={busy} onClick={() => open("translations")}>
          清理译文缓存</button>
        <button className="btn ghost" disabled={busy} onClick={() => open("thumbnails")}>
          清理封面缓存</button>
      </div>
      {msg && (
        <div style={{ marginTop: 10, fontSize: 12.5, color: "#047857" }}>{msg}</div>
      )}

      {step === 1 && kind && (
        <ConfirmDanger
          title={`清理${LABELS[kind]}？`}
          confirmLabel="继续"
          busy={busy} err={err}
          onCancel={close}
          onConfirm={() => { setErr(null); setStep(2); }}
          detail={<>
            将清理全部{LABELS[kind]}
            {kind === "translations" && "（论文正文与 PDF 不受影响）"}。
            派生数据可按需重建。
          </>}
        />
      )}
      {step === 2 && kind && (
        <ConfirmDanger
          title="最后确认"
          confirmLabel="确认清理"
          requireText="清理"
          busy={busy} err={err}
          onCancel={close}
          onConfirm={perform}
          detail={<>请输入「清理」以确认清理{LABELS[kind]}。</>}
        />
      )}
    </section>
  );
}
