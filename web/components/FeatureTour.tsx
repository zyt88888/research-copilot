"use client";
/**
 * 首次使用高亮引导：8 步，支持上一步 / 下一步 / 取消。
 * 只在文库首页首次访问时出现，完成后写入 localStorage，不再打扰。
 */
import { useCallback, useEffect, useState } from "react";
import { usePathname } from "next/navigation";

const KEY = "research-copilot-tour-v2";

const STEPS = [
  { sel: '[data-tour="nav"]', title: "① 认识工作区",
    desc: "顶部是全部功能模块：文库、问答、引用图谱、版本比对、Copilot、Agent 和使用手册。随时可以从这里切换。" },
  { sel: '[data-tour="upload"]', title: "② 上传论文",
    desc: "把 PDF 拖到这里或点选文件。系统会自动解析版式、抽取参考文献、检测重复并按内容识别学科分类；成功和失败都会给出提示。" },
  { sel: '[data-tour="library"]', title: "③ 文库与自动分类",
    desc: "每篇论文都标注「学科 · 方向」。展开一行可以修改分类或点「重新识别」；手动改过的分类不会被自动覆盖。" },
  { sel: 'a[href="/chat"]', title: "④ 问答：按学科选论文",
    desc: "问答页先选学科、再选方向，就能逐篇看到完整论文标题。勾选后只在这几篇里检索；不选则检索全库。" },
  { sel: 'a[href="/compare"]', title: "⑤ 版本比对",
    desc: "选两篇论文比较章节结构和正文相似度。左右两个选择器都能按「学科 → 方向 → 论文」逐级挑选，标题完整显示。" },
  { sel: 'a[href="/graph"]', title: "⑥ 引用图谱",
    desc: "点「从文库选取」，勾选论文后必须按「确认选取」才会按所选论文重建图谱；点「取消」不生效。" },
  { sel: 'a[href="/copilot"]', title: "⑦ Copilot 与学术英译",
    desc: "生成大纲、图表与写作建议；「学术英译」里从库内载入摘要时，也支持按学科、方向挑选论文。" },
  { sel: '[data-help-nav]', title: "⑧ 随时查看使用手册",
    desc: "任何操作有疑问，点这里打开悬浮的使用手册卡片，可拖动、调节大小。本引导只出现一次，之后可用「下一步 / 上一步 / 取消」控制。" },
];

type Rect = { left: number; top: number; width: number; height: number };

export default function FeatureTour() {
  const pathname = usePathname();
  const [step, setStep] = useState<number | null>(null);
  const [rect, setRect] = useState<Rect | null>(null);

  useEffect(() => {
    if (pathname !== "/") return;
    let done = false;
    try { done = localStorage.getItem(KEY) === "1"; } catch { /* 隐私模式 */ }
    if (done) return;
    const t = window.setTimeout(() => setStep(0), 900);
    return () => window.clearTimeout(t);
  }, [pathname]);

  const finish = useCallback(() => {
    try { localStorage.setItem(KEY, "1"); } catch { /* 忽略 */ }
    setStep(null);
  }, []);

  useEffect(() => {
    if (step === null) return;
    const measure = () => {
      const el = document.querySelector(STEPS[step].sel);
      if (!el) { setRect(null); return; }
      const r = el.getBoundingClientRect();
      setRect({ left: r.left, top: r.top, width: r.width, height: r.height });
    };
    measure();
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure, true);
    };
  }, [step]);

  useEffect(() => {
    if (step === null) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") finish();
      if (e.key === "ArrowRight") setStep(s => s === null ? null : Math.min(STEPS.length - 1, s + 1));
      if (e.key === "ArrowLeft") setStep(s => s === null ? null : Math.max(0, s - 1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [step, finish]);

  if (step === null) return null;
  const s = STEPS[step];
  const pad = 6;
  const box = rect
    ? { left: Math.max(4, rect.left - pad), top: Math.max(4, rect.top - pad),
        width: Math.min(window.innerWidth - 8, rect.width + pad * 2),
        height: Math.min(window.innerHeight - 8, rect.height + pad * 2) }
    : null;
  const cardTop = box
    ? (box.top + box.height + 16 < window.innerHeight - 180 ? box.top + box.height + 14
        : Math.max(12, box.top - 186))
    : Math.round((window.innerHeight - 180) / 2);

  return (
    <>
      {box && (
        <div aria-hidden style={{ position: "fixed", left: box.left, top: box.top,
          width: box.width, height: box.height, borderRadius: 12,
          boxShadow: "0 0 0 9999px rgba(15,23,42,.58)",
          border: "2px solid #e89076", zIndex: 100, pointerEvents: "none" }} />
      )}
      {!box && <div aria-hidden style={{ position: "fixed", inset: 0,
        background: "rgba(15,23,42,.58)", zIndex: 100 }} />}
      <div role="dialog" aria-modal="true" aria-label="新功能介绍"
        style={{ position: "fixed", left: "50%", top: cardTop, transform: "translateX(-50%)",
          width: "min(440px, calc(100vw - 24px))", zIndex: 101, padding: 18,
          background: "#fff", color: "#0f172a", borderRadius: 14,
          boxShadow: "0 24px 60px rgba(15,23,42,.32)", border: "1px solid #e0e7ff" }}>
        <div style={{ fontSize: 16, fontWeight: 700, marginBottom: 8 }}>{s.title}</div>
        <div style={{ fontSize: 13, lineHeight: 1.7, color: "#475569" }}>{s.desc}</div>
        <div className="row" style={{ justifyContent: "space-between", alignItems: "center", marginTop: 14, gap: 8 }}>
          <span style={{ fontSize: 12, color: "#94a3b8" }}>{step + 1} / {STEPS.length}</span>
          <span className="row" style={{ gap: 6 }}>
            <button className="btn ghost" type="button" disabled={step === 0}
              onClick={() => setStep(v => v === null ? null : Math.max(0, v - 1))}>上一步</button>
            {step === STEPS.length - 1 ? (
              <button className="btn" type="button" onClick={finish}>完成</button>
            ) : (
              <button className="btn" type="button"
                onClick={() => setStep(v => v === null ? null : Math.min(STEPS.length - 1, v + 1))}>下一步</button>
            )}
            <button className="btn ghost" type="button" onClick={finish}>取消</button>
          </span>
        </div>
      </div>
    </>
  );
}
