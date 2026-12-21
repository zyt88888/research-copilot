"use client";
/**
 * 分类编辑器：先选、后输。
 *
 * 交互按用户反馈设计：默认给下拉框，选项是「预设学科/方向 + 文库里
 * 已经出现过的分类 + 之前自定义过的分支」；下拉末尾有「自定义输入…」，
 * 只有库里确实没有合适选项时才点它，展开文本框自行填写。
 * 保存时由 taxonomy 的 encode 函数把文本转回落库值——命中预设用 key，
 * 否则加 custom: 前缀，前后端一致。
 */
import { useEffect, useMemo, useState } from "react";
import {
  catInputValue, DISCIPLINES, DISCIPLINE_LABELS, encodeCatInput, encodeSubInput,
  isCustom, normalizeCategory, subInputValue,
} from "../lib/taxonomy";
import { branchLabel, loadBranches, rememberCat, rememberSub } from "../lib/customBranches";
import { CheckIcon } from "./icons";

const CUSTOM_OPT = "__custom__";

export type CategorySeed = { category?: string | null; subcategory?: string | null };

export default function CategoryEditor({ category, subcategory, papers, onSave, onDone }: {
  category?: string | null;
  subcategory?: string | null;
  /** 当前文库的论文列表，用来收集「已有分类」，让用户优先从中选择。 */
  papers?: CategorySeed[];
  onSave: (category: string, subcategory: string) => void;
  onDone: () => void;
}) {
  const [catText, setCatText] = useState(() => catInputValue(category));
  const [subText, setSubText] = useState(() => subInputValue(subcategory));
  const [catMode, setCatMode] = useState<"select" | "input">("select");
  const [subMode, setSubMode] = useState<"select" | "input">("select");
  // 当前选中的学科（落库值）：预设 key 或 custom:xxx。换选时方向列表跟随。
  const [catKey, setCatKey] = useState(() => normalizeCategory(category, subcategory)[0]);

  const [catStored, subStored] = useMemo(
    () => normalizeCategory(category, subcategory), [category, subcategory]);

  /** 文库里出现过的自定义学科 + 历史自定义分支，供「先选已有分类」。 */
  const knownCustomCats = useMemo(() => {
    const set = new Set<string>();
    for (const p of papers || []) {
      const [c] = normalizeCategory(p.category, p.subcategory);
      if (isCustom(c)) set.add(c);
    }
    if (isCustom(catStored)) set.add(catStored);
    for (const c of loadBranches().cats) set.add(c);
    return [...set];
  }, [papers, catStored]);

  /** 当前选中学科下出现过的自定义方向。 */
  const knownCustomSubs = useMemo(() => {
    const set = new Set<string>();
    for (const p of papers || []) {
      const [c, s] = normalizeCategory(p.category, p.subcategory);
      if (c === catKey && isCustom(s)) set.add(s);
    }
    for (const s of loadBranches().subs[catKey] || []) set.add(s);
    return [...set];
  }, [papers, catKey]);

  // category 变化（比如保存后端回包）时同步各输入，避免显示旧值
  useEffect(() => {
    const [c] = normalizeCategory(category, subcategory);
    setCatKey(c);
    setCatText(catInputValue(category));
    setSubText(subInputValue(subcategory));
    setCatMode("select");
    setSubMode("select");
  }, [category, subcategory]);

  const catSelectValue = catMode === "input" ? CUSTOM_OPT : catKey;
  const subSelectValue = subMode === "input" ? CUSTOM_OPT
    : (catKey === catStored ? (subStored || "") : "");

  const subPresets = useMemo(
    () => DISCIPLINES.find(d => d.key === catKey)?.subs || [], [catKey]);

  function save() {
    const cat = encodeCatInput(catText);
    const sub = encodeSubInput(cat, subText);
    rememberCat(cat);
    rememberSub(cat, sub);
    onSave(cat, sub);
    onDone();
  }

  return (
    <div className="cat-editor" role="group" aria-label="修改分类">
      <label className="cat-editor-field">
        <span className="cat-editor-label">学科</span>
        {catMode === "select" ? (
          <select
            className="row-cat-select"
            value={catSelectValue}
            aria-label="选择学科"
            onChange={(e) => {
              const v = e.target.value;
              if (v === CUSTOM_OPT) { setCatMode("input"); setCatText(""); setSubText(""); return; }
              // 换了学科，原方向多半不适用，清空避免错配
              setCatKey(v); setSubText(""); setSubMode("select");
              setCatText(isCustom(v) ? branchLabel(v) : DISCIPLINE_LABELS[v] || "");
            }}>
            {DISCIPLINES.map(d => <option key={d.key} value={d.key}>{d.label}</option>)}
            {knownCustomCats.map(c => (
              <option key={c} value={c}>{branchLabel(c)}（自定义）</option>
            ))}
            <option value={CUSTOM_OPT}>✎ 自定义输入…</option>
          </select>
        ) : (
          <span className="cat-editor-inline">
            <input
              className="row-cat-input"
              value={catText}
              autoFocus
              placeholder="输入学科名称"
              aria-label="学科（自行输入）"
              onChange={(e) => { setCatText(e.target.value); setSubText(""); }}
              onKeyDown={(e) => { if (e.key === "Enter") save(); }} />
            <button type="button" className="cat-editor-back"
              title="返回从列表选择"
              onClick={() => { setCatMode("select"); setCatText(catInputValue(category)); }}>↩</button>
          </span>
        )}
      </label>
      <label className="cat-editor-field">
        <span className="cat-editor-label">方向</span>
        {subMode === "select" ? (
          <select
            className="row-cat-select"
            value={subSelectValue}
            aria-label="选择方向"
            disabled={!catKey}
            onChange={(e) => {
              const v = e.target.value;
              if (v === CUSTOM_OPT) { setSubMode("input"); setSubText(""); return; }
              setSubText(v ? (isCustom(v) ? branchLabel(v) : subInputValue(v)) : "");
            }}>
            <option value="">（不分方向）</option>
            {subPresets.map(s => <option key={s.key} value={s.key}>{s.label}</option>)}
            {knownCustomSubs.map(s => (
              <option key={s} value={s}>{branchLabel(s)}（自定义）</option>
            ))}
            <option value={CUSTOM_OPT}>✎ 自定义输入…</option>
          </select>
        ) : (
          <span className="cat-editor-inline">
            <input
              className="row-cat-input"
              value={subText}
              autoFocus
              placeholder="输入方向名称（可留空）"
              aria-label="方向（自行输入）"
              onChange={(e) => setSubText(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") save(); }} />
            <button type="button" className="cat-editor-back"
              title="返回从列表选择"
              onClick={() => { setSubMode("select"); setSubText(subInputValue(subcategory)); }}>↩</button>
          </span>
        )}
      </label>
      <button className="btn primary cat-editor-save" type="button" onClick={save}>
        <CheckIcon size={13} /> 保存
      </button>
      <button className="btn ghost" type="button" onClick={onDone}>取消</button>
    </div>
  );
}
