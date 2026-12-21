"""生成压测用的 PDF 样本（1MB / 5MB / 20MB）。

为什么不用真实论文：压测要的是「传输体积 + 解析耗时」的稳定分布，
真实论文体积差异大且会把 OCR 拖进关键路径。这里生成 1–2 页正文 +
一段填充流，既保证体积达标，又让解析在百毫秒级完成，不会掩盖接口本身
的耗时。

体积靠追加 PDF 注释填充（`%` 开头，阅读器忽略），不伪造页面内容——
解析出的页数与 chunk 数都是真实的，只是很小。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pymupdf

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# (文件名, 目标体积MB, 页数)
SPECS = [
    ("load_1mb.pdf", 1, 1),
    ("load_5mb.pdf", 5, 1),
    ("load_20mb.pdf", 20, 2),
]


def make(path: Path, target_mb: int, pages: int) -> int:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 100), f"Load Test Sample Page {i + 1}", fontsize=14)
        page.insert_text((72, 130),
                         "Offline load-test fixture. Content is intentionally "
                         "small so parsing stays fast.", fontsize=10)
    doc.save(str(path), garbage=3, deflate=True)
    doc.close()

    target = target_mb * 1024 * 1024
    size = path.stat().st_size
    if size < target:
        # 填充到目标体积：PDF 注释行（以 % 起始）在规范里被忽略，
        # 追加在 %%EOF 之后不会改变页数与文本内容。
        pad_total = target - size
        block = b"\n%" + b"loadtest" * 128  # 每条 1KB+
        with path.open("ab") as f:
            written = 0
            while written < pad_total:
                n = min(len(block), pad_total - written)
                f.write(block[:n])
                written += n
    return path.stat().st_size


def ensure_fixtures() -> dict[str, Path]:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    for name, mb, pages in SPECS:
        p = FIXTURES / name
        if not p.exists() or p.stat().st_size < mb * 1024 * 1024:
            size = make(p, mb, pages)
            print(f"生成 {name}: {size / 1024 / 1024:.1f}MB")
        else:
            print(f"复用 {name}: {p.stat().st_size / 1024 / 1024:.1f}MB")
        out[name] = p
    return out


if __name__ == "__main__":
    files = ensure_fixtures()
    # 自检：生成的文件必须能被重新打开且页数正确，否则压测数据不可信
    for name, p in files.items():
        with pymupdf.open(str(p)) as d:
            print(f"{name} 可打开，页数={d.page_count}，"
                  f"首页文本={d[0].get_text().strip()[:32]!r}")
    sys.exit(0)
