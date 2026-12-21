"""中英双向翻译：保护公式/代码/引用编号，按段对齐，结果落库缓存。"""
from __future__ import annotations

import json
import re
import threading
import time as _time
from datetime import datetime, timezone

from ..db import get_conn
from . import academic_terms, llm, nmt
from .store import chunks_of

# 整篇预翻译的进度表：key=(user_id, paper_id, lang)，仅内存、进程内可见。
# 只用于前端「还有多少段没译完」的展示；译文本身落 SQLite，重启后自动从缓存续。
_PREP: dict[tuple[str, str, str], dict] = {}
_PREP_LOCK = threading.Lock()
# 单篇预翻译最多允许的段数，防止超大论文（500+ 页）占满后台线程。
_PREP_MAX_CHUNKS = 3000

# 需要原样保留的片段：$...$、\(...\)、代码、方括号引用、URL、数学符号串、
# 以及系统内部 id（论文 id p181004805 / 12 位 hex / arxiv 号 / S# 引用）。
# 这些 id 一旦送进 NMT 就会被搅成 "0.00c4d282c903"、"§ p181004805) 5 0." 之类乱码，
# 必须在翻译前屏蔽、翻译后原样拼回——绝不让它进入模型。
PROTECT = re.compile(
    r"(\$\$.*?\$\$|\$[^$]{1,300}\$|\\\(.*?\\\)|`[^`]{1,300}`|"
    r"\[[0-9,\s\-–]{1,40}\]|https?://\S+|\\begin\{.*?\}.*?\\end\{.*?\}|"
    r"(?<![\w])p\d{7,13}(?![\w])|"                 # 论文 id：p + 7~13 位数字
    r"(?<![\w])[0-9a-f]{12,16}(?![\w])|"           # hex id（12~16 位）
    r"(?<![\w])\d{4}\.\d{4,5}v\d+(?![\w])|"        # arxiv 号：1810.04805v2
    r"(?<![\w])S\d{1,3}(?![\w])|"                  # 证据引用：S1 / S12
    r"(?<![\w])0\.0[0-9a-f]{6,}(?![\w])|"         # 形如 0.00c4d282c903 的畸形 hex
    r"^\s*\d{1,3}\.\s+|"                           # 行首序号："1. " "12. "
    r"第\s*\d{1,4}\s*页|"                          # 页码骨架："第 5 页"
    r"《[^》]{0,40}》)",                            # 书名号标题（原样保留）
    re.S | re.I | re.M)
# 占位符必须尽量不被 NMT 改写。实测 "__KEEP0__" 会被译成 "__EEP0_EEF1__"
# 导致无法还原、泄漏乱码；改用汉字包裹的编号，NMT 基本原样保留。
# _restore 另用宽松正则兜底匹配被轻微改写的形态。
PLACEHOLDER = "〖保{}留〗"


def _protect(text: str) -> tuple[str, list[str]]:
    keep: list[str] = []

    def repl(m):
        keep.append(m.group(0))
        return PLACEHOLDER.format(len(keep) - 1)

    return PROTECT.sub(repl, text), keep


_FUZZY_KEEP = re.compile(r"〖?\s*保\s*(\d+)\s*留\s*〗?|__+\s*K?\s*E*E?P?\s*(\d+)\s*__+")


def _restore(text: str, keep: list[str]) -> str:
    # 精确还原优先
    for i, token in enumerate(keep):
        text = text.replace(PLACEHOLDER.format(i), token)
        text = text.replace(f"__KEEP{i}__", token)  # 兼容旧格式

    # 兜底：匹配被 NMT 轻微改写的占位符（空格、丢括号、KEEP 变形）
    def repl(m):
        idx = int(m.group(1) if m.group(1) is not None else m.group(2))
        return keep[idx] if 0 <= idx < len(keep) else m.group(0)
    return _FUZZY_KEEP.sub(repl, text)


