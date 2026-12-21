/**
 * 阶段 C-5 验收：375px 窄屏复核（真实 Chromium + 触屏模拟）。
 *
 * 目的不是「截张图看着还行」，而是把三条硬约束变成断言：
 *   1. 页面不能横向滚动（`scrollWidth - clientWidth <= 0`）；
 *   2. 单个元素不能宽出视口（找出越界元素，别只测 document）；
 *   3. 主要可点区域不能小于 36px（拇指能点中，不用放大镜）。
 *
 * 用法：先起站点（生产构建更稳，见 verify_stage_c_guest.mjs 顶部说明），然后
 *   node web/scripts/verify_stage_c_mobile.mjs
 */
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const BASE = process.env.BASE || "http://127.0.0.1:3100";
const HERE = path.dirname(fileURLToPath(import.meta.url));
const SHOTS = path.resolve(HERE, "..", "..", "docs", "screenshots");
fs.mkdirSync(SHOTS, { recursive: true });

const MIN_TAP = 36;
const MIN_CHIP = 32;
const log = (...a) => console.log(...a);
let pass = 0;
let fail = 0;
function check(name, ok, extra = "") {
  if (ok) { pass++; log(`  [OK] ${name}${extra ? " — " + extra : ""}`); }
  else { fail++; log(`  [FAIL] ${name}${extra ? " — " + extra : ""}`); }
}

const PAGES = [
  { path: "/", name: "首页/文库", shot: "stage_c_m375_home.png" },
  { path: "/chat", name: "问答", shot: "stage_c_m375_chat.png" },
  { path: "/copilot", name: "Copilot", shot: "stage_c_m375_copilot.png" },
  { path: "/graph", name: "引用图谱", shot: "stage_c_m375_graph.png" },
  { path: "/compare", name: "版本比对", shot: "stage_c_m375_compare.png" },
  { path: "/agent", name: "Agent", shot: "stage_c_m375_agent.png" },
  { path: "/track", name: "追踪推荐", shot: "stage_c_m375_track.png" },
  { path: "/settings", name: "账号设置", shot: "stage_c_m375_settings.png" },
];

const browser = await chromium.launch();
const ctx = await browser.newContext({
  viewport: { width: 375, height: 667 },
  isMobile: true,
  hasTouch: true,
  deviceScaleFactor: 2,
});

// 游客会话：这些页面全部要登录才进得去
const g = await ctx.request.post(`${BASE}/api/auth/guest`);
log(`\n[0] 游客会话 ${g.status()}`);

// 越界元素检测：只报真正把视口撑开的，排除被 overflow:hidden 裁掉的那些
const audit = () => {
  const vw = document.documentElement.clientWidth;
  const docOverflow = document.documentElement.scrollWidth - vw;
  const offenders = [];
  for (const el of document.querySelectorAll("body *")) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    if (r.right <= vw + 1 && r.left >= -1) continue;
    // 祖先已经 overflow:hidden/auto 的，撑不出页面滚动条，不算越界
    let p = el.parentElement;
    let clipped = false;
    while (p && p !== document.body) {
      const ox = getComputedStyle(p).overflowX;
      if (ox === "hidden" || ox === "auto" || ox === "scroll") { clipped = true; break; }
      p = p.parentElement;
    }
    if (clipped) continue;
    offenders.push({
      tag: el.tagName.toLowerCase(),
      cls: (el.className || "").toString().slice(0, 40),
      left: Math.round(r.left),
      right: Math.round(r.right),
      w: Math.round(r.width),
    });
  }
  return { docOverflow, vw, offenders: offenders.slice(0, 5) };
};

