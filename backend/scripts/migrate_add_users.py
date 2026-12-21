"""存量数据归属迁移（提示词 4.10）。

阶段 B 起所有业务表都有 `user_id`，老库里的行是 `user_id=''`（fail-closed：
谁也看不到）。本脚本把它们挂到一个确定的用户名下：

    python -m scripts.migrate_add_users                 # 默认挂到 legacy@local
    python -m scripts.migrate_add_users --owner you@x.com   # 挂到已注册账号
    python -m scripts.migrate_add_users --dry-run        # 只看统计，不写库

演示 / 评测场景（老数据已经挂在不可登录的 legacy@local 上，需要一个能登录的账号）:

    # 一条命令建演示账号并接管全部存量，密码会打印在终端
    python scripts/migrate_add_users.py --owner 15182200051 --create --take-over-legacy

设计要点：
- **幂等**：只处理 `user_id=''` 的行；重复跑不会重复插入，也不会把已经归属
  到别人的数据再搬一次。
- **legacy@local 不可登录**：`is_active=false` + `password_hash='!disabled'`，
  密码校验恒失败。它的作用是「别让老数据变成孤儿」，不是给人用的账号。
- 不搬磁盘文件：老库的 PDF 还在 `data/uploads/`，`store.resolve_pdf_path`
  保留了只读回源，搬几百个 PDF 既慢又容易半途失败。
- **`--create` 只能在运维手里跑**：它绕过邮箱验证码直接建号（脚本本身没有网络
  可达性，只能在服务器 shell 里执行）。密码不传就随机生成并打印一次，绝不落库明文。
"""
from __future__ import annotations

import argparse
import secrets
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


def resolve_owner(account: str | None, create: bool = False,
                  password: str | None = None) -> tuple[str, str]:
    if not account:
        return ensure_legacy_user(), LEGACY_ACCOUNT
    user = auth.find_by_account(account)
    if user:
        return user["id"], user["account"]
    if not create:
        raise SystemExit(f"账号 {account} 不存在，请先注册再迁移"
                         "（或加 --create 直接建号，演示环境用）")
    pw = password or ("Demo" + secrets.token_hex(3) + "!2")
    ok, reason = auth.validate_password(pw)
    if not ok:
        raise SystemExit(f"密码不符合规则：{reason}")
    user = auth.create_user(account, pw, role="researcher",
                            display_name="演示账号", is_active=True)
    print(f"已创建账号 {user['account']}（id={user['id']}）")
    if not password:
        print(f"  初始密码：{pw}")
        print("  只显示这一次。请登录后立即用 PATCH /api/auth/password 修改。")
    return user["id"], user["account"]


def count_orphans(conn) -> dict[str, int]:
    out = {}
    for table in TABLES:
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ''").fetchone()
        out[table] = int(row["n"])
    return out


def take_over_legacy(owner_id: str) -> int:
    """把 legacy@local 名下的数据整体转给 owner，返回转移行数。

    演示库的存量已经归属到 legacy 了（第一次迁移时挂过去的），此时再跑
    `--owner xx` 只会看到「待归属 0 行」。这个函数负责第二种搬法。
    """
    legacy = auth.find_by_account(LEGACY_ACCOUNT)
    if not legacy or legacy["id"] == owner_id:
        return 0
    moved = 0
    with db.get_conn() as conn:
        for table in TABLES:
            cur = conn.execute(
                f"UPDATE {table} SET user_id=? WHERE user_id=?",
                (owner_id, legacy["id"]))
            moved += cur.rowcount or 0
    from app.services import store
    store.forget_user(legacy["id"])
    store.forget_user(owner_id)
    return moved


def main() -> None:
    ap = argparse.ArgumentParser(description="把存量数据挂到指定账号名下")
    ap.add_argument("--owner", help="目标账号（缺省为 legacy@local 系统账号）")
    ap.add_argument("--create", action="store_true",
                    help="目标账号不存在时直接创建（绕过验证码，仅运维/演示用）")
    ap.add_argument("--password", help="配合 --create 指定初始密码；缺省随机生成并打印")
    ap.add_argument("--take-over-legacy", action="store_true",
                    help="把已归属到 legacy@local 的数据整体转给 --owner")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    args = ap.parse_args()

    if args.take_over_legacy and not args.owner:
        raise SystemExit("--take-over-legacy 必须配合 --owner 使用")

    db.init_db()
    with db.get_conn() as conn:
        before = count_orphans(conn)
    total = sum(before.values())
    print("待归属行数：")
    for table, n in before.items():
        print(f"  {table:<16}{n:>8}")
    print(f"  {'合计':<14}{total:>8}")

    if args.dry_run:
        print("--dry-run：未写库。")
        return
    if total == 0 and not args.take_over_legacy:
        print("没有需要归属的存量数据（已是幂等状态）。")
        return

    owner_id, account = resolve_owner(args.owner, create=args.create,
                                      password=args.password)

    if total:
        with db.get_conn() as conn:
            for table in TABLES:
                conn.execute(f"UPDATE {table} SET user_id=? WHERE user_id = ''",
                             (owner_id,))
        print(f"已把未归属的 {total} 行挂到 {account}（{owner_id}）")

    if args.take_over_legacy:
        moved = take_over_legacy(owner_id)
        print(f"已把 legacy@local 名下的 {moved} 行转给 {account}")

    with db.get_conn() as conn:
        after = count_orphans(conn)
    print("剩余未归属：" + str(sum(after.values())))
    # 归属变了，缓存必须失效，否则旧索引里仍然没有这些论文
    from app.services import store
    store.forget_user(owner_id)
    print("已清空该账号的进程内索引缓存。")
    if account != LEGACY_ACCOUNT:
        print(f"用 {account} 登录后即可在自己的文库看到这批文献。")


if __name__ == "__main__":
    main()