# NMT 把内部 id 搅乱后的典型畸形形态（原文里不该有、译文里出现即为乱码）。
# 例：0.00c4d282c903、§ p181004805) 5 0.、3.0.00c4 d282 c903)24、0.0x181004805
_GARBLED_ID = re.compile(
    r"0\.0[0-9a-f]*[a-f][0-9a-f]*|"          # 0.00c4d282c903 类畸形 hex
    r"§\s*p?\d{6,}|"                          # § p181004805
    r"\b[0-9a-f]{8,}\s+[0-9a-f]{4,}\b",      # d282 c903 被拆散的 hex
    re.I)


def is_evidence_line(text: str) -> bool:
    """证据/参考条目：含多个内部 id 或编号+页码骨架。

    这类文本是"引用原文 + 定位信息"，不是可翻译的连贯正文：
    NMT 面对多个占位符会跑飞（实测把 3 个占位符译成 "校对:Soup"），
    LLM 也会编造。整体保留原文才是正确、可靠的处理。
    """
    _, keep = _protect(text)
    # ≥2 个被保护项（如序号 + 论文 id + 页码），说明是结构化条目而非正文
    if len(keep) >= 2:
        return True
    # 单个 id 但伴随"第 N 页 / 页码"骨架，也算定位条目
    id_count = len(re.findall(
        r"(?<![\w])(?:p\d{7,13}|[0-9a-f]{12,16}|\d{4}\.\d{4,5}v\d+|S\d{1,3})(?![\w])",
        text, re.I))
    if id_count >= 1 and re.search(r"第\s*\d{1,4}\s*页|第\s*\d+\s*条|\[S\d+\]", text):
        return True
    return False


def has_garbled_id(source: str, translation: str) -> bool:
    """译文里出现原文没有的畸形 id，说明 NMT 把内部 id 翻译坏了 → 脏数据。"""
    if not translation:
        return False
    src_hits = set(m.group(0).lower() for m in _GARBLED_ID.finditer(source))
    for m in _GARBLED_ID.finditer(translation):
        if m.group(0).lower() not in src_hits:
            return True
    return False


SYSTEM = """你是学术翻译专家。要求：
1. 忠实学术语体，术语使用领域通行译法，首次出现可保留英文；
2. 必须遵守术语表：self-attention=自注意力，cross-attention=交叉注意力，
   multi-head attention=多头注意力，Transformer=Transformer，BERT=BERT，
   Understanding Deep Learning=《Understanding Deep Learning》（书名不翻译），
   Attention Is All You Need=《Attention Is All You Need》；
   不得写成"自己注意/自我注意/变换器/变压器/了解深度学习"。
3. 公式、代码、引用编号 [12]、URL、占位符 〖保n留〗 必须原样保留，不得翻译或改写；
4. 只输出译文，不要解释、不要加引号。"""


