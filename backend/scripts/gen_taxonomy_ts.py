"""从 `app/services/taxonomy.py` 生成 `web/lib/taxonomy.ts`。

为什么要有生成器
----------------
筛选条和分类徽标需要中文名，而中文名只能有一份真相。让前端在首屏等
`/api/papers/categories` 会多一次往返（而且 401 时筛选条直接空白），
手抄一份又必然漂移。折中：Python 生成 TS，`tests/test_taxonomy.py`
比对磁盘文件与生成结果，谁改了分类忘了重新生成，测试直接红。

用法：
    python scripts/gen_taxonomy_ts.py          # 写入 web/lib/taxonomy.ts
    python scripts/gen_taxonomy_ts.py --check   # 只校验，不写（CI 用）
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.taxonomy import (DISCIPLINE_SHORT, DISCIPLINES,  # noqa: E402
                                    LEGACY_MAP)

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "web" / "lib" / "taxonomy.ts"


def render() -> str:
    lines = [
        "// 由 backend/scripts/gen_taxonomy_ts.py 生成，请勿手改。",
        "// 改分类请改 backend/app/services/taxonomy.py，再跑一次生成器；",
        "// backend/tests/test_taxonomy.py 会校验本文件与 Python 侧一致。",
        "",
        "export type SubCategory = { key: string; label: string };",
        "export type Discipline = {",
        "  key: string; label: string; short: string; subs: SubCategory[];",
        "};",
        "",
        "export const DISCIPLINES: Discipline[] = [",
    ]
    for key, d in DISCIPLINES.items():
        short = DISCIPLINE_SHORT.get(key, d["label"])
        lines.append(
            f'  {{ key: "{key}", label: "{d["label"]}", short: "{short}", subs: [')
        for s, lb in d["subs"].items():
            lines.append(f'    {{ key: "{s}", label: "{lb}" }},')
        lines.append("  ] },")
    lines.append("];")
    lines.append("")
    lines.append("""\
/** 自定义学科/方向：用户自行输入的值以 custom: 前缀落库，展示时去掉前缀。 */
export const CUSTOM_PREFIX = "custom:";
export function isCustom(value?: string | null): boolean {
  return !!value && value.startsWith(CUSTOM_PREFIX);
}
export function customText(value?: string | null): string {
  return isCustom(value) ? (value as string).slice(CUSTOM_PREFIX.length) : "";
}

export const DISCIPLINE_LABELS: Record<string, string> = Object.fromEntries(DISCIPLINES.map(d => [d.key, d.label]));

export const DISCIPLINE_SHORT: Record<string, string> = Object.fromEntries(DISCIPLINES.map(d => [d.key, d.short]));

export const SUB_LABELS: Record<string, string> = Object.fromEntries(
  DISCIPLINES.flatMap(d => d.subs.map(s => [s.key, s.label] as const)));

export const SUB_PARENT: Record<string, string> = Object.fromEntries(
  DISCIPLINES.flatMap(d => d.subs.map(s => [s.key, d.key] as const)));

// 改造前的 7 大类 → [一级, 二级]。仅用于显示老数据，写库走服务端。
export const LEGACY_MAP: Record<string, [string, string]> = {""".rstrip())
    for k, (cat, sub) in LEGACY_MAP.items():
        lines.append(f'  {k}: ["{cat}", "{sub}"],')
    lines.append("""\
};

/** 把任意输入收敛成合法的一级/二级（与服务端 normalize 同语义）。 */
export function normalizeCategory(
  category?: string | null, subcategory?: string | null,
): [string, string] {
  const cat = (category || "").trim();
  const sub = (subcategory || "").trim();
  if (!cat && !sub) return ["other", ""];
  // 自定义学科原样保留；自定义方向仅当学科也是自定义时一并保留。
  if (isCustom(cat)) return [cat, isCustom(sub) ? sub : ""];
  if (!DISCIPLINE_LABELS[cat]) {
    if (LEGACY_MAP[cat]) return LEGACY_MAP[cat];
    if (SUB_PARENT[cat]) return [SUB_PARENT[cat], cat];
    if (isCustom(sub)) return ["other", sub];
    if (SUB_PARENT[sub]) return [SUB_PARENT[sub], sub];
    return ["other", ""];
  }
  if (isCustom(sub)) return [cat, sub];
  if (sub && SUB_PARENT[sub] === cat) return [cat, sub];
  return [cat, ""];
}

/** 落库值 → 输入框展示文本。 */
export function catInputValue(stored?: string | null): string {
  if (isCustom(stored)) return customText(stored);
  return DISCIPLINE_LABELS[stored || ""] || "";
}

/** 落库值 → 方向输入框展示文本。 */
export function subInputValue(stored?: string | null): string {
  if (isCustom(stored)) return customText(stored);
  return SUB_LABELS[stored || ""] || "";
}

/** 学科输入文本 → 落库值：命中预设用 key，否则加 custom: 前缀。 */
export function encodeCatInput(text: string): string {
  const t = (text || "").trim();
  if (!t) return "other";
  const hit = DISCIPLINES.find(d => d.label === t || d.key === t);
  return hit ? hit.key : `${CUSTOM_PREFIX}${t}`;
}

/** 方向输入文本 → 落库值：命中当前学科预设用 key，否则加 custom: 前缀。 */
export function encodeSubInput(catStored: string, text: string): string {
  const t = (text || "").trim();
  if (!t) return "";
  const def = DISCIPLINES.find(d => d.key === catStored);
  const hit = def?.subs.find(s => s.label === t || s.key === t);
  if (hit) return hit.key;
  // 预设学科下的自定义方向仍需 custom: 前缀，服务端 normalize 才会保留。
  return `${CUSTOM_PREFIX}${t}`;
}

/** 展示用全名：「计算机科学 · 自然语言处理」。自定义值去掉前缀显示原文。 */
export function categoryName(category?: string | null,
                              subcategory?: string | null): string {
  const [cat, sub] = normalizeCategory(category, subcategory);
  const base = isCustom(cat) ? customText(cat)
    : (DISCIPLINE_LABELS[cat] || DISCIPLINE_LABELS.other);
  if (!sub) return base;
  const subLabel = isCustom(sub) ? customText(sub) : (SUB_LABELS[sub] || sub);
  return `${base} · ${subLabel}`;
}""".rstrip())
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只校验不写")
    args = ap.parse_args()
    want = render()
    if args.check:
        have = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if have != want:
            print(f"不同步：{TARGET} 需要重新生成", file=sys.stderr)
            return 1
        print("同步")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(want, encoding="utf-8", newline="\n")
    print(f"wrote {TARGET} ({len(want)} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
