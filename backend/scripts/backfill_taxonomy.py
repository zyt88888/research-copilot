"""存量论文分类回填（合并了旧的 backfill_categories.py）。

三种模式
--------
默认（不给范围参数）：只补「缺二级」和「落在其他」的论文。这是升级后最常见的情况——
    老的 7 大类已由 `init_db()` 就地降级成 `cs/<方向>`，不需要再跑；
    但旧规则表只认识计算机关键词，数学/物理/化学论文当时必然进「其他」，值得重跑。
`--all`：全库重跑一遍分类。规则表大改（新学科、新关键词）后用。
`--user <uid>`：只处理一个用户。

安全约定
--------
**默认预演，不写库**；加 `--apply` 才落库。
原先两个脚本一个默认预演、一个默认写库，改数据的脚本里这种不一致迟早出事：
两个脚本名字还都叫 backfill，跑错一个就动了生产库。
`--force` 才会覆盖 `category_source='manual'`（人工改过的分类），默认不碰。

用法
----
    python scripts/backfill_taxonomy.py                  # 预演（缺二级 / 其他）
    python scripts/backfill_taxonomy.py --apply          # 落库
    python scripts/backfill_taxonomy.py --all --apply    # 全库重跑
    python scripts/backfill_taxonomy.py --user <uid>     # 只处理某人
    python scripts/backfill_taxonomy.py --all --apply --force   # 连人工标注也覆盖（慎用）

输出格式：`标题200字 → 旧分类 → 新分类 [source]`
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db                      # noqa: E402
from app.services import classify       # noqa: E402
from app.services.taxonomy import display  # noqa: E402


def _candidates(args) -> list:
    """候选行：--all 取全库，否则只取「其他 / 缺二级」。"""
    cols = ("id, user_id, title, abstract, meta, category, subcategory, "
            "category_source")
    where, params = [], []
    if not args.all:
        where.append("(category='other' OR subcategory IS NULL OR subcategory='')")
    if args.user:
        where.append("user_id=?")
        params.append(args.user)
    sql = f"SELECT {cols} FROM papers"
    if where:
        sql += " WHERE " + " AND ".join(where)
    return db.query(sql, tuple(params))


def main() -> int:
    ap = argparse.ArgumentParser(description="存量论文分类回填（默认预演）")
    ap.add_argument("--user", default="", help="只处理指定 user_id")
    ap.add_argument("--all", action="store_true", help="全库重跑，而不只是其他/缺二级")
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只预演）")
    ap.add_argument("--force", action="store_true", help="覆盖人工标注")
    args = ap.parse_args()

    db.init_db()
    rows = _candidates(args)
    scope = "全库" if args.all else "其他 / 缺二级"
    print(f"候选 {len(rows)} 篇（{scope}）")

    changed = skipped = 0
    moved: Counter = Counter()
    for r in rows:
        if (r["category_source"] or "") == "manual" and not args.force:
            skipped += 1
            continue
        # 先只算不写：预演必须真的不落库，否则「预览」比不预览更危险
        meta = db.loads(r["meta"], {})
        sections = [t for t in (meta.get("toc") or [])[:3] if isinstance(t, str)]
        got = classify.classify_text(r["title"] or "", r["abstract"] or "", sections)
        before = display(r["category"], r["subcategory"])
        after = display(got["category"], got["subcategory"])
        if before == after:
            continue
        changed += 1
        moved[f"{before} → {after}"] += 1
        print(f"  {r['id']}  {before}  →  {after}   [{got['source']}] "
              f"{(r['title'] or '')[:40]}")
        if args.apply:
            classify.apply_to_paper(r["user_id"], r["id"], got, force=args.force)

    print(f"\n改动 {changed} 篇，跳过人工标注 {skipped} 篇"
          + ("（预演，未写库；加 --apply 落库）" if not args.apply else "（已落库）"))
    for k, n in moved.most_common():
        print(f"  {n:>4}  {k}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