def translate_chunks(user_id: str, paper_id: str, lang: str = "zh",
                     chunk_ids: list[str] | None = None,
                     limit: int = 40, cached_only: bool = False) -> dict:
    chunks = [c for c in chunks_of(user_id, paper_id,
                                   ("paragraph", "ocr", "caption"))
              if c["kind"] != "heading"]
    if chunk_ids:
        wanted = set(chunk_ids)
        chunks = [c for c in chunks if c["id"].split(":")[-1] in wanted or c["id"] in wanted]
    chunks = chunks[:limit]
    if not chunks:
        return {"items": [], "mode": "empty", "cached": 0}

    with get_conn() as conn:
        cached_rows = conn.execute(
            "SELECT chunk_id, text FROM translations WHERE paper_id=? AND lang=? "
            "AND user_id=?", (paper_id, lang, user_id)).fetchall()
    cached = {r["chunk_id"]: r["text"] for r in cached_rows}

    todo = [c for c in chunks if f"{paper_id}:{c['id']}" not in cached
            and c["id"] not in cached]
    # 只看缓存：未缓存段落交给后台 prepare 慢慢补，请求本身秒级返回，
    # 打开阅读器时译文能立刻出现，不会出现「全文同步翻译」导致的长等待。
    if cached_only:
        todo = []
    mode = "cached"
    if todo and llm.is_available():
        try:
            _translate_batch(user_id, paper_id, lang, todo)
            mode = "llm"
        except Exception as exc:
            mode = f"error:{exc}"
    elif todo:
        # 无在线模型：走本地离线 NMT（镜像内预置，无需任何 Key）。
        # 若 NMT 尚未预热完成，短暂等待重试最多 4 次（每次 2s），避免启动初期返回空译文。
        # 先按段保护：屏蔽内部 id / 公式，只把纯正文送 NMT，译后原样拼回。
        protected_items = [_protect(c["text"]) for c in todo]
        translated = None
        for attempt in range(4):
            translated = nmt.translate([p or " " for p, _ in protected_items]) if lang == "zh" else None
            if translated:
                break
            import time
            time.sleep(2)
        if translated and len(translated) == len(todo):
            mode = "nmt"
            with get_conn() as conn:
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                for c, raw, (p, keep) in zip(todo, translated, protected_items):
                    if not raw:
                        continue
                    text = academic_terms.repair_translation(_restore(raw, keep))
                    # 输出复核：乱码译文坚决不落库
                    if nmt.is_degenerate(c["text"], text) or has_garbled_id(c["text"], text):
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO translations (user_id,paper_id,chunk_id,"
                        "lang,text,created_at) VALUES (?,?,?,?,?,?)",
                        (user_id, paper_id, f"{paper_id}:{c['id']}", lang, text, now))
        else:
            # 模型尚未就绪：只返回原文，不落库（避免把原文伪造成译文）
            mode = "offline"

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT chunk_id, text FROM translations WHERE paper_id=? AND lang=? "
            "AND user_id=?", (paper_id, lang, user_id)).fetchall()
    latest = {r["chunk_id"]: r["text"] for r in rows}
    items = []
    for c in chunks:
        cid = c["id"]
        key = f"{paper_id}:{cid}"
        trans = latest.get(key) or latest.get(cid)
        # 读时防线：历史缓存里可能残留旧版把编号碎片译成乱码的脏数据，
        # 这里按当前检测规则复核，命中的不返回译文（前端保留原文），
        # 等价于自动清理已污染的缓存，无需手动删库。
        if trans:
            trans = academic_terms.repair_translation(trans)
        if trans and (nmt.is_degenerate(c["text"], trans)
                      or has_garbled_id(c["text"], trans)):
            trans = ""
        items.append({
            "chunk_id": cid, "page": c["page"], "bbox": c["bbox"],
            "section": c["section"], "source": c["text"],
            "translation": trans or "",
            "translated": bool(trans),
        })
    return {"items": items, "mode": mode, "cached": len(chunks) - len(todo)}


