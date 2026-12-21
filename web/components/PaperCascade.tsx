"use client";
/**
 * 论文三级选择器：一级学科 → 二级方向 → 论文。
 * 单选用于版本比对 / 载入摘要，多选用于问答页限定检索范围。
 * 分类沿用后端 taxonomy，标题完整显示，不再截断。
 *
 * 自定义分支：下拉里除了预设项，还会列出用户之前自行输入过的学科/方向
 * （来自文库数据 + 本地记忆）；末尾固定有「＋ 自定义…」项，点开后展开
 * 输入框，确认后即成为该用户自己的分支，下次直接可选。
 */
import { useMemo, useState } from "react";
import type { CSSProperties } from "react";
import {
  DISCIPLINES, DISCIPLINE_LABELS, SUB_LABELS, normalizeCategory, isCustom, customText,
  encodeCatInput, encodeSubInput,
} from "../lib/taxonomy";
import { branchLabel, loadBranches, rememberCat, rememberSub } from "../lib/customBranches";

export type CascadePaper = {
  id: string;
  title: string;
  category?: string | null;
  subcategory?: string | null;
  year?: number | null;
  arxiv_id?: string | null;
};

type Normalized = CascadePaper & { cat: string; sub: string };
const NO_SUB = "__none__";
const CUSTOM_OPT = "__custom__";

const selectStyle: CSSProperties = {
  width: "100%", padding: "7px 9px", borderRadius: 6,
  border: "1px solid var(--line)", background: "#fff",
  color: "var(--ink-2)", fontSize: 13, maxWidth: "100%",
};
const labelStyle: CSSProperties = { fontSize: 12, color: "var(--ink-3)", marginBottom: 4, display: "block" };

const inputRowStyle: CSSProperties = {
  display: "flex", gap: 6, marginTop: 4, alignItems: "center",
};

function useCascade(papers: CascadePaper[]) {
  const [cat, setCat] = useState("");
  const [sub, setSub] = useState("");
  const all = useMemo<Normalized[]>(() => papers.map(p => {
    const [c, s] = normalizeCategory(p.category, p.subcategory);
    return { ...p, cat: c, sub: s };
  }), [papers]);
  // 列出全部学科，而不是只列「当前论文里出现过的」——否则演示库里只有 cs /
  // chemistry 时，用户会以为系统只支持两个学科（截图反馈）。无论文的学科照样
  // 可选，选中后论文列表为空会给出明确空态提示。
  const customCats = useMemo(() => {
    const set = new Set<string>();
    for (const p of all) if (isCustom(p.cat)) set.add(p.cat);
    for (const c of loadBranches().cats) set.add(c);
    return [...set];
  }, [all]);
  const catOrder = useMemo(() => {
    const list = DISCIPLINES.map(d => ({ key: d.key, label: d.label }));
    for (const c of customCats) list.push({ key: c, label: branchLabel(c) });
    return list;
  }, [customCats]);
  const subOrder = useMemo(() => {
    if (!cat) return [];
    const def = DISCIPLINES.find(d => d.key === cat);
    const present = new Set(all.filter(p => p.cat === cat).map(p => p.sub));
    // 该学科的全部预设方向 + 用户自定义过的方向（文库数据与本地记忆）。
    const list = (def?.subs || []).map(s => ({ key: s.key, label: s.label }));
    for (const s of present) {
      if (isCustom(s) && !list.some(x => x.key === s)) {
        list.push({ key: s, label: customText(s) });
      }
    }
    for (const s of loadBranches().subs[cat] || []) {
      if (!list.some(x => x.key === s)) list.push({ key: s, label: customText(s) });
    }
    if (present.has("")) list.push({ key: NO_SUB, label: "未细分方向" });
    return list;
  }, [all, cat]);
  const filtered = useMemo(() => all.filter(p =>
    (!cat || p.cat === cat) && (!sub || (sub === NO_SUB ? !p.sub : p.sub === sub))
  ), [all, cat, sub]);
  function pickCat(v: string) { setCat(v); setSub(""); }
  return { cat, sub, pickCat, setSub, catOrder, subOrder, filtered, all };
}

