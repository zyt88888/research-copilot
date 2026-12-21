/**
 * 用户自定义学科/方向的本地记忆。
 *
 * 用户在「修改分类」或级联选择器里自行输入过的分支，存进 localStorage，
 * 下次在任何选择器里都能直接从「其他 / 自定义」里看到并复用——
 * 而不是只在恰好有论文落到该分支时才出现。
 */
import { CUSTOM_PREFIX, isCustom } from "./taxonomy";

export type CustomBranches = {
  cats: string[];                    // 自定义学科，落库值（custom:xxx）
  subs: Record<string, string[]>;    // 按学科分组的自定义方向
};

const KEY = "rc-custom-branches";

const EMPTY: CustomBranches = { cats: [], subs: {} };

export function loadBranches(): CustomBranches {
  if (typeof window === "undefined") return EMPTY;
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return EMPTY;
    const obj = JSON.parse(raw);
    return {
      cats: Array.isArray(obj?.cats) ? obj.cats.filter(isCustom) : [],
      subs: obj?.subs && typeof obj.subs === "object" ? obj.subs : {},
    };
  } catch {
    return EMPTY;
  }
}

function save(b: CustomBranches) {
  if (typeof window === "undefined") return;
  try { window.localStorage.setItem(KEY, JSON.stringify(b)); } catch { /* 隐私模式等场景忽略 */ }
}

/** 记住一个自定义学科（落库值形式 custom:xxx）。 */
export function rememberCat(key: string) {
  if (!isCustom(key)) return;
  const b = loadBranches();
  if (!b.cats.includes(key)) { b.cats.push(key); save(b); }
}

/** 记住某学科下的一个自定义方向。 */
export function rememberSub(catKey: string, subKey: string) {
  if (!isCustom(subKey) || !catKey) return;
  const b = loadBranches();
  const list = b.subs[catKey] || (b.subs[catKey] = []);
  if (!list.includes(subKey)) { list.push(subKey); save(b); }
}

/** 自定义分支的显示文本（去掉前缀）。 */
export function branchLabel(key: string): string {
  return key.startsWith(CUSTOM_PREFIX) ? key.slice(CUSTOM_PREFIX.length) : key;
}
