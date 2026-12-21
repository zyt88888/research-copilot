"""论文分类体系：两级（学科 → 方向），单一事实来源。

为什么从「7 个大类」改成两级
---------------------------
最初的 7 个类目（AI/ML、CV、NLP、系统、数据、HCI、其他）本质是**计算机科学的
子方向**，把它们当大类会直接把数学、物理、化学、生物、医学全塞进「其他」——
一个数学论文库的筛选条上，所有论文都显示「其他」，这个筛选等于没有。

现在的结构：
- **一级 = 学科**（12 个），回答「这是哪个领域的论文」；
- **二级 = 方向**（可选），回答「在这个领域里具体做什么」。

历史数据的兼容
--------------
老的 7 个 key 全部降级为 `cs` 下的二级方向（见 `LEGACY_MAP`），
`migrate_taxonomy.py` 一次性改写；改写前后论文总数不变，只是多了一级归属。
没有二级的论文 `subcategory=''`，前端只显示学科名——不强迫每篇都归到方向，
因为跨方向的研究（比如「用扩散模型做分子生成」）硬塞进某一格反而更错。

键名约定
--------
- 一级 key 用学科英文短名：`math` / `physics` / `cs` …
- 二级 key 全局唯一（不带学科前缀），这样 `?subcategory=ai_ml` 一个参数就能筛，
  不必再拼 `cs:ai_ml`；重复的二级名（如「优化」在数学和运筹里都有）刻意用了
  不同的 key（`optimization` vs `operations`），避免歧义。
"""
from __future__ import annotations

# 一级学科 → (中文名, {二级 key: 中文名})
# 顺序即前端筛选条的展示顺序：基础学科在前，应用与交叉在后，「其他」永远最后。
DISCIPLINES: dict[str, dict] = {
    "math": {
        "label": "数学",
        "subs": {
            "algebra": "代数与数论",
            "analysis": "分析与几何",
            "probability": "概率与统计",
            "optimization": "优化与控制论",
            "numerical": "计算数学",
            "logic": "逻辑与基础",
        },
    },
    "physics": {
        "label": "物理与天文",
        "subs": {
            "condensed": "凝聚态物理",
            "hep": "粒子与场论",
            "quantum_info": "量子信息",
            "amo": "光学与原子分子",
            "astro": "天体与宇宙学",
            "plasma": "等离子体与流体",
        },
    },
    "chemistry": {
        "label": "化学与材料",
        "subs": {
            "organic": "有机化学",
            "inorganic": "无机与分析化学",
            "physical_chem": "物理化学",
            "materials": "材料科学",
            "polymer": "高分子与软物质",
        },
    },
    "biology": {
        "label": "生命科学",
        "subs": {
            "mol_cell": "分子与细胞生物学",
            "genetics": "遗传与基因组",
            "neuro": "神经科学",
            "ecology": "生态与进化",
            "micro_immuno": "微生物与免疫",
        },
    },
    "medicine": {
        "label": "医学与健康",
        "subs": {
            "clinical": "临床医学",
            "imaging": "医学影像",
            "public_health": "公共卫生与流行病",
            "bioinfo": "生物信息与组学",
            "pharma": "药学与药理",
        },
    },
    "earth": {
        "label": "地球与环境",
        "subs": {
            "geology": "地质与地球物理",
            "atmosphere": "大气与气候",
            "ocean": "海洋科学",
            "environment": "环境科学",
            "geoinfo": "遥感与地理信息",
        },
    },
    "engineering": {
        "label": "工程与技术",
        "subs": {
            "mechanical": "机械与制造",
            "electrical": "电气与电子",
            "energy": "能源与动力",
            "civil": "土木与建筑",
            "aerospace": "航空航天",
            "automation": "自动化与控制",
        },
    },
    "cs": {
        "label": "计算机科学",
        # 这 6 个就是改造前的「7 大类」去掉 other，历史数据原样落到这里
        "subs": {
            "ai_ml": "人工智能与机器学习",
            "cv": "计算机视觉",
            "nlp": "自然语言处理",
            "systems": "系统与网络",
            "data": "数据与数据库",
            "hci": "人机交互与可视化",
            "security": "安全与隐私",
            "se": "软件工程",
        },
    },
    "economics": {
        "label": "经济与管理",
        "subs": {
            "micro": "微观经济学",
            "macro": "宏观与货币",
            "finance": "金融学",
            "operations": "运筹与运营管理",
            "management": "工商管理",
        },
    },
    "social": {
        "label": "人文与社会科学",
        "subs": {
            "philosophy": "哲学",
            "history": "历史与考古",
            "literature": "语言与文学",
            "sociology": "社会学与政治学",
            "education": "教育与心理学",
            "law": "法学",
        },
    },
    "interdisciplinary": {
        "label": "交叉学科",
        "subs": {
            "complex": "复杂系统与网络科学",
            "scicomp": "科学计算与仿真",
            "bioeng": "生物医学工程",
            "quantum_tech": "量子技术",
            "ai4science": "AI for Science",
        },
    },
    "other": {
        "label": "其他",
        "subs": {},
    },
}

