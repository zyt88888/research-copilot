"""打竞赛提交包：源码 + 文档 + 演示视频 + 演示数据。

与 v12 的差别：
- **去掉 .git**（124MB）——完整提交历史由 Public GitHub 仓库承担，压缩包里
  再塞一份 .git 只会让包大一倍、还容易让人误以为包内历史才是准的；
- 保留 data/demo（演示库 27MB）与 data/uploads（论文原始 PDF），评审拿到
  就能一键复现演示环境；
- 保留 docs/demo-video-1080p.mp4（35MB，竞赛要求的成片）与
  docs/tech-doc.pdf（技术文档，≤30 页）；
- 排除 node_modules、.next* 构建产物、__pycache__、测试报告等可再生物。

用法：python make-competition-zip.py [版本号]
"""
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "research-copilot")
BASE = "research-copilot"

EXCLUDE_DIR_NAMES = {
    ".git", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "test-results", "playwright-report", ".turbo", "pg",
    "backup", "pw", "cache", "demo_run",
}
EXCLUDE_FILE_SUFFIX = (".pyc", ".pyo", ".tsbuildinfo")
EXCLUDE_REL = (
    "data/app.db-wal", "data/app.db-shm", "data/cache", "data/pw",
    "data/app.db",   # 运行期主库，与仓库一致不进包；演示数据在 data/demo/
)


def excluded_dir(name: str) -> bool:
    return name in EXCLUDE_DIR_NAMES or name.startswith(".next")


def should_skip(rel: str) -> bool:
    for bad in EXCLUDE_REL:
        if rel == bad or rel.startswith(bad + "/"):
            return True
    return rel.endswith(EXCLUDE_FILE_SUFFIX)


def collect():
    items = []
    for root, dirs, files in os.walk(SRC):
        rel_root = os.path.relpath(root, SRC).replace("\\", "/")
        rel_root = "" if rel_root == "." else rel_root
        dirs[:] = [d for d in dirs if not excluded_dir(d)]
        for f in files:
            rel = f"{rel_root}/{f}" if rel_root else f
            if should_skip(rel):
                continue
            items.append((os.path.join(root, f), rel))
    return items


def main() -> None:
    version = sys.argv[1] if len(sys.argv) > 1 else "v13"
    out = os.path.join(ROOT, f"research-copilot_2026-12-22_{version}-competition.zip")
    if os.path.exists(out):
        os.remove(out)
    items = collect()
    total_raw = sum(os.path.getsize(src) for src, _ in items)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for src, rel in items:
            z.write(src, f"{BASE}/{rel}")
    print(f"包: {out}")
    print(f"条目: {len(items)}  原始体积: {total_raw / 1048576:.1f} MB  "
          f"压缩后: {os.path.getsize(out) / 1048576:.1f} MB")


if __name__ == "__main__":
    main()
