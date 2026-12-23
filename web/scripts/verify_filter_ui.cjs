/**
 * 文库筛选交互真机验证（v1.11）。
 *
 * 用真实 Chromium 登录线上演示站，逐条核对用户反馈的三个问题：
 *   1. 一级学科条没有「全部」，进文库默认显示「计算机科学」；
 *   2. 年份多选面板默认收起，展开后可多选；
 *   3. 改筛选条件不跳屏：列表不整块换成骨架屏，滚动位置保持在原地。
 *
 * 截图输出到工作区 verify/ 目录，便于人工复核。
 */
const { chromium } = require("@playwright/test");
const fs = require("node:fs");

const BASE = process.env.VERIFY_BASE || "https://research-copilot-demo-35667.app.workbuddy.host";
const SHARE = process.env.VERIFY_SHARE || "KDLPLBD2OB";
const OUT = "D:/WorkBuddy1/2026-12-21-18-57-08/verify";
const ACCOUNT = "15182200051";
const PASSWORD = "kyxzs12345678";

const out = (n) => `${OUT}/${n}`;
fs.mkdirSync(OUT, { recursive: true });

(async () => {
  // 沙箱里 playwright 自带的 chromium_headless_shell 起不来（ICU fd 错误），
  // 改用本机 Edge（Chromium 内核，headless 可用）。
  const browser = await chromium.launch({
    executablePath: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    headless: true,
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));

  const report = {};

  // ---- 1. 登录 ----
  const loginUrl = SHARE
    ? `${BASE}/login?next=%2F&sharecode=${SHARE}`
    : `${BASE}/login?next=%2F`;
  await page.goto(loginUrl,
    { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("#auth-account", { timeout: 30000 });
  await page.fill("#auth-account", ACCOUNT);
  await page.fill("#auth-password", PASSWORD);
  await page.click("button.auth-submit");
  await page.waitForURL((u) => !u.pathname.includes("/login"), { timeout: 45000 });
  await page.waitForSelector(".paper-row", { timeout: 45000 });
  await page.waitForTimeout(1200);
  await page.screenshot({ path: out("01-library-default.png"), fullPage: false });

  // ---- 2. 一级学科：没有「全部」，默认计算机 ----
  const catTabs = await page.$$eval(".cat-bar .cat-tab", (els) => els.map((e) => e.textContent.trim()));
  const catActive = await page.$$eval(".cat-bar .cat-tab.active", (els) => els.map((e) => e.textContent.trim()));
  report.firstCatHasAll = catTabs.includes("全部");
  report.firstCatActive = catActive;

  // ---- 3. 年份面板默认收起 ----
  const chipsBefore = await page.$$eval(".year-chip", (els) => els.length);
  const chipsVisibleBefore = await page.$$eval(".year-chip",
    (els) => els.filter((e) => e.offsetParent !== null).length);
  report.chipsRendered = chipsBefore;
  report.chipsVisibleBeforeOpen = chipsVisibleBefore;

  // 展开前先量一次筛选条高度：浮层展开后它必须不变（不撑开布局 → 不引起跳屏）
  const barHClosed = await page.$eval(".lib-filter",
    (el) => Math.round(el.getBoundingClientRect().height));
  await page.click(".lib-years-toggle");
  await page.waitForTimeout(400);
  const chipsVisibleAfter = await page.$$eval(".year-chip",
    (els) => els.filter((e) => e.offsetParent !== null).length);
  const toggleText = (await page.textContent(".lib-years-toggle")).trim();
  report.chipsVisibleAfterOpen = chipsVisibleAfter;
  report.toggleLabel = toggleText;
  const barHOpen = await page.$eval(".lib-filter",
    (el) => Math.round(el.getBoundingClientRect().height));
  report.filterBarHeightClosed = barHClosed;
  report.filterBarHeightOpen = barHOpen;
  // 浮层是绝对定位浮在上层（top 落在按钮下方，而不是把按钮顶下去）
  const popPos = await page.$eval(".lib-years-pop", (el) => {
    const r = el.getBoundingClientRect();
    return {
      top: Math.round(r.top), bottom: Math.round(r.bottom),
      height: Math.round(r.height), viewport: window.innerHeight,
      position: getComputedStyle(el).position,
      dropUp: el.classList.contains("drop-up"),
    };
  });
  report.yearPopover = popPos;
  report.yearPopoverInViewport = popPos.top >= 0 && popPos.bottom <= popPos.viewport;
  await page.screenshot({ path: out("02-years-panel-open.png"), fullPage: false });

  // ---- 4. 改筛选不跳屏 ----
  await page.evaluate(() => window.scrollTo(0, 620));
  await page.waitForTimeout(350);
  const scrollBefore = await page.evaluate(() => Math.round(window.scrollY));
  const rowsBefore = await page.$$eval(".paper-row", (els) => els.length);

  // 点一个年份 chip，并在请求进行中检查是否出现了骨架屏
  const chip2021 = page.locator('.year-chip', { hasText: /^2021$/ }).first();
  await chip2021.click();
  let skeletonDuring = false;
  for (let i = 0; i < 12; i++) {
    await page.waitForTimeout(60);
    const sk = await page.$$eval(".sk-label", (els) =>
      els.filter((e) => e.offsetParent !== null && /载入文库/.test(e.textContent || "")).length);
    if (sk > 0) { skeletonDuring = true; break; }
  }
  await page.waitForTimeout(1200);
  const scrollAfter = await page.evaluate(() => Math.round(window.scrollY));
  const rowsAfter = await page.$$eval(".paper-row", (els) => els.length);
  const pressed = await page.$$eval('.year-chip[aria-pressed="true"]',
    (els) => els.map((e) => e.textContent.trim()));
  report.scrollBefore = scrollBefore;
  report.scrollAfter = scrollAfter;
  report.rowsBefore = rowsBefore;
  report.rowsAfter = rowsAfter;
  report.skeletonDuringFilter = skeletonDuring;
  report.pressedYears = pressed;
  await page.screenshot({ path: out("03-filtered-2021.png"), fullPage: false });

  // ---- 5. 多选：再点 2022 ----
  const chip2022 = page.locator('.year-chip', { hasText: /^2022$/ }).first();
  await chip2022.click();
  await page.waitForTimeout(1200);
  const pressed2 = await page.$$eval('.year-chip[aria-pressed="true"]',
    (els) => els.map((e) => e.textContent.trim()));
  const toggleText2 = (await page.textContent(".lib-years-toggle")).trim();
  const rowsAfter2 = await page.$$eval(".paper-row", (els) => els.length);
  report.pressedYearsAfterSecond = pressed2;
  report.toggleLabelAfterSecond = toggleText2;
  report.rowsAfterSecond = rowsAfter2;
  await page.screenshot({ path: out("04-multi-year.png"), fullPage: false });

  // 点外部关闭（点搜索框，同原生 select 的行为）
  await page.click(".lib-search input");
  await page.waitForTimeout(400);
  report.yearPopoverClosedByOutside = await page.$$eval(".lib-years-pop", (els) => els.length);
  const chipsVisibleCollapsed = await page.$$eval(".year-chip",
    (els) => els.filter((e) => e.offsetParent !== null).length);
  report.chipsVisibleAfterCollapse = chipsVisibleCollapsed;
  await page.screenshot({ path: out("05-collapsed.png"), fullPage: false });

  // ---- 6. 功能导览：不自动弹，顶栏按钮才唤起 ----
  await page.waitForTimeout(1800);
  const autoTour = await page.$$eval('[role="dialog"][aria-label="新功能介绍"]',
    (els) => els.length);
  report.tourAutoShown = autoTour;
  await page.click("button[data-tour-nav]");
  await page.waitForTimeout(700);
  report.tourAfterButton = await page.$$eval('[role="dialog"][aria-label="新功能介绍"]',
    (els) => els.length);
  await page.screenshot({ path: out("06-feature-tour.png"), fullPage: false });
  await page.click('[role="dialog"][aria-label="新功能介绍"] button:has-text("取消")');
  await page.waitForTimeout(400);
  report.tourAfterClose = await page.$$eval('[role="dialog"][aria-label="新功能介绍"]',
    (els) => els.length);

  report.pageErrors = errors;
  console.log(JSON.stringify(report, null, 2));
  await browser.close();
})().catch((e) => {
  console.error("VERIFY FAILED:", e.message);
  process.exit(1);
});