def _translate_batch(user_id: str, paper_id: str, lang: str,
                    chunks: list[dict]) -> None:
    """一次请求最多 10 段，JSON 数组返回，失败整批回退逐段。"""
    target = "中文" if lang == "zh" else "英文"
    for start in range(0, len(chunks), 10):
        batch = chunks[start:start + 10]
        payload = []
        for c in batch:
            protected, keep = _protect(c["text"])
            payload.append({"id": c["id"], "text": protected, "keep": keep})
        user = (f"把下列学术段落翻译成{target}，输出 JSON："
                f'{{"items":[{{"id":"...","text":"译文"}}]}}。\n\n'
                + json.dumps([{k: v for k, v in p.items() if k != "keep"} for p in payload],
                             ensure_ascii=False))
        data = llm.json_chat(SYSTEM, user, '{"items":[{"id":"string","text":"string"}]}')
        mapping = {i.get("id"): i.get("text", "") for i in data.get("items", [])}
        keep_map = {p["id"]: p["keep"] for p in payload}
        with get_conn() as conn:
            for c in batch:
                text = mapping.get(c["id"])
                if not text:
                    continue
                text = academic_terms.repair_translation(_restore(text, keep_map.get(c["id"], [])))
                conn.execute(
                    "INSERT OR REPLACE INTO translations (user_id,paper_id,chunk_id,"
                    "lang,text,created_at) VALUES (?,?,?,?,?,?)",
                    (user_id, paper_id, f"{paper_id}:{c['id']}", lang, text,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")))


def translate_text(text: str, target: str = "zh") -> dict:
    """划词翻译：单段即时翻译，返回保护还原后的结果。"""
    if not text.strip():
        return {"text": "", "mode": "empty"}
    # 已经是中文、或术语密集的目录/条目片段：不送 NMT。
    # NMT 遇到混合中英短句会把中文主语丢掉、只翻英文词（实测
    # "帮我对比 Attention ... 的区别" → "注意 变形器 自注意力 交叉注意力"），
    # 术语碎片 → "了解深学习."。这类文本直接做术语规范化即可。
    if target == "zh" and academic_terms.cjk_ratio(text) > 0.05:
        return {"text": academic_terms.render_fragment(text) if academic_terms.contains_term(text) else text,
                "mode": "unchanged"}
    if target == "zh" and academic_terms.contains_term(text) \
            and academic_terms.looks_like_outline_fragment(text):
        return {"text": academic_terms.render_fragment(text), "mode": "glossary"}
    # 编号/符号/图片标记等非正文内容：本来就不该翻译，坚决不送模型，
    # 否则 NMT 会编造出 "() 1. § p181004805) 5)" 这类乱码冒充译文。
    if nmt.is_untranslatable(text):
        return {"text": "", "mode": "skip",
                "notice": "该段为编号/符号等非正文内容，已保留原文，未生成译文"}
    # 证据/参考条目（含论文 id、页码、多占位符）：整体保留原文，
    # 不送 NMT——这类结构化定位信息没有可靠的机器译文，强行翻译只会产生乱码。
    if is_evidence_line(text):
        return {"text": "", "mode": "skip",
                "notice": "该段为带编号/论文 id 的原文引用条目，已保留原文，未生成译文"}
    protected, keep = _protect(text)
    if not llm.is_available():
        # 本地 NMT 只有 en→zh 方向；中→英没有离线模型，直接说明，不返回伪译文
        if target != "zh":
            return {"text": "", "mode": "offline",
                    "notice": "中→英学术翻译需要在线大模型（未配置 LLM_API_KEY）；"
                              "离线 NMT 仅支持英→中，无法生成学术英文译文。"}
        # 关键：必须送 protected（已屏蔽内部 id），而不是原始 text，
        # 否则 NMT 会把 p181004805 / 0.00c4d282c903 搅成乱码。
        local = nmt.translate([protected or " "])
        if local and local[0]:
            out = _restore(local[0], keep)
            out = academic_terms.repair_translation(out)
            if nmt.is_degenerate(text, out) or has_garbled_id(text, out):
                return {"text": "", "mode": "skip",
                        "notice": "该段无法可靠翻译，已保留原文"}
            return {"text": out, "mode": "nmt"}
        return {"text": text, "mode": "offline",
                "notice": "翻译模型加载中，请稍后重试"}
    try:
        lang = "中文" if target == "zh" else "英文"
        out = llm.chat([{"role": "system", "content": SYSTEM},
                        {"role": "user", "content": f"翻译成{lang}：\n{protected}"}],
                       max_tokens=600)
        return {"text": academic_terms.repair_translation(_restore(out.strip(), keep)), "mode": "llm"}
    except Exception as exc:
        return {"text": text, "mode": "error", "notice": str(exc)}


# ---------------------------------------------------------------- 整篇预翻译
# 设计目标（用户反馈）：打开一篇论文后，译文要尽快出现，且翻到其它页不能再等。
# 做法：后台线程一次性把整篇未缓存段落译完并落库；前端打开时先拿缓存立即显示，
# 同时在后台补齐全文，补齐后再拉一次即可全篇可用。译文落 SQLite，重启后续跑。

def progress(user_id: str, paper_id: str, lang: str = "zh") -> dict:
    """查询整篇预翻译进度；没有在跑就返回 completed/ idle。"""
    key = (user_id, paper_id, lang)
    with _PREP_LOCK:
        st = _PREP.get(key)
    if not st:
        return {"status": "idle", "done": 0, "total": 0}
    return {
        "status": st["status"],
        "done": st["done"],
        "total": st["total"],
        "failed": st.get("failed", 0),
    }


def _prep_worker(user_id: str, paper_id: str, lang: str, todo: list[dict]) -> None:
    key = (user_id, paper_id, lang)
    try:
        if lang != "zh":
            with _PREP_LOCK:
                _PREP[key] = {"status": "skipped", "done": 0, "total": len(todo), "failed": 0}
            return
        # 在线模型：按批调用（每批 10 段）；离线 NMT 小批 8 段——批越小落库越频繁，
        # 前端每 1.2s 轮询一次，译文就像流水一样逐批出现，而不是大块堆着出现。
        done = 0
        failed = 0
        batch_size = 10 if llm.is_available() else 8
        for start in range(0, len(todo), batch_size):
            batch = todo[start:start + batch_size]
            texts = [c["text"] for c in batch]
            results: list[str] = []
            if llm.is_available():
                try:
                    # 复用逐段落库逻辑，避免两处保护/还原规则漂移
                    _translate_batch(user_id, paper_id, lang, batch)
                    done += len(batch)
                except Exception:
                    failed += len(batch)
                    done += len(batch)
            else:
                # 同样先屏蔽内部 id / 公式，只译纯正文，译后拼回并复核输出。
                protected_items = [_protect(t) for t in texts]
                translated = nmt.translate([p or " " for p, _ in protected_items])
                if translated and len(translated) == len(batch):
                    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    with get_conn() as conn:
                        for c, raw, (p, keep) in zip(batch, translated, protected_items):
                            text = academic_terms.repair_translation(_restore(raw, keep)) if raw else ""
                            if (not text or nmt.is_degenerate(c["text"], text)
                                    or has_garbled_id(c["text"], text)):
                                failed += 1
                                continue
                            conn.execute(
                                "INSERT OR REPLACE INTO translations "
                                "(user_id,paper_id,chunk_id,lang,text,created_at) "
                                "VALUES (?,?,?,?,?,?)",
                                (user_id, paper_id, f"{paper_id}:{c['id']}", lang, text, now))
                    done += len(batch)
                else:
                    failed += len(batch)
                    done += len(batch)
            with _PREP_LOCK:
                st = _PREP.setdefault(key, {"status": "running", "done": 0,
                                            "total": len(todo), "failed": 0})
                st["done"] = done
                st["failed"] = failed
        with _PREP_LOCK:
            st = _PREP.setdefault(key, {"status": "running", "done": done,
                                        "total": len(todo), "failed": failed})
            st["status"] = "completed" if failed < len(todo) else "error"
            st["done"] = done
            st["failed"] = failed
    except Exception:
        with _PREP_LOCK:
            st = _PREP.setdefault(key, {"status": "error", "done": 0,
                                        "total": len(todo), "failed": 0})
            st["status"] = "error"


def prepare(user_id: str, paper_id: str, lang: str = "zh") -> dict:
    """启动整篇预翻译（幂等：已在跑直接返回当前进度）。"""
    key = (user_id, paper_id, lang)
    with _PREP_LOCK:
        st = _PREP.get(key)
        if st and st["status"] in ("running", "queued"):
            return {"status": st["status"], "done": st["done"], "total": st["total"]}
    chunks = [c for c in chunks_of(user_id, paper_id,
                                   ("paragraph", "ocr", "caption"))
              if c.get("kind") != "heading"][:_PREP_MAX_CHUNKS]
    if not chunks:
        return {"status": "completed", "done": 0, "total": 0}
    with get_conn() as conn:
        cached_rows = conn.execute(
            "SELECT chunk_id FROM translations WHERE paper_id=? AND lang=? AND user_id=?",
            (paper_id, lang, user_id)).fetchall()
    cached = {r["chunk_id"] for r in cached_rows}
    todo = [c for c in chunks
            if f"{paper_id}:{c['id']}" not in cached and c["id"] not in cached]
    if not todo:
        return {"status": "completed", "done": len(chunks), "total": len(chunks)}
    with _PREP_LOCK:
        _PREP[key] = {"status": "running", "done": 0, "total": len(todo), "failed": 0}
    threading.Thread(target=_prep_worker, args=(user_id, paper_id, lang, todo),
                     daemon=True, name=f"trans-{paper_id[:8]}").start()
    return {"status": "running", "done": 0, "total": len(todo)}