/** 「＋ 自定义…」确认框：输入名称后转为落库值并记住。 */
function CustomInput({ placeholder, onConfirm, onCancel }: {
  placeholder: string;
  onConfirm: (encoded: string, text: string) => void;
  onCancel: () => void;
}) {
  const [val, setVal] = useState("");
  return (
    <div style={inputRowStyle}>
      <input className="cascade-custom-input" value={val} autoFocus
        placeholder={placeholder} aria-label={placeholder}
        onChange={e => setVal(e.target.value)}
        onKeyDown={e => {
          if (e.key === "Enter" && val.trim()) onConfirm("", val.trim());
          if (e.key === "Escape") onCancel();
        }} />
      <button type="button" className="cascade-custom-ok"
        disabled={!val.trim()}
        onClick={() => { if (val.trim()) onConfirm("", val.trim()); }}>
        确定
      </button>
      <button type="button" className="cascade-custom-cancel" onClick={onCancel}>取消</button>
    </div>
  );
}

/** 单选级联：三个下拉依次为学科 / 方向 / 论文，选中标题在下方完整回显。 */
export function PaperCascadeSelect({ papers, value, onChange, placeholder = "— 选论文 —",
  disabledId, compact = false }: {
  papers: CascadePaper[];
  value: string;
  onChange: (id: string) => void;
  placeholder?: string;
  disabledId?: string;
  compact?: boolean;
}) {
  const c = useCascade(papers);
  const current = c.all.find(p => p.id === value);
  const [catEditing, setCatEditing] = useState(false);
  const [subEditing, setSubEditing] = useState(false);
  return (
    <div style={{ display: "grid", gap: compact ? 5 : 8 }}>
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <label style={{ flex: "1 1 110px", minWidth: 0 }}>
          <span style={labelStyle}>学科</span>
          {catEditing ? (
            <CustomInput placeholder="输入自定义学科名称"
              onConfirm={(_, text) => {
                const key = encodeCatInput(text);
                rememberCat(key);
                c.pickCat(key); setCatEditing(false); onChange("");
              }}
              onCancel={() => setCatEditing(false)} />
          ) : (
            <select style={selectStyle} value={c.cat} onChange={e => {
              if (e.target.value === CUSTOM_OPT) { setCatEditing(true); onChange(""); return; }
              c.pickCat(e.target.value); onChange("");
            }}>
              <option value="">全部学科（{papers.length}）</option>
              {c.catOrder.map(d => <option key={d.key} value={d.key}>{d.label}</option>)}
              <option value={CUSTOM_OPT}>＋ 自定义学科…</option>
            </select>
          )}
        </label>
        <label style={{ flex: "1 1 110px", minWidth: 0 }}>
          <span style={labelStyle}>方向</span>
          {subEditing ? (
            <CustomInput placeholder="输入自定义方向名称"
              onConfirm={(_, text) => {
                const key = encodeSubInput(c.cat, text);
                rememberSub(c.cat, key);
                c.setSub(key); setSubEditing(false); onChange("");
              }}
              onCancel={() => setSubEditing(false)} />
          ) : (
            <select style={selectStyle} value={c.sub} disabled={!c.cat} onChange={e => {
              if (e.target.value === CUSTOM_OPT) { setSubEditing(true); onChange(""); return; }
              c.setSub(e.target.value); onChange("");
            }}>
              <option value="">全部方向</option>
              {c.subOrder.map(s => <option key={s.key} value={s.key}>{s.label}</option>)}
              {c.cat && <option value={CUSTOM_OPT}>＋ 自定义方向…</option>}
            </select>
          )}
        </label>
      </div>
      <label style={{ display: "block", minWidth: 0 }}>
        <span style={labelStyle}>论文</span>
        <select style={selectStyle} value={value} onChange={e => onChange(e.target.value)}>
          <option value="">{placeholder}</option>
          {c.filtered.map(p => (
            <option key={p.id} value={p.id} disabled={p.id === disabledId} title={p.title}>
              {p.title}{p.year ? ` · ${p.year}` : ""}
              {p.arxiv_id ? ` (${p.arxiv_id})` : ""}
            </option>
          ))}
        </select>
      </label>
      {current && (
        <div style={{ fontSize: 12, color: "var(--ink-2)", lineHeight: 1.5, wordBreak: "break-word" }}>
          当前：{current.title}
        </div>
      )}
    </div>
  );
}

