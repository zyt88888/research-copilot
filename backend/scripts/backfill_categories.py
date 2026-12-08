"""存量论文分类回填（阶段 A / 任务二 3.3）。

默认 dry-run：只打印每篇会归到哪一类、依据是什么，**不写库**。
加 `--apply` 才落库；`--force` 连人工标注过的（category_source='manual'）也重算。

用法：
    cd backend
    python scripts/backfill_categories.py                 # 预演
    python scripts/backfill_categories.py --apply         # 写入
    python scripts/backfill_categories.py --apply --force # 覆盖人工标注（慎用）

输出格式：`标题 → 类目 (source, confidence)  理由`
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import close_pool, init_db, loads, query  # noqa: E402
from app.services import classify  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="存量论文自动分类回填")
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只预演）")
    ap.add_argument("--force", action="store_true",
                    help="连 category_source='manual' 的也覆盖")
    ap.add_argument("--only-missing", action="store_true",
                    help="只处理 category 为空或 other 的（新库首次回填用）")
    args = ap.parse_args()

    init_db()
    rows = query("SELECT id,title,abstract,meta,category,category_source "
                 "FROM papers ORDER BY created_at DESC")
    if not rows:
        print("库里没有论文，无需回填")
        return 0

    counts: Counter = Counter()
    skipped = 0
    written = 0
    for row in rows:
        if row["category_source"] == "manual" and not args.force:
            skipped += 1
            print(f"[跳过·人工] {row['title'][:60]} → {row['category']}")
            continue
        if args.only_missing and (row["category"] or "other") != "other":
            skipped += 1
            continue
        meta = loads(row["meta"], {})
        sections = [t for t in (meta.get("toc") or [])[:3] if isinstance(t, str)]
        res = classify.classify_text(row["title"] or "", row["abstract"] or "",
                                     sections)
        counts[res["category"]] += 1
        flag = ""
        if args.apply:
            ok = classify.apply_to_paper(row["id"], res, force=args.force)
            written += 1 if ok else 0
            flag = "" if ok else "（未写入）"
        print(f"{row['title'][:60]} → {res['category']}"
              f" ({res['source']}, {res['confidence']}){flag}  {res['reason']}")

    print("\n分类分布：")
    for key, label in classify.CATEGORY_LABELS.items():
        if counts.get(key):
            print(f"  {label:<12} {counts[key]:>3} 篇")
    print(f"\n合计 {len(rows)} 篇：跳过 {skipped}，"
          f"{'写入 ' + str(written) if args.apply else '预演（未写库，加 --apply 生效）'}")
    close_pool()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
