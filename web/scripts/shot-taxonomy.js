/**
 * 两级分类筛选的实拍图（不是手工拼的示意图）。
 *
 * 用真实登录态打开文库，断言「一级学科 chip ≥ 12 个」且「点某学科后出现二级条」，
 * 再截三张图落到 docs/screenshots/。跑法（前端已在 3101 服务时）：
 *   node scripts/shot-taxonomy.js
 * 需要前端地址可用 BASE_URL 覆盖，默认 http://127.0.0.1:3101。
 */
const { chromium } = require("@playwright/test");
const path = require("path");

const BASE = process.env.BASE_URL || "http://127.0.0.1:3101";
const OUT = path.resolve(__dirname, "../../docs/screenshots");

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const p = await ctx.newPage();
  const errors = [];
  p.on("console", (m) => m.type() === "error" && errors.push(m.text()));

  await p.goto(`${BASE}/login`, { waitUntil: "networkidle" });
  await p.fill("#login-account", "15182200051");
  await p.fill("#login-password", "kyxzs12345678");
  await p.click('.auth-submit[type="submit"]');
  await p.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30000 });
  await p.waitForLoadState("networkidle");

  // 等筛选条渲染完
  await p.waitForSelector(".cat-bar .cat-tab", { timeout: 20000 });
  const chips = await p.locator(".cat-bar .cat-tab").allTextContents();
  console.log("一级 chip 个数:", chips.length);
  console.log("一级 chip 内容:", chips.map((s) => s.trim()).join(" | "));
  if (chips.length < 12) throw new Error(`一级学科不足 12 个，实际 ${chips.length}`);

  await p.screenshot({ path: path.join(OUT, "taxonomy_level1.png"), fullPage: false });

  // 点「计算机科学」，应出现二级方向条
  await p.locator(".cat-bar .cat-tab", { hasText: "计算机" }).first().click();
  await p.waitForTimeout(1200);
  const subs = await p.locator(".cat-subbar .cat-tab.sub").allTextContents();
  console.log("二级方向个数:", subs.length, "=>", subs.map((s) => s.trim()).join(" | "));
  if (subs.length < 5) throw new Error(`计算机科学二级方向不足 5 个，实际 ${subs.length}`);
  await p.screenshot({ path: path.join(OUT, "taxonomy_level2.png"), fullPage: false });

  // 点「自然语言处理」看筛选是否真的收窄
  await p.locator(".cat-subbar .cat-tab.sub", { hasText: "自然语言" }).first().click();
  await p.waitForTimeout(1500);
  const rows = await p.locator(".paper-row, .paper-item, tbody tr").count();
  console.log("nlp 筛选后行数:", rows);
  await p.screenshot({ path: path.join(OUT, "taxonomy_filter_nlp.png"), fullPage: false });

  if (errors.length) console.log("页面 console error:", errors.slice(0, 5));
  await browser.close();
  console.log("截图已写入", OUT);
})().catch((e) => {
  console.error("FAILED:", e.message);
  process.exit(1);
});