// 可点区域分两档：
//   primary（按钮/输入框/下拉）≥ 36px
//   chip（分类胶囊这类密集筛选）≥ 32px——WCAG 2.5.8 AA 的线是 24，原本 26px 刚及格
// 勾选框的量法是量它外面那个 <label>：15px 的方块本身不是点击区。
// 参数必须走 evaluate 的入参，函数体在浏览器里执行，闭包变量一个都看不到。
const tapTargets = ({ minPrimary, minChip }) => {
  const bad = [];
  for (const el of document.querySelectorAll("button, input, select, a.btn, .btn")) {
    if (el.matches('input[type="checkbox"], input[type="radio"]')) {
      const lab = el.closest("label");
      const hr = lab && lab.getBoundingClientRect();
      if (hr && hr.height > 0 && hr.height < minPrimary) {
        bad.push({ tier: "primary", tag: "label", text: lab.textContent.trim().slice(0, 14), h: Math.round(hr.height) });
      }
      continue;
    }
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;      // 隐藏的不算
    const isChip = el.classList.contains("cat-tab") || el.classList.contains("chip");
    const tier = isChip ? "chip" : "primary";
    if (r.height >= (tier === "chip" ? minChip : minPrimary)) continue;
    bad.push({
      tier,
      tag: el.tagName.toLowerCase(),
      text: (el.textContent || el.getAttribute("placeholder") || "").trim().slice(0, 14),
      h: Math.round(r.height),
    });
  }
  return { primary: bad.filter((b) => b.tier === "primary").slice(0, 6), chip: bad.filter((b) => b.tier === "chip").slice(0, 6) };
};

const page = await ctx.newPage();

for (const [i, p] of PAGES.entries()) {
  log(`\n[${i + 1}] ${p.name}  ${p.path}`);
  await page.goto(`${BASE}${p.path}`, { waitUntil: "domcontentloaded" });
  // 有异步数据的面（文库、图谱）要等骨架屏换掉，否则量到的是占位布局
  await page.waitForTimeout(2500);

  const a = await page.evaluate(audit);
  check(`${p.name} 无横向滚动`, a.docOverflow <= 0, `scrollWidth-clientWidth=${a.docOverflow}`);
  check(`${p.name} 无元素宽出视口`, a.offenders.length === 0,
    a.offenders.length ? JSON.stringify(a.offenders) : "0 个");

  const tap = await page.evaluate(tapTargets, { minPrimary: MIN_TAP, minChip: MIN_CHIP });
  check(`${p.name} 按钮/输入 ≥ ${MIN_TAP}px`, tap.primary.length === 0,
    tap.primary.length ? JSON.stringify(tap.primary) : "全部达标");
  check(`${p.name} 分类胶囊 ≥ ${MIN_CHIP}px`, tap.chip.length === 0,
    tap.chip.length ? JSON.stringify(tap.chip) : "全部达标");

  await page.screenshot({ path: path.join(SHOTS, p.shot), fullPage: false });
}

// 登录 / 注册页单独一组：字段高度与 Tab 宽度最容易被挤坏
for (const [i, v] of [
  { path: "/login", name: "登录页", shot: "stage_c_m375_login.png" },
  { path: "/login?mode=register", name: "注册页", shot: "stage_c_m375_register.png" },
].entries()) {
  log(`\n[L${i + 1}] ${v.name}  ${v.path}`);
  await page.goto(`${BASE}${v.path}`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(900);
  const a = await page.evaluate(audit);
  check(`${v.name} 无横向滚动`, a.docOverflow <= 0, `${a.docOverflow}`);
  check(`${v.name} 无元素宽出视口`, a.offenders.length === 0, JSON.stringify(a.offenders));
  const fields = await page.evaluate(() =>
    [...document.querySelectorAll('.auth-shell input:not([type="checkbox"]):not([type="radio"])')]
      .map((el) => Math.round(el.getBoundingClientRect().height)),
  );
  check(`${v.name} 输入框高度 ≥ 40px`, fields.length > 0 && fields.every((h) => h >= 40), `heights=${JSON.stringify(fields)}`);
  const checkRows = await page.evaluate(() =>
    [...document.querySelectorAll(".auth-check")].map((el) => Math.round(el.getBoundingClientRect().height)),
  );
  check(`${v.name} 勾选行可点区 ≥ 32px`, checkRows.length > 0 && checkRows.every((h) => h >= 32), `heights=${JSON.stringify(checkRows)}`);
  const brand = await page.locator(".auth-brand").isVisible().catch(() => false);
  check(`${v.name} 窄屏隐藏左栏品牌区`, brand === false);
  await page.screenshot({ path: path.join(SHOTS, v.shot), fullPage: false });
}

await browser.close();
log(`\n通过 ${pass} / 失败 ${fail}`);
process.exit(fail === 0 ? 0 : 1);
