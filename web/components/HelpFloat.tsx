"use client";
/**
 * 使用手册悬浮卡片：可拖动标题栏移动、右下角拖拽调节长宽、右上角 × / Esc 关闭。
 * 由导航栏「📖 使用手册」按钮通过 open-help 事件唤起；keep 在任意页面可用。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { HELP_SECTIONS } from "../lib/helpSections";
import { HelpText } from "./HelpText";
import { BookIcon } from "./icons";

type Size = { w: number; h: number };
type Pos = { x: number; y: number };

const MIN_W = 320, MIN_H = 260;

export default function HelpFloat() {
  const [open, setOpen] = useState(false);
  const [size, setSize] = useState<Size>({ w: 720, h: 560 });
  const [pos, setPos] = useState<Pos | null>(null); // null = 居中
  const dragRef = useRef<{ mode: "move" | "resize"; sx: number; sy: number; ox: number; oy: number } | null>(null);
  const cardRef = useRef<HTMLDivElement>(null);

  const close = useCallback(() => setOpen(false), []);

  useEffect(() => {
    const onOpen = () => setOpen(true);
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("open-help", onOpen);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("open-help", onOpen);
      window.removeEventListener("keydown", onKey);
    };
  }, [close]);

  // 打开时按视口给一个安全初始尺寸
  useEffect(() => {
    if (!open) return;
    setSize(s => ({
      w: Math.min(s.w, Math.max(MIN_W, window.innerWidth - 32)),
      h: Math.min(s.h, Math.max(MIN_H, window.innerHeight - 96)),
    }));
  }, [open]);

  const startMove = (e: React.PointerEvent) => {
    if ((e.target as HTMLElement).closest("button")) return;
    const r = cardRef.current?.getBoundingClientRect();
    if (!r) return;
    dragRef.current = { mode: "move", sx: e.clientX, sy: e.clientY, ox: r.left, oy: r.top };
    setPos({ x: r.left, y: r.top });
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
  };

  const startResize = (e: React.PointerEvent) => {
    e.stopPropagation();
    const r = cardRef.current?.getBoundingClientRect();
    if (!r) return;
    dragRef.current = { mode: "resize", sx: e.clientX, sy: e.clientY, ox: r.width, oy: r.height };
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
  };

  const onPointerMove = (e: React.PointerEvent) => {
    const d = dragRef.current;
    if (!d) return;
    if (d.mode === "move") {
      const maxX = window.innerWidth - 120, maxY = window.innerHeight - 48;
      setPos({
        x: Math.max(4, Math.min(maxX, d.ox + e.clientX - d.sx)),
        y: Math.max(4, Math.min(maxY, d.oy + e.clientY - d.sy)),
      });
    } else {
      setSize({
        w: Math.max(MIN_W, Math.min(window.innerWidth - 16, d.ox + e.clientX - d.sx)),
        h: Math.max(MIN_H, Math.min(window.innerHeight - 32, d.oy + e.clientY - d.sy)),
      });
    }
  };

  const endDrag = () => { dragRef.current = null; };

  if (!open) return null;

  const base: React.CSSProperties = {
    position: "fixed", zIndex: 200, display: "flex", flexDirection: "column",
    width: size.w, height: size.h, background: "#fff", color: "var(--ink-1, #0f172a)",
    borderRadius: 14, border: "1px solid var(--line, #e2e8f0)",
    boxShadow: "0 24px 70px rgba(15,23,42,.34)",
    ...(pos ? { left: pos.x, top: pos.y } : { left: "50%", top: "50%", transform: "translate(-50%,-50%)" }),
  };

  return (
    <>
      <div aria-hidden onClick={close}
        style={{ position: "fixed", inset: 0, background: "rgba(15,23,42,.28)", zIndex: 199 }} />
      <div ref={cardRef} role="dialog" aria-modal="true" aria-label="使用手册" style={base}>
        <div onPointerDown={startMove} onPointerMove={onPointerMove} onPointerUp={endDrag}
          style={{ padding: "12px 14px", borderBottom: "1px solid var(--line, #e2e8f0)",
            cursor: "grab", userSelect: "none", display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
          <strong style={{ fontSize: 15, display: "inline-flex", alignItems: "center", gap: 6 }}>
            <span style={{ display: "inline-flex", color: "var(--brand)" }}><BookIcon size={17} /></span>
            使用手册
          </strong>
          <span style={{ fontSize: 11, color: "var(--ink-3, #94a3b8)" }}>拖动标题栏移动 · 右下角调节大小 · Esc 关闭</span>
          <span style={{ flex: 1 }} />
          <button type="button" aria-label="关闭使用手册" onClick={close}
            style={{ border: "none", background: "transparent", cursor: "pointer",
              fontSize: 20, lineHeight: 1, color: "var(--ink-3, #64748b)", padding: "2px 6px" }}>×</button>
        </div>

        <div style={{ flex: 1, overflow: "auto", padding: "6px 18px 18px" }}>
          {HELP_SECTIONS.map(s => (
            <section key={s.id} id={`float-${s.id}`} style={{ paddingTop: 12 }}>
              <h3 style={{ fontSize: 15, margin: "6px 0 8px" }}>{s.title}</h3>
              <ul style={{ margin: 0, paddingLeft: 20, lineHeight: 1.85, fontSize: 13, color: "var(--ink-2, #475569)" }}>
                {s.body.map((line, i) => <li key={i} style={{ marginBottom: 4 }}><HelpText text={line} size={15} /></li>)}
              </ul>
            </section>
          ))}
        </div>

        <div onPointerDown={startResize} onPointerMove={onPointerMove} onPointerUp={endDrag}
          role="separator" aria-label="调节卡片大小"
          title="拖动调节长宽"
          style={{ position: "absolute", right: 2, bottom: 2, width: 20, height: 20,
            cursor: "nwse-resize", userSelect: "none" }}>
          <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden>
            <path d="M7 18 L18 7 M11 18 L18 11 M15 18 L18 15"
              stroke="var(--ink-3, #94a3b8)" strokeWidth="1.5" fill="none" />
          </svg>
        </div>
      </div>
    </>
  );
}
