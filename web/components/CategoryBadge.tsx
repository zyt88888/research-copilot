import type { CSSProperties } from "react";
import { categoryName, customText, DISCIPLINE_SHORT, isCustom, normalizeCategory, SUB_LABELS } from "../lib/taxonomy";

/** 分类徽标：折叠行显示学科短名，展开行显示「学科 · 方向」。
 *
 *  中文名来自 `web/lib/taxonomy.ts`（由后端 `taxonomy.py` 生成），不再手写——
 *  改造前这里手抄了一份 7 大类，后端一改就漂移，而且那 7 个是计算机的子方向，
 *  数学/物理论文只能显示「其他」。
 */
export default function CategoryBadge({ category, subcategory, source, short = false }: {
  category?: string | null;
  subcategory?: string | null;
  source?: string | null;
  short?: boolean;
}) {
  const [cat, sub] = normalizeCategory(category, subcategory);
  const full = categoryName(category, subcategory);
  const catShort = isCustom(cat) ? customText(cat) : (DISCIPLINE_SHORT[cat] || full);
  const subLabel = sub ? (isCustom(sub) ? customText(sub) : (SUB_LABELS[sub] || sub)) : "";
  // manual 用实心、自动分类用描边：用户一眼能看出哪些是自己改过的
  const style: CSSProperties = source === "manual"
    ? { background: "var(--badge-manual-bg, #fdf0ea)", borderColor: "#f0d9cf",
        color: "#a35438", fontWeight: 600 }
    : {};
  const reason = source === "manual" ? "（手动）"
    : source === "llm" ? "（模型判定）" : "（关键词规则）";
  return (
    <span className={`cat-badge cat-${cat}`} style={style} title={`${full}${reason}`}>
      {short ? <>{catShort}{sub && (
        <span className="cat-sub"> · {subLabel}</span>
      )}</> : full}
    </span>
  );
}
