"""检索质量等价性校验（阶段 4 硬约束）。

提示词要求「不得改动检索质量参数」。`store.hybrid_search` 为了性能改过实现
（不再为全部 chunk 构造字典），所以不能只靠「没改常量」自证——必须证明
**同一批查询返回同一批证据块**。

做法：基线（0f76c48）跑一遍固定查询，把 `(query -> top-10 chunk id)` 存成
`data/reports/_retrieval_before.json`；改造后再跑同一批查询逐条比对。

用法（在 backend 目录，默认读演示库 data/app.db）：
    python tests/load/retrieval_equiv.py
    python tests/load/retrieval_equiv.py --baseline ../data/reports/_retrieval_before.json --top-k 10

退出码：0 = 全部一致（或仅有末位并列导致的顺序变化）；1 = 出现集合差异。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services import store  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
DEFAULT_BASELINE = REPO / "data" / "reports" / "_retrieval_before.json"
DEFAULT_OUT = REPO / "data" / "reports" / "_retrieval_after.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--top-k", type=int, default=10)
    args = ap.parse_args()

    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    rows = []
    exact = order_changed = differ = 0

    for query, before in baseline.items():
        want = before["ids"] if isinstance(before, dict) else before
        hits = store.hybrid_search(query, top_k=args.top_k)
        got = [h["chunk_id"] for h in hits]
        top10_before, top10_after = want[:args.top_k], got

        if top10_after == top10_before:
            verdict, exact = "identical", exact + 1
        elif set(top10_after) == set(top10_before):
            verdict, order_changed = "same_set", order_changed + 1
        else:
            verdict, differ = "differ", differ + 1

        overlap = len(set(top10_after) & set(top10_before))
        rows.append({
            "query": query,
            "verdict": verdict,
            "overlap_at_k": overlap,
            "top_k": args.top_k,
            "same_top1": bool(got) and bool(top10_before) and got[0] == top10_before[0],
            "before": top10_before,
            "after": top10_after,
        })
        mark = {"identical": "✅", "same_set": "≈", "differ": "❌"}[verdict]
        print(f"{mark} {query}  重合 {overlap}/{args.top_k}  "
              f"top1 {'一致' if rows[-1]['same_top1'] else '变了'}")

    total = len(rows)
    summary = {
        "baseline": args.baseline,
        "queries": total,
        "identical": exact,
        "same_set": order_changed,
        "differ": differ,
        "all_top1_same": all(r["same_top1"] for r in rows),
        "verdict": "pass" if differ == 0 else "fail",
        "rows": rows,
    }
    Path(args.out).write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\n合计 {total} 条查询：完全一致 {exact}，集合一致仅顺序不同 "
          f"{order_changed}，有差异 {differ}")
    print(f"明细 -> {args.out}")
    return 0 if differ == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
