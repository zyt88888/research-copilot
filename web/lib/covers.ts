/**
 * 封面（PDF 首页缩略图）的取用与并发闸门。
 *
 * 抽成模块而不是留在页面里，是因为它本来是**模块级全局状态**：缓存在页面里被
 * 删除流程直接 `coverCache.delete(...)`，等于让一个 1100 行的组件知道另一个
 * 模块的内部结构。现在对外只暴露 `loadCover` 与 `forgetCovers` 两个动作，
 * 缓存与队列都是实现细节。
 */
import { apiBase } from "./apiBase";
import { apiFetch } from "./http";

// 全局缩略图 URL 缓存——避免同一 paper_id 重复请求
const coverCache = new Map<string, string>();
const coverPending = new Map<string, Promise<string | null>>();

// 封面请求并发闸门：首屏 N 张卡片不再一次性打满后端，最多同时 4 个请求。
// 视口外的卡片由 IntersectionObserver 拦住，不进入队列。
const COVER_MAX_CONCURRENT = 4;
let coverActive = 0;
const coverQueue: Array<() => void> = [];

function pumpCoverQueue() {
  while (coverActive < COVER_MAX_CONCURRENT && coverQueue.length) {
    const run = coverQueue.shift()!;
    coverActive++;
    run();
  }
}

function withCoverSlot<T>(task: () => Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    coverQueue.push(() => {
      task().then(resolve, reject).finally(() => {
        coverActive--;
        pumpCoverQueue();
      });
    });
    pumpCoverQueue();
  });
}

export async function loadCover(paperId: string): Promise<string | null> {
  if (coverCache.has(paperId)) return coverCache.get(paperId)!;
  if (coverPending.has(paperId)) return coverPending.get(paperId)!;
  const p = withCoverSlot(async () => {
    try {
      const r = await apiFetch(`/api/thumbnails/${paperId}`, { cache: "force-cache" });
      if (!r.ok) return null;
      const j = await r.json();
      const url = j.image_url ? `${apiBase()}${j.image_url}` : null;
      if (url) coverCache.set(paperId, url);
      return url;
    } catch { return null; }
  });
  coverPending.set(paperId, p);
  return p;
}

/** 同步读缓存：命中时卡片可以直接出图，不必先闪一帧骨架屏。 */
export function peekCover(paperId: string): string | undefined {
  return coverCache.get(paperId);
}

/**
 * 丢弃封面缓存：传 id 列表删指定几篇，不传则全清（重建缩略图后必须全清）。
 *
 * 只删 `coverCache`，不动 `coverPending`：URL 是按 paper_id 稳定寻址的，
 * 正在飞的请求完成后把结果写回缓存并不算错；等它回填反而省一次请求。
 */
export function forgetCovers(ids?: string[] | null): void {
  if (!ids) { coverCache.clear(); return; }
  for (const id of ids) if (id) coverCache.delete(id);
}
