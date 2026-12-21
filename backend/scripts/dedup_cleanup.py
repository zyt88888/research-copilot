#!/usr/bin/env python3
"""清理库内重复论文：默认 dry-run，只打印计划并写 JSON 报告，不动数据。

用法：
    python backend/scripts/dedup_cleanup.py                 # 预演（推荐先看报告）
    python backend/scripts/dedup_cleanup.py --apply         # 真正执行
    python backend/scripts/dedup_cleanup.py --apply --include-broken   # 连解析失败残留一起删

判重优先级：content_hash 完全相同 > 同 arXiv id 同版本 > 标题归一化 + 作者重合
>= 1 > minhash 签名 Jaccard >= 0.9。保留 created_at 最早者；并列时取 chunk 更多者，
仍并列时取 id 字典序更小者。所有删除默认 dry-run，磁盘文件只在 --apply 时清理。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from app.settings import DB_PATH, DATA_DIR  # noqa: E402

REPORT_DIR = DATA_DIR / "reports"


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M")


def _norm_title(title: str | None) -> str:
    t = (title or "").lower()
    t = re.sub(r"[^\w\u4e00-\u9fff]+", "", t)
    return t


def _authors(value: str | None) -> set[str]:
    try:
        data = json.loads(value or "[]")
    except (TypeError, ValueError):
        return set()
    return {_norm_title(str(a)) for a in data if a}


def _signatures(value: str | None) -> set[str]:
    try:
        data = json.loads(value or "[]")
    except (TypeError, ValueError):
        return set()
    return {str(x) for x in data}


def _arxiv_base(value: str | None) -> str | None:
    m = re.match(r"\s*([0-9]{4}\.[0-9]{4,5})(v\d+)?", value or "")
    return f"{m.group(1)}{m.group(2) or ''}" if m else None


def load_papers(conn: sqlite3.Connection) -> list[dict]:
    rows = [dict(r) for r in conn.execute(
        "SELECT rowid,id,title,authors,arxiv_id,content_hash,minhash,num_pages,status,"
        "created_at,path,filename FROM papers")]
    for r in rows:
        r["chunks"] = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE paper_id=?", (r["id"],)).fetchone()[0]
        r["authors_set"] = _authors(r["authors"])
        r["signatures"] = _signatures(r["minhash"])
    # created_at 并列时按 chunk 数、再按真实插入顺序（rowid）决定保留项
    rows.sort(key=lambda r: (r["created_at"] or "", -r["chunks"], r["rowid"]))
    return rows


class UnionFind:
    def __init__(self, ids: list[str]):
        self.p = {i: i for i in ids}

    def find(self, a: str) -> str:
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def build_groups(rows: list[dict]) -> tuple[list[dict], dict[str, str]]:
    """返回 (重复组, 判重依据追溯)。后者仅用于报告，不参与保留决策。"""
    uf = UnionFind([r["id"] for r in rows])
    evidence: dict[str, str] = {}

    def link(a: str, b: str, basis: str) -> None:
        if uf.find(a) != uf.find(b):
            uf.union(a, b)
            evidence.setdefault(basis, f"{a} ↔ {b}")

    by_hash: dict[str, str] = {}
    by_arxiv: dict[str, str] = {}
    by_title: dict[str, str] = {}
    for r in rows:
        h = (r["content_hash"] or "").strip()
        if h:
            if h in by_hash:
                link(by_hash[h], r["id"], "content_hash 完全相同")
            else:
                by_hash[h] = r["id"]
        aid = _arxiv_base(r["arxiv_id"])
        if aid:
            if aid in by_arxiv:
                link(by_arxiv[aid], r["id"], "同 arXiv id 同版本")
            else:
                by_arxiv[aid] = r["id"]
        t = _norm_title(r["title"])
        if len(t) >= 12:
            if t in by_title and r["authors_set"] & rows_by_id[by_title[t]]["authors_set"]:
                link(by_title[t], r["id"], "标题归一化 + 作者重合 ≥ 1")
            else:
                by_title[t] = r["id"]

    # MinHash 签名 Jaccard >= 0.9（不同组之间才比，避免 O(n^2) 放大）
    for i, a in enumerate(rows):
        if not a["signatures"]:
            continue
        for b in rows[i + 1:]:
            if not b["signatures"] or uf.find(a["id"]) == uf.find(b["id"]):
                continue
            inter = len(a["signatures"] & b["signatures"])
            union = len(a["signatures"] | b["signatures"])
            if union and inter / union >= 0.9:
                link(a["id"], b["id"], "minhash 相似度 ≥ 0.9")

    buckets: dict[str, list[dict]] = {}
    for r in rows:
        buckets.setdefault(uf.find(r["id"]), []).append(r)
    groups = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        keep = sorted(members, key=lambda r: (r["created_at"] or "",
                                              -r["chunks"], r["rowid"]))[0]
        groups.append({
            "keep": keep["id"],
            "keep_title": keep["title"][:120],
            "keep_chunks": keep["chunks"],
            "delete": [{"id": r["id"], "title": r["title"][:120],
                        "chunks": r["chunks"], "created_at": r["created_at"]}
                       for r in members if r["id"] != keep["id"]],
            "basis": "content_hash 完全相同" if len({r["content_hash"] for r in members}) == 1
                     and members[0]["content_hash"]
                     else "同 arXiv / 标题作者 / minhash 组合判定",
        })
    return groups, evidence


def disk_targets(row: dict) -> list[Path]:
    out = []
    if row.get("path"):
        out.append(Path(row["path"]))
    out.extend((DATA_DIR / "uploads").glob(f"{row['id']}_*.pdf"))
    out.append(DATA_DIR / "thumbnails" / f"{row['id']}_cover.png")
    out.extend((DATA_DIR / "figures").glob(f"{row['id']}_fig*.png"))
    return [p for p in out if p.is_file()]


def main() -> None:
    ap = argparse.ArgumentParser(description="重复论文清理（默认 dry-run）")
    ap.add_argument("--apply", action="store_true", help="真正执行删除")
    ap.add_argument("--include-broken", action="store_true",
                    help="连 0 chunk 且非 ready 的解析失败残留一起删除")
    args = ap.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = load_papers(conn)
    global rows_by_id  # noqa: PLW0603
    rows_by_id = {r["id"]: r for r in rows}
    groups, evidence = build_groups(rows)

    # 0 chunk 即解析失败残留（本库那篇状态误标为 ready），单独列出，默认不删
    broken = [{"id": r["id"], "title": r["title"][:120], "chunks": r["chunks"],
               "status": r["status"], "content_hash": r["content_hash"]}
              for r in rows if r["chunks"] == 0 or r["status"] != "ready"]

    to_delete = {d["id"] for g in groups for d in g["delete"]}
    if args.include_broken:
        to_delete.update(b["id"] for b in broken)

    files = []
    for pid in to_delete:
        files.extend(disk_targets(rows_by_id[pid]))
    freed = sum(p.stat().st_size for p in files)

    print(f"【模式】{'APPLY 实际执行' if args.apply else 'DRY-RUN 预演，不改动任何数据'}")
    print(f"【论文】before={len(rows)}，识别重复组 {len(groups)}，待删 {len(to_delete)} 篇")
    basis_count: dict[str, int] = {}
    for g in groups:
        basis_count[g["basis"]] = basis_count.get(g["basis"], 0) + 1
        print(f"  · 依据[{g['basis']}] 保留 {g['keep']}（{g['keep_chunks']} chunks）"
              f" → 删除 {[d['id'] for d in g['delete']]}")
    if broken:
        print(f"【解析失败残留】{len(broken)} 篇（默认不删，--include-broken 才删）：")
        for b in broken:
            print(f"  · {b['id']} {b['title']} · {b['chunks']} chunks · status={b['status']}")
    print(f"【磁盘】待清理 {len(files)} 个文件，预计释放 {freed / 1024 / 1024:.2f} MB")

    applied = False
    if args.apply and to_delete:
        applied = True
        with conn:
            for pid in to_delete:
                keep = next((g["keep"] for g in groups
                             if any(d["id"] == pid for d in g["delete"])), None)
                if keep:
                    conn.execute("UPDATE refs SET matched_paper_id=? WHERE matched_paper_id=?",
                                 (keep, pid))
                    conn.execute("UPDATE arxiv_tracks SET paper_id=? WHERE paper_id=?",
                                 (keep, pid))
                for table in ("papers", "chunks", "refs", "translations"):
                    conn.execute(f"DELETE FROM {table} WHERE paper_id=?", (pid,))
        for p in files:
            try:
                p.unlink(missing_ok=True)
            except OSError as exc:
                print(f"  ⚠ 文件清理失败 {p}: {exc}")
    conn.close()

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "apply" if args.apply else "dry-run",
        "applied": applied,
        "before": len(rows),
        "after": len(rows) - len(to_delete) if applied or args.apply else len(rows),
        "duplicates": {"groups": groups, "basis_count": basis_count, "evidence": evidence},
        "broken_not_deleted": [] if args.include_broken else broken,
        "deleted_ids": sorted(to_delete) if applied else [],
        "disk": {"files": [str(p) for p in files], "freed_bytes": freed if applied else 0,
                 "estimated_bytes": freed},
    }
    path = REPORT_DIR / f"dedup_{_now_stamp()}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"【报告】{path}")


if __name__ == "__main__":
    main()
