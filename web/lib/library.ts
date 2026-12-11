/**
 * 文库的数据契约与拉取。
 *
 * 这些类型原先定义在 `app/page.tsx` 里，被卡片、筛选条、删除弹窗共同引用；
 * 页面越长，任何一处改字段都要跨几百行去找。抽出来之后：
 * - 类型只在这里定义一次，组件从 `lib` 引用，不会出现两份不一致的 Paper；
 * - `listPapers` 与页面解耦，能单独在 Node 里测（拼接规则见下方注释）。
 */
import { apiJson } from "./http";

/** 列表行（阶段 A 瘦身后的 9 个字段）。 */
export type Paper = {
  id: string; title: string; year: number | null; num_pages: number;
  created_at: string; status: string;
  category?: string; subcategory?: string;
  category_source?: string; category_confidence?: number;
  is_scanned?: boolean; has_translation?: boolean;
  // 以下字段只有展开行时由 /api/papers/{id}/summary 补齐
  authors?: string[]; venue?: string; arxiv_id?: string | null;
  abstract?: string; abstract_short?: string;
  page_flags?: Record<number, string>;
};

export type PaperPage = {
  papers: Paper[]; total: number; limit: number; next_cursor: string | null;
};

export async function listPapers(opts: {
  category?: string; subcategory?: string;
  cursor?: string; limit?: number;
} = {}): Promise<PaperPage> {
  const qs = new URLSearchParams();
  qs.set("limit", String(opts.limit ?? 30));
  if (opts.category && opts.category !== "all") qs.set("category", opts.category);
  // 二级只在选了一级时才带：单独按方向筛会让「全部」下突然只剩一个方向，
  // 用户点「全部」的预期是「不筛」，不是「筛得更细」
  if (opts.subcategory) qs.set("subcategory", opts.subcategory);
  if (opts.cursor) qs.set("cursor", opts.cursor);
  const j = await apiJson<PaperPage>(`/api/papers?${qs.toString()}`);
  return {
    papers: j.papers || [], total: j.total ?? 0,
    limit: j.limit ?? 30, next_cursor: j.next_cursor ?? null,
  };
}

/** 列表行的状态标签：只保留用户能理解的四种，其余归为「处理中」。 */
export function statusLabel(status?: string): string {
  switch (status) {
    case "ready": return "可阅读";
    case "processing": return "处理中";
    case "failed": return "失败";
    case "duplicate": return "重复";
    default: return "处理中";
  }
}
