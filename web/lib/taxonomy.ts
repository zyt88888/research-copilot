// 由 backend/scripts/gen_taxonomy_ts.py 生成，请勿手改。
// 改分类请改 backend/app/services/taxonomy.py，再跑一次生成器；
// backend/tests/test_taxonomy.py 会校验本文件与 Python 侧一致。

export type SubCategory = { key: string; label: string };
export type Discipline = {
  key: string; label: string; short: string; subs: SubCategory[];
};

export const DISCIPLINES: Discipline[] = [
  { key: "math", label: "数学", short: "数学", subs: [
    { key: "algebra", label: "代数与数论" },
    { key: "analysis", label: "分析与几何" },
    { key: "probability", label: "概率与统计" },
    { key: "optimization", label: "优化与控制论" },
    { key: "numerical", label: "计算数学" },
    { key: "logic", label: "逻辑与基础" },
  ] },
  { key: "physics", label: "物理与天文", short: "物理", subs: [
    { key: "condensed", label: "凝聚态物理" },
    { key: "hep", label: "粒子与场论" },
    { key: "quantum_info", label: "量子信息" },
    { key: "amo", label: "光学与原子分子" },
    { key: "astro", label: "天体与宇宙学" },
    { key: "plasma", label: "等离子体与流体" },
  ] },
  { key: "chemistry", label: "化学与材料", short: "化学", subs: [
    { key: "organic", label: "有机化学" },
    { key: "inorganic", label: "无机与分析化学" },
    { key: "physical_chem", label: "物理化学" },
    { key: "materials", label: "材料科学" },
    { key: "polymer", label: "高分子与软物质" },
  ] },
  { key: "biology", label: "生命科学", short: "生物", subs: [
    { key: "mol_cell", label: "分子与细胞生物学" },
    { key: "genetics", label: "遗传与基因组" },
    { key: "neuro", label: "神经科学" },
    { key: "ecology", label: "生态与进化" },
    { key: "micro_immuno", label: "微生物与免疫" },
  ] },
  { key: "medicine", label: "医学与健康", short: "医学", subs: [
    { key: "clinical", label: "临床医学" },
    { key: "imaging", label: "医学影像" },
    { key: "public_health", label: "公共卫生与流行病" },
    { key: "bioinfo", label: "生物信息与组学" },
    { key: "pharma", label: "药学与药理" },
  ] },
  { key: "earth", label: "地球与环境", short: "地球", subs: [
    { key: "geology", label: "地质与地球物理" },
    { key: "atmosphere", label: "大气与气候" },
    { key: "ocean", label: "海洋科学" },
    { key: "environment", label: "环境科学" },
    { key: "geoinfo", label: "遥感与地理信息" },
  ] },
  { key: "engineering", label: "工程与技术", short: "工程", subs: [
    { key: "mechanical", label: "机械与制造" },
    { key: "electrical", label: "电气与电子" },
    { key: "energy", label: "能源与动力" },
    { key: "civil", label: "土木与建筑" },
    { key: "aerospace", label: "航空航天" },
    { key: "automation", label: "自动化与控制" },
  ] },
  { key: "cs", label: "计算机科学", short: "计算机", subs: [
    { key: "ai_ml", label: "人工智能与机器学习" },
    { key: "cv", label: "计算机视觉" },
    { key: "nlp", label: "自然语言处理" },
    { key: "systems", label: "系统与网络" },
    { key: "data", label: "数据与数据库" },
    { key: "hci", label: "人机交互与可视化" },
    { key: "security", label: "安全与隐私" },
    { key: "se", label: "软件工程" },
  ] },
  { key: "economics", label: "经济与管理", short: "经管", subs: [
    { key: "micro", label: "微观经济学" },
    { key: "macro", label: "宏观与货币" },
    { key: "finance", label: "金融学" },
    { key: "operations", label: "运筹与运营管理" },
    { key: "management", label: "工商管理" },
  ] },
  { key: "social", label: "人文与社会科学", short: "人文", subs: [
    { key: "philosophy", label: "哲学" },
    { key: "history", label: "历史与考古" },
    { key: "literature", label: "语言与文学" },
    { key: "sociology", label: "社会学与政治学" },
    { key: "education", label: "教育与心理学" },
    { key: "law", label: "法学" },
  ] },
  { key: "interdisciplinary", label: "交叉学科", short: "交叉", subs: [
    { key: "complex", label: "复杂系统与网络科学" },
    { key: "scicomp", label: "科学计算与仿真" },
    { key: "bioeng", label: "生物医学工程" },
    { key: "quantum_tech", label: "量子技术" },
    { key: "ai4science", label: "AI for Science" },
  ] },
  { key: "other", label: "其他", short: "其他", subs: [
  ] },
];

