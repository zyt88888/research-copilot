"""两级分类（学科 → 方向）的验收。

覆盖四类风险：
1. **体系自身不自洽**：二级 key 重复、父级写错、`other` 挂方向——这些错会让
   前端筛选条渲染出两个同名项，或者按方向筛出空集。
2. **老数据升级后消失**：改造前 7 大类必须在 `init_db()` 里就地降级成
   `cs/<方向>`，否则升级后 `?category=cs` 一篇都筛不到。
3. **非计算机论文仍归「其他」**：这是用户提出的原始问题，规则表必须能识别
   数学/物理/化学/生物/医学/地球/工程/经济/人文/交叉。
4. **前后端分类名漂移**：`web/lib/taxonomy.ts` 必须与 Python 侧逐字一致。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import db, settings  # noqa: E402
from app.services import classify, taxonomy, store  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    """每个用例一个全新库。

    不能直接用 conftest 的共享库：SQLite 没有「每用例 TRUNCATE」那套（那是 PG
    分支的做法），文件跨轮次留存，`tester@test.local` 第二次跑就撞唯一约束。
    test_authz.py 用的是同一个办法。
    """
    data = tmp_path / "data"
    (data / "users").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(data / "app.db"))
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "USERS_DIR", data / "users")
    db.init_db()
    store.reset_list_cache()
    return data


# ---------------------------------------------------------------------------
# 1. 体系自洽
# ---------------------------------------------------------------------------
def test_disciplines_are_complete():
    """一级学科覆盖理学/工学/医学/人文社科，且「其他」永远在最后。"""
    keys = list(taxonomy.DISCIPLINES_KEYS)
    for must in ("math", "physics", "chemistry", "biology", "medicine",
                 "earth", "engineering", "cs", "economics", "social",
                 "interdisciplinary", "other"):
        assert must in keys, f"缺少一级学科 {must}"
    assert keys[-1] == "other", "「其他」必须在最后，否则筛选条读起来很怪"
    assert taxonomy.DISCIPLINES["other"]["subs"] == {}


def test_subcategory_keys_are_globally_unique():
    """二级 key 全局唯一，`?subcategory=` 才能单参数筛。"""
    seen: dict[str, str] = {}
    for disc, d in taxonomy.DISCIPLINES.items():
        for sub in d["subs"]:
            assert sub not in seen, f"{sub} 同时属于 {seen.get(sub)} 和 {disc}"
            seen[sub] = disc


def test_sub_parent_is_consistent():
    """SUB_PARENT 必须与 DISCIPLINES 的嵌套结构完全对应。"""
    assert set(taxonomy.SUB_PARENT) == set(taxonomy.SUB_LABELS)
    for sub, disc in taxonomy.SUB_PARENT.items():
        assert sub in taxonomy.DISCIPLINES[disc]["subs"]
    assert len(taxonomy.SUB_LABELS) >= 50, "方向太少，等于没做二级"


def test_every_discipline_has_short_name():
    """折叠行徽标用短名，缺一个就会回退到全名把标题挤成两行。"""
    assert set(taxonomy.DISCIPLINE_SHORT) == set(taxonomy.DISCIPLINES)
    for key, short in taxonomy.DISCIPLINE_SHORT.items():
        assert 1 <= len(short) <= 4, f"{key} 的短名「{short}」不适合放进徽标"


# ---------------------------------------------------------------------------
# 2. normalize / 老数据映射
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("legacy,expect", [
    ("ai_ml", ("cs", "ai_ml")),
    ("cv", ("cs", "cv")),
    ("nlp", ("cs", "nlp")),
    ("systems", ("cs", "systems")),
    ("data", ("cs", "data")),
    ("hci", ("cs", "hci")),
    ("other", ("other", "")),
])
def test_legacy_categories_downgrade_to_cs(legacy, expect):
    assert taxonomy.normalize(legacy) == expect


def test_normalize_accepts_sub_only_and_rejects_mismatch():
    assert taxonomy.normalize("", "ai_ml") == ("cs", "ai_ml")
    # 方向与学科不匹配时保留学科、丢掉方向：用户的学科意图仍然有效
    assert taxonomy.normalize("math", "ai_ml") == ("math", "")
    assert taxonomy.normalize("不存在的学科", "") == ("other", "")


def test_legacy_rows_are_migrated_in_place():
    """init_db() 的自动迁移：老行变成 cs/<方向>，且重复跑不出错。"""
    uid = "u_taxonomy_migrate"
    db.execute("DELETE FROM papers WHERE user_id=?", (uid,))
    for pid, cat in (("p_nlp", "nlp"), ("p_cv", "cv"), ("p_other", "other")):
        db.execute("INSERT INTO papers (id,user_id,title,category,subcategory,"
                   "category_source,created_at) VALUES (?,?,?,?,'','rule','')",
                   (pid, uid, pid, cat))
    with db.get_conn() as conn:
        db._migrate_legacy_categories(conn)
    rows = {r["id"]: r for r in db.query(
        "SELECT id,category,subcategory FROM papers WHERE user_id=?", (uid,))}
    assert (rows["p_nlp"]["category"], rows["p_nlp"]["subcategory"]) == ("cs", "nlp")
    assert (rows["p_cv"]["category"], rows["p_cv"]["subcategory"]) == ("cs", "cv")
    assert (rows["p_other"]["category"], rows["p_other"]["subcategory"]) == ("other", "")
    # 幂等：再跑一次不该把 cs 又改一遍
    with db.get_conn() as conn:
        db._migrate_legacy_categories(conn)
    again = db.query("SELECT category,subcategory FROM papers WHERE id='p_nlp'")[0]
    assert (again["category"], again["subcategory"]) == ("cs", "nlp")


# ---------------------------------------------------------------------------
# 3. 规则表覆盖各学科（用户最原始的问题：数学/物理去哪了）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("title,expect_disc", [
    ("A proof of the Riemann hypothesis for zeta functions", "math"),
    ("Convex optimization with duality gaps", "math"),
    ("Entanglement entropy in a superconducting qubit array", "physics"),
    ("Measurement of the Higgs boson coupling with the standard model", "physics"),
    ("Perovskite thin film solar cell with high efficiency", "chemistry"),
    ("Single-cell transcriptomic atlas of the mouse cortex", "biology"),
    ("A randomized controlled trial of statin therapy", "medicine"),
    ("Seismic tomography of the Tibetan plateau crust", "earth"),
    ("Additive manufacturing of titanium lattice structures", "engineering"),
    ("Asset pricing with stochastic volatility and credit risk", "economics"),
    ("Epistemological foundations of scientific realism", "social"),
    ("Scale-free complex network emergence in agent-based models",
     "interdisciplinary"),
])
def test_rule_classifier_covers_every_discipline(title, expect_disc):
    got = classify.rule_classify(title)
    assert got["category"] == expect_disc, \
        f"「{title}」被判成 {taxonomy.display(got['category'], got['subcategory'])}"


def test_cs_subcategory_still_wins_for_cs_papers():
    """加了 10 个学科之后，计算机论文不能反而被别的学科抢走。"""
    got = classify.rule_classify("Attention Is All You Need")
    assert (got["category"], got["subcategory"]) == ("cs", "nlp")


# ---------------------------------------------------------------------------
# 4. 前后端常量同步
# ---------------------------------------------------------------------------
def test_generated_ts_is_in_sync():
    """`web/lib/taxonomy.ts` 必须与 taxonomy.py 完全一致。

    这是唯一能挡住「改了后端忘了重新生成前端」的机制：分类名漂移在界面上
    表现成「筛选条写着 NLP，徽标写着自然语言处理」，很难被发现。
    """
    sys.path.insert(0, str(ROOT / "backend" / "scripts"))
    import gen_taxonomy_ts

    target = ROOT / "web" / "lib" / "taxonomy.ts"
    assert target.exists(), "web/lib/taxonomy.ts 不存在，跑 gen_taxonomy_ts.py"
    have = target.read_text(encoding="utf-8")
    assert have == gen_taxonomy_ts.render(), \
        "web/lib/taxonomy.ts 与 taxonomy.py 不同步，跑 python backend/scripts/gen_taxonomy_ts.py"


# ---------------------------------------------------------------------------
# 5. 接口：字典树、筛选、手工改分类
# ---------------------------------------------------------------------------
def test_categories_endpoint_returns_tree(client):
    r = client.get("/api/papers/categories")
    assert r.status_code == 200
    cats = r.json()["categories"]
    assert len(cats) == len(taxonomy.DISCIPLINES_KEYS)
    assert cats[0]["key"] == "math", "筛选条顺序应与 taxonomy 一致（基础学科在前）"
    by_key = {c["key"]: c for c in cats}
    assert [s["key"] for s in by_key["cs"]["subs"]][:2] == ["ai_ml", "cv"]
    assert by_key["other"]["subs"] == []


@pytest.fixture()
def library(client, user):
    """三篇不同学科/方向的论文，直接落库（不跑解析，接口只关心分类过滤）。"""
    rows = [
        ("lib_nlp", "Attention Is All You Need", "cs", "nlp"),
        ("lib_cv", "Object Detection with Transformers", "cs", "cv"),
        ("lib_math", "Convex Optimization and Duality", "math", "optimization"),
        ("lib_phys", "Quantum Entanglement in Qubits", "physics", "quantum_info"),
    ]
    db.execute("DELETE FROM papers WHERE user_id=?", (user["id"],))
    for pid, title, cat, sub in rows:
        db.execute(
            "INSERT INTO papers (id,user_id,title,category,subcategory,"
            "category_source,category_confidence,num_pages,status,created_at) "
            "VALUES (?,?,?,?,?,'rule',0.8,10,'ready','2026-01-01')",
            (pid, user["id"], title, cat, sub))
    from app.services import store
    store.reset_list_cache(user["id"])
    return rows


def test_list_filters_by_discipline(client, library):
    r = client.get("/api/papers", params={"category": "cs"})
    ids = {p["id"] for p in r.json()["papers"]}
    assert ids == {"lib_nlp", "lib_cv"}


def test_list_filters_by_subcategory(client, library):
    r = client.get("/api/papers", params={"subcategory": "nlp"})
    body = r.json()
    assert [p["id"] for p in body["papers"]] == ["lib_nlp"]
    assert body["papers"][0]["subcategory"] == "nlp"


def test_list_cache_does_not_leak_between_filters(client, library):
    """桶键漏了 subcategory 时，「cs」和「cs+nlp」会共用一份缓存字节。"""
    all_cs = client.get("/api/papers", params={"category": "cs"}).json()["total"]
    only_nlp = client.get("/api/papers", params={"category": "cs",
                                                 "subcategory": "nlp"}).json()["total"]
    assert (all_cs, only_nlp) == (2, 1)


def test_invalid_filter_falls_back_to_all(client, library):
    r = client.get("/api/papers", params={"category": "不存在的学科",
                                          "subcategory": "不存在的方向"})
    assert r.json()["total"] == len(library)


def test_patch_accepts_subcategory_only(client, library):
    r = client.patch("/api/papers/lib_math/category",
                     json={"subcategory": "probability"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["category"], body["subcategory"]) == ("math", "probability")


def test_patch_rejects_cross_discipline_subcategory(client, library):
    """把「数学」配上「自然语言处理」这种矛盾组合必须 400，而不是静默丢弃。"""
    r = client.patch("/api/papers/lib_math/category",
                     json={"category": "math", "subcategory": "nlp"})
    assert r.status_code == 400
    assert "不属于" in r.json()["detail"]


def test_patch_rejects_unknown_discipline(client, library):
    r = client.patch("/api/papers/lib_math/category",
                     json={"category": "alchemy"})
    assert r.status_code == 400
    assert "一级学科" in r.json()["detail"]
