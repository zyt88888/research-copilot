import type { CSSProperties } from "react";

/** 7 个大类的展示名。与后端 `services/classify.py::CATEGORY_LABELS` 一一对应；
 *  前端留一份是为了列表首屏不必等 /api/papers/categories 就能渲染徽标。 */
export const CATEGORY_LABELS: Record<string, string> = {
  ai_ml: "人工智能与机器学习",
  cv: "计算机视觉",
  nlp: "自然语言处理",
  systems: "系统与网络",
  data: "数据与数据库",
  hci: "人机交互与可视化",
  other: "其他",
};

/** 短名用于紧凑行（375px 下长名会把标题挤成两行）。 */
const SHORT: Record<string, string> = {
  ai_ml: "AI/ML",
  cv: "CV",
  nlp: "NLP",
  systems: "系统",
  data: "数据",
  hci: "HCI",
  other: "其他",
};

export default function CategoryBadge({ category, source, short = false }: {
  category?: string | null;
  source?: string | null;
  short?: boolean;
}) {
  const key = category && CATEGORY_LABELS[category] ? category : "other";
  // manual 用实心、自动分类用描边：用户一眼能看出哪些是自己改过的
  const style: CSSProperties = source === "manual"
    ? { background: "var(--badge-manual-bg, #eef2ff)", borderColor: "#c7d2fe",
        color: "#3730a3", fontWeight: 600 }
    : {};
  return (
    <span className={`cat-badge cat-${key}`} style={style}
      title={`${CATEGORY_LABELS[key]}${source === "manual" ? "（手动）"
        : source === "llm" ? "（模型判定）" : "（关键词规则）"}`}>
      {short ? SHORT[key] : CATEGORY_LABELS[key]}
    </span>
  );
}