/** 自定义学科/方向：用户自行输入的值以 custom: 前缀落库，展示时去掉前缀。 */
export const CUSTOM_PREFIX = "custom:";
export function isCustom(value?: string | null): boolean {
  return !!value && value.startsWith(CUSTOM_PREFIX);
}
export function customText(value?: string | null): string {
  return isCustom(value) ? (value as string).slice(CUSTOM_PREFIX.length) : "";
}

export const DISCIPLINE_LABELS: Record<string, string> = Object.fromEntries(DISCIPLINES.map(d => [d.key, d.label]));

export const DISCIPLINE_SHORT: Record<string, string> = Object.fromEntries(DISCIPLINES.map(d => [d.key, d.short]));

export const SUB_LABELS: Record<string, string> = Object.fromEntries(
  DISCIPLINES.flatMap(d => d.subs.map(s => [s.key, s.label] as const)));

export const SUB_PARENT: Record<string, string> = Object.fromEntries(
  DISCIPLINES.flatMap(d => d.subs.map(s => [s.key, d.key] as const)));

// 改造前的 7 大类 → [一级, 二级]。仅用于显示老数据，写库走服务端。
export const LEGACY_MAP: Record<string, [string, string]> = {
  ai_ml: ["cs", "ai_ml"],
  cv: ["cs", "cv"],
  nlp: ["cs", "nlp"],
  systems: ["cs", "systems"],
  data: ["cs", "data"],
  hci: ["cs", "hci"],
  other: ["other", ""],
};

/** 把任意输入收敛成合法的一级/二级（与服务端 normalize 同语义）。 */
export function normalizeCategory(
  category?: string | null, subcategory?: string | null,
): [string, string] {
  const cat = (category || "").trim();
  const sub = (subcategory || "").trim();
  if (!cat && !sub) return ["other", ""];
  // 自定义学科原样保留；自定义方向仅当学科也是自定义时一并保留。
  if (isCustom(cat)) return [cat, isCustom(sub) ? sub : ""];
  if (!DISCIPLINE_LABELS[cat]) {
    if (LEGACY_MAP[cat]) return LEGACY_MAP[cat];
    if (SUB_PARENT[cat]) return [SUB_PARENT[cat], cat];
    if (isCustom(sub)) return ["other", sub];
    if (SUB_PARENT[sub]) return [SUB_PARENT[sub], sub];
    return ["other", ""];
  }
  if (isCustom(sub)) return [cat, sub];
  if (sub && SUB_PARENT[sub] === cat) return [cat, sub];
  return [cat, ""];
}

/** 落库值 → 输入框展示文本。 */
export function catInputValue(stored?: string | null): string {
  if (isCustom(stored)) return customText(stored);
  return DISCIPLINE_LABELS[stored || ""] || "";
}

/** 落库值 → 方向输入框展示文本。 */
export function subInputValue(stored?: string | null): string {
  if (isCustom(stored)) return customText(stored);
  return SUB_LABELS[stored || ""] || "";
}

/** 学科输入文本 → 落库值：命中预设用 key，否则加 custom: 前缀。 */
export function encodeCatInput(text: string): string {
  const t = (text || "").trim();
  if (!t) return "other";
  const hit = DISCIPLINES.find(d => d.label === t || d.key === t);
  return hit ? hit.key : `${CUSTOM_PREFIX}${t}`;
}

/** 方向输入文本 → 落库值：命中当前学科预设用 key，否则加 custom: 前缀。 */
export function encodeSubInput(catStored: string, text: string): string {
  const t = (text || "").trim();
  if (!t) return "";
  const def = DISCIPLINES.find(d => d.key === catStored);
  const hit = def?.subs.find(s => s.label === t || s.key === t);
  if (hit) return hit.key;
  // 预设学科下的自定义方向仍需 custom: 前缀，服务端 normalize 才会保留。
  return `${CUSTOM_PREFIX}${t}`;
}

/** 展示用全名：「计算机科学 · 自然语言处理」。自定义值去掉前缀显示原文。 */
export function categoryName(category?: string | null,
                              subcategory?: string | null): string {
  const [cat, sub] = normalizeCategory(category, subcategory);
  const base = isCustom(cat) ? customText(cat)
    : (DISCIPLINE_LABELS[cat] || DISCIPLINE_LABELS.other);
  if (!sub) return base;
  const subLabel = isCustom(sub) ? customText(sub) : (SUB_LABELS[sub] || sub);
  return `${base} · ${subLabel}`;
}
