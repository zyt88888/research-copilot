"""存量数据归属迁移（提示词 4.10）。

阶段 B 起所有业务表都有 `user_id`，老库里的行是 `user_id=''`（fail-closed：
谁也看不到）。本脚本把它们挂到一个确定的用户名下：

    python -m scripts.migrate_add_users                 # 默认挂到 legacy@local
    python -m scripts.migrate_add_users --owner you@x.com   # 挂到已注册账号
    python -m scripts.migrate_add_users --dry-run        # 只看统计，不写库

设计要点：
- **幂等**：只处理 `user_id=''` 的行；重复跑不会重复插入，也不会把已经归属
  到别人的数据再搬一次。
- **legacy@local 不可登录**：`is_active=false` + `password_hash='!disabled'`，
  密码校验恒失败。它的作用是「别让老数据变成孤儿」，不是给人用的账号。
- 不搬磁盘文件：老库的 PDF 还在 `data/uploads/`，`store.resolve_pdf_path`
  保留了只读回源，搬几百个 PDF 既慢又容易半途失败。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import auth, db  # noqa: E402

LEGACY_ACCOUNT = "legacy@local"

# 有 user_id 的业务表。track_runs 只记运行历史，无关紧要不搬。
TABLES = ("papers", "chunks", "refs", "translations", "runs", "jobs",
          "arxiv_tracks", "graph_cache", "feedback")


def ensure_legacy_user() -> str:
    user = auth.find_by_account(LEGACY_ACCOUNT)
    if user:
        return user["id"]
    user = auth.create_user(LEGACY_ACCOUNT, None, role="other",
                            display_name="存量文献（系统账号）",
                            is_active=False)
    print(f"已创建系统账号 {LEGACY_ACCOUNT}（is_active=false，不可登录）")
    return user["id"]


def resolve_owner(account: str | None) -> tuple[str, str]:
    if not account:
        return ensure_legacy_user(), LEGACY_ACCOUNT
    user = auth.find_by_account(account)
    if not user:
        raise SystemExit(f"账号 {account} 不存在，请先注册再迁移")
    return user["id"], user["account"]


def count_orphans(conn) -> dict[str, int]:
    out = {}
    for table in TABLES:
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ''").fetchone()
        out[table] = int(row["n"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="把存量数据挂到指定账号名下")
    ap.add_argument("--owner", help="目标账号（缺省为 legacy@local 系统账号）")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    args = ap.parse_args()

    db.init_db()
    with db.get_conn() as conn:
        before = count_orphans(conn)
    total = sum(before.values())
    print("待归属行数：")
    for table, n in before.items():
        print(f"  {table:<16}{n:>8}")
    print(f"  {'合计':<14}{total:>8}")
    if total == 0:
        print("没有需要归属的存量数据（已是幂等状态）。")
        return
    if args.dry_run:
        print("--dry-run：未写库。")
        return

    owner_id, account = resolve_owner(args.owner)
    with db.get_conn() as conn:
        for table in TABLES:
            conn.execute(f"UPDATE {table} SET user_id=? WHERE user_id = ''",
                         (owner_id,))
    with db.get_conn() as conn:
        after = count_orphans(conn)
    print(f"已把 {total} 行挂到 {account}（{owner_id}）")
    print("剩余未归属：" + str(sum(after.values())))
    # 归属变了，缓存必须失效，否则旧索引里仍然没有这些论文
    from app.services import store
    store.forget_user(owner_id)
    print("已清空该账号的进程内索引缓存。")


if __name__ == "__main__":
    main()
