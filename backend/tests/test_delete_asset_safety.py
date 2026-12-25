"""删除论文时不得误删同目录其它论文的原 PDF。

回归场景：用户把库内已有的 1409.0473.pdf 再传一次并选「并存入库」，
新记录 path 指向 uploads/{pid}_1409.0473.pdf；随后清除任务/删除新记录，
若路径解析用 endswith(fname) 兜底，就会把演示库原有的 1409.0473.pdf
一并删掉（2026-12-26 实测复现）。
"""
from __future__ import annotations

from app import settings
from app.services import store


def test_strict_resolve_and_remove_never_delete_unrelated_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    up = tmp_path / "uploads"
    up.mkdir()
    original = up / "1409.0473.pdf"
    original.write_bytes(b"%PDF-1.4 original paper")

    meta = {
        "id": "newpid123456",
        "user_id": "u1",
        "filename": "1409.0473.pdf",
        "path": str(up / "newpid123456_1409.0473.pdf"),
    }
    # 新论文自己的 PDF 已被任务清理，strict 路径解析必须返回 None
    assert store.resolve_pdf_path(meta, strict=True) is None
    # 读取兜底也只按精确文件名/{pid}_文件名，不按后缀模糊命中
    assert store.resolve_pdf_path(meta) is None

    store._remove_assets("u1", meta)
    assert original.is_file(), "删除并存论文时误删了库内原论文 PDF"
    assert original.read_bytes() == b"%PDF-1.4 original paper"


def test_strict_resolve_returns_exact_path_without_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    up = tmp_path / "uploads"
    up.mkdir()
    owned = up / "newpid123456_1409.0473.pdf"
    owned.write_bytes(b"%PDF-1.4 new version")
    other = up / "1409.0473.pdf"
    other.write_bytes(b"%PDF-1.4 old version")

    meta = {
        "id": "newpid123456",
        "user_id": "u1",
        "filename": "1409.0473.pdf",
        "path": str(owned),
    }
    assert store.resolve_pdf_path(meta, strict=True) == str(owned)
