"use client";
/**
 * 两级分类筛选条：一级是学科，二级是该学科下的方向。
 *
 * 做成纯展示组件（值 + 一个回调），有三个目的：
 * 1. 学科清单只来自 `lib/taxonomy`（由后端 `taxonomy.py` 生成），组件里不写死；
 * 2. 页面不再持有一坨 JSX，筛选与列表加载的逻辑能和「怎么画」分开看；
 * 3. 二级条只在「选中的学科确实有方向」时出现——数学有 5 个方向，
 *    「其他」一个都没有，硬塞一行空条会让人以为点坏了。
 */
import { DISCIPLINES } from "../../lib/taxonomy";

export default function CategoryBar({ category, subcategory, counts, onSelect }: {
  category: string;
  subcategory: string;
  /** 各一级学科的篇数（全库口径）。没传就不显示徽标，组件保持向后兼容。 */
  counts?: Record<string, number>;
  /** (学科, 方向)；切学科时必须把方向重置为空串 */
  onSelect: (category: string, subcategory: string) => void;
}) {
  const active = DISCIPLINES.find(d => d.key === category);
  const subs = active?.subs ?? [];
  const n = (key: string) => counts?.[key] ?? 0;

  return (
    <>
      <div className="cat-bar" role="tablist" aria-label="按学科筛选">
        {/* 一级学科不提供「全部」：文库默认落在计算机（页面初始 category=cs），
            「全部」会让首屏变成一份跨学科的散列表，反而看不清文库里有什么。 */}
        {DISCIPLINES.map(d => (
          <button key={d.key} role="tab" aria-selected={category === d.key}
            className={`cat-tab${category === d.key ? " active" : ""}`}
            title={`${d.label}（${n(d.key)} 篇）`}
            onClick={() => onSelect(d.key, "")}>
            {d.label}
            {/* 篇数徽标：用户上传的论文按内容自动归类，默认视图（计算机）
                里可能看不到刚传的那篇。有了计数，哪一类有几篇一眼可见，
                不用挨个点分类条去试。 */}
            {counts && n(d.key) > 0 && (
              <span className="cat-count" aria-label={`${n(d.key)} 篇`}>{n(d.key)}</span>
            )}
          </button>
        ))}
      </div>
      {/* 二级方向：只有选中的学科有方向时才出现。做成第二行而不是下拉，
          是因为「数学 → 代数/分析/概率」这类三四项的选择，点一下比展开
          下拉再点一下少一步，且当前方向始终可见。 */}
      {subs.length > 0 && (
        <div className="cat-subbar" role="tablist"
          aria-label={`${active?.label || ""}下的方向`}>
          <button role="tab" aria-selected={!subcategory}
            className={`cat-tab sub${!subcategory ? " active" : ""}`}
            onClick={() => onSelect(category, "")}>全部方向</button>
          {subs.map(s => (
            <button key={s.key} role="tab" aria-selected={subcategory === s.key}
              className={`cat-tab sub${subcategory === s.key ? " active" : ""}`}
              onClick={() => onSelect(category, s.key)}>{s.label}</button>
          ))}
        </div>
      )}
    </>
  );
}