DISCIPLINE_LABELS: dict[str, str] = {k: v["label"] for k, v in DISCIPLINES.items()}
DISCIPLINES_KEYS: tuple[str, ...] = tuple(DISCIPLINES)

# 自定义学科/方向：用户可自行输入分类名。为了不和预设 key 冲突、也不破坏
# `category in DISCIPLINES` 这类判断，落库时用 `custom:` 前缀标记，展示时去掉。
CUSTOM_PREFIX = "custom:"


def is_custom(value: str | None) -> bool:
    return bool(value) and value.startswith(CUSTOM_PREFIX)


def custom_text(value: str | None) -> str:
    return value[len(CUSTOM_PREFIX):] if is_custom(value) else ""

# 短名：375px 的折叠行里全名会把标题挤成两行，徽标只显示短名。
# 「物理与天文 → 物理」「人文与社会科学 → 人文」这类截断都手写，
# 不做字符串裁剪——中文按字数截会截出「人文与社」这种半截词。
DISCIPLINE_SHORT: dict[str, str] = {
    "math": "数学",
    "physics": "物理",
    "chemistry": "化学",
    "biology": "生物",
    "medicine": "医学",
    "earth": "地球",
    "engineering": "工程",
    "cs": "计算机",
    "economics": "经管",
    "social": "人文",
    "interdisciplinary": "交叉",
    "other": "其他",
}

# 二级 key → 中文名（全局唯一，见模块 docstring）
SUB_LABELS: dict[str, str] = {
    sub: label
    for d in DISCIPLINES.values()
    for sub, label in d["subs"].items()
}

# 二级 key → 所属一级。用于「只给了二级」时补全一级（PATCH / 规则命中）。
SUB_PARENT: dict[str, str] = {
    sub: disc
    for disc, d in DISCIPLINES.items()
    for sub in d["subs"]
}

# 改造前的 7 大类 → (一级, 二级)。other 没有方向。
LEGACY_MAP: dict[str, tuple[str, str]] = {
    "ai_ml": ("cs", "ai_ml"),
    "cv": ("cs", "cv"),
    "nlp": ("cs", "nlp"),
    "systems": ("cs", "systems"),
    "data": ("cs", "data"),
    "hci": ("cs", "hci"),
    "other": ("other", ""),
}

# 兼容别名：改造前的代码/测试直接引用了这两个名字
CATEGORY_LABELS = DISCIPLINE_LABELS
CATEGORIES = DISCIPLINES_KEYS


def normalize(category: str | None, subcategory: str | None = "") -> tuple[str, str]:
    """把任意输入收敛成合法的 (一级, 二级)。

    规则：
    1. 一级非法 → 尝试把输入当二级（兼容老 key 和「只传了二级」的调用）；
    2. 二级不属于该一级 → 二级置空，但**保留一级**——用户想按学科筛选的意图
       比「方向对不上就整条丢弃」更值得尊重；
    3. 什么都对不上 → ("other", "")。

    自定义值（用户自行输入的学科/方向）以 `custom:` 前缀落库，normalize 时原样
    保留，不走上面的收敛——否则用户辛辛苦苦输入的分类会被打折成「其他」。
    """
    cat = (category or "").strip()
    sub = (subcategory or "").strip()

    # 自定义学科：保留；自定义方向只在它也带 custom: 前缀时一并保留，
    # 避免把「预设学科 + 一个恰好同名的非法方向」误当成自定义。
    if is_custom(cat):
        return cat, (sub if is_custom(sub) else "")

    if cat not in DISCIPLINES:
        if cat in LEGACY_MAP:                      # 老 key 直接按映射走
            return LEGACY_MAP[cat]
        if cat in SUB_PARENT:                      # 传的是二级
            return SUB_PARENT[cat], cat
        # 一级没给/给错，但二级合法：按二级反推一级。PATCH 只带方向时走这条。
        if sub in SUB_PARENT:
            return SUB_PARENT[sub], sub
        return "other", ""

    # 预设学科下的自定义方向也保留（如「计算机科学 · 脑机接口」）。
    if is_custom(sub):
        return cat, sub
    if sub and SUB_PARENT.get(sub) == cat:
        return cat, sub
    return cat, ""


def catalog() -> list[dict]:
    """给前端渲染筛选条的树。一级带 `subs`，`other` 的 subs 为空数组。"""
    return [
        {
            "key": key,
            "label": d["label"],
            "subs": [{"key": s, "label": lb} for s, lb in d["subs"].items()],
        }
        for key, d in DISCIPLINES.items()
    ]


def display(category: str | None, subcategory: str | None = "") -> str:
    """展示用全名：「计算机科学 · 自然语言处理」，无方向时只给学科名。"""
    cat, sub = normalize(category, subcategory)
    if is_custom(cat):
        base = custom_text(cat)
    else:
        base = DISCIPLINE_LABELS.get(cat, DISCIPLINE_LABELS["other"])
    if sub:
        sub_label = custom_text(sub) if is_custom(sub) else SUB_LABELS.get(sub, sub)
        return f"{base} · {sub_label}"
    return base