/** 多选级联：先选学科、方向，再逐行勾选论文；标题完整显示、不截断。 */
export function PaperCascadeMulti({ papers, selected, onToggle, hint }: {
  papers: CascadePaper[];
  selected: string[];
  onToggle: (id: string) => void;
  hint?: string;
}) {
  const c = useCascade(papers);
  const [catEditing, setCatEditing] = useState(false);
  const [subEditing, setSubEditing] = useState(false);
  return (
    <div style={{ marginTop: 10 }}>
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <label style={{ flex: "1 1 140px", minWidth: 0 }}>
          <span style={labelStyle}>学科</span>
          {catEditing ? (
            <CustomInput placeholder="输入自定义学科名称"
              onConfirm={(_, text) => {
                const key = encodeCatInput(text);
                rememberCat(key);
                c.pickCat(key); setCatEditing(false);
              }}
              onCancel={() => setCatEditing(false)} />
          ) : (
            <select style={selectStyle} value={c.cat} onChange={e => {
              if (e.target.value === CUSTOM_OPT) { setCatEditing(true); return; }
              c.pickCat(e.target.value);
            }}>
              <option value="">全部学科（{papers.length}）</option>
              {c.catOrder.map(d => <option key={d.key} value={d.key}>{d.label}</option>)}
              <option value={CUSTOM_OPT}>＋ 自定义学科…</option>
            </select>
          )}
        </label>
        <label style={{ flex: "1 1 140px", minWidth: 0 }}>
          <span style={labelStyle}>方向</span>
          {subEditing ? (
            <CustomInput placeholder="输入自定义方向名称"
              onConfirm={(_, text) => {
                const key = encodeSubInput(c.cat, text);
                rememberSub(c.cat, key);
                c.setSub(key); setSubEditing(false);
              }}
              onCancel={() => setSubEditing(false)} />
          ) : (
            <select style={selectStyle} value={c.sub} disabled={!c.cat} onChange={e => {
              if (e.target.value === CUSTOM_OPT) { setSubEditing(true); return; }
              c.setSub(e.target.value);
            }}>
              <option value="">全部方向</option>
              {c.subOrder.map(s => <option key={s.key} value={s.key}>{s.label}</option>)}
              {c.cat && <option value={CUSTOM_OPT}>＋ 自定义方向…</option>}
            </select>
          )}
        </label>
        <span style={{ fontSize: 12, color: "var(--ink-3)", alignSelf: "flex-end", paddingBottom: 8 }}>
          当前显示 {c.filtered.length} 篇
        </span>
      </div>
      <div style={{ maxHeight: 300, overflow: "auto", marginTop: 10,
        border: "1px solid var(--line)", borderRadius: 8 }}>
        {c.filtered.length === 0 ? (
          <div style={{ padding: 14, fontSize: 13, color: "var(--ink-3)" }}>
            {c.cat && !c.sub
              ? "该学科下暂无论文；也可以点上方「＋ 自定义」，添加你自己的分支。"
              : "该分类下暂无论文。"}
          </div>
        ) : c.filtered.map(p => {
          const on = selected.includes(p.id);
          return (
            <label key={p.id} style={{ display: "flex", gap: 9, alignItems: "flex-start",
              padding: "8px 10px", borderBottom: "1px solid var(--line)",
              cursor: "pointer", lineHeight: 1.5, background: on ? "rgba(232,144,118,.08)" : undefined }}>
              <input type="checkbox" checked={on} onChange={() => onToggle(p.id)} style={{ marginTop: 3, flexShrink: 0 }} />
              <span style={{ fontSize: 13, wordBreak: "break-word" }}>
                {p.title}{p.year ? ` · ${p.year}` : ""}
                <span style={{ display: "block", fontSize: 11, color: "var(--ink-3)", marginTop: 2 }}>
                  {isCustom(p.cat) ? customText(p.cat) : (DISCIPLINE_LABELS[p.cat] || "其他")}
                  {" · "}
                  {p.sub ? (isCustom(p.sub) ? customText(p.sub) : (SUB_LABELS[p.sub] || p.sub)) : "未细分方向"}
                </span>
              </span>
            </label>
          );
        })}
      </div>
      {hint && <div style={{ marginTop: 8, fontSize: 12, color: "var(--ink-3)" }}>{hint}</div>}
    </div>
  );
}
