/**
 * 专项验证：上传完成后，用户必须能在列表里立刻看到自己刚传的论文。
 *
 * 背景（架构级缺陷）：文库默认视图是「计算机科学」，论文按内容自动归类。
 * 用户传一篇非计算机的论文 → 归到别的学科 → 默认视图里这篇根本不出现，
 * 列表看起来是空的，界面却提示「已加入文库」。用户据此判定「上传失败」。
 * 演示账号的 23 篇论文大多是计算机类，所以这个缺陷在演示时完全看不出来。
 *
 * 本脚本在**全新账号 + 空文库**下验证三件事：
 *  1. 上传完成后，论文行出现在列表里（用户看得到）
 *  2. 视图自动切换到该论文所在的分类（分类条高亮 + 篇数徽标）
 *  3. 空态引导可用：手动切回空分类时，提示「你的论文在别的分类里」
 */
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const BASE = process.env.VERIFY_BASE || "http://127.0.0.1:3000";
const SHARE = process.env.VERIFY_SHARE || "";
const VERIFY_DIR = path.join(__dirname, "..", "..", "..", "verify");
const OUT = path.join(VERIFY_DIR, "visibility");
fs.mkdirSync(OUT, { recursive: true });

const log = (...a) => console.log(...a);
const pageErrors = [];

(async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    headless: true,
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => {
    pageErrors.push(String(e.message || e));
    log("  [PAGEERROR]", e.message);
  });

  // 注册新账号
  const stamp = Date.now().toString().slice(-8);
  const account = `136${stamp}`;
  const password = "Audit12345678";
  log("账号:", account);
  await page.goto(`${BASE}/login`, { waitUntil: "domcontentloaded" });
  if (SHARE) await page.goto(`${BASE}/login?sharecode=${SHARE}`, { waitUntil: "domcontentloaded" }).catch(() => {});
  await page.waitForTimeout(900);
  const regTab = page.locator("text=注册").first();
  if (await regTab.count()) { await regTab.click().catch(() => {}); await page.waitForTimeout(400); }
  const inputs = page.locator("input");
  await inputs.nth(0).fill(account);
  await inputs.nth(1).fill(password);
  if (await inputs.count() >= 3) await inputs.nth(2).fill(password);
  const roleBtn = page.locator(".auth-roles button[aria-pressed]").first();
  if (await roleBtn.count()) await roleBtn.click().catch(() => {});
  await page.locator('button:has-text("注册并登录")').first().click().catch(() => {});
  await page.waitForTimeout(2200);

  await page.goto(`${BASE}/`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(1600);

  // 上传：用一个内容偏数学的合成 PDF，归类大概率不是 cs
  const pdf = path.join(VERIFY_DIR, "test-upload-math.pdf");
  log("\n[1] 上传论文");
  await page.locator('input[type=file]').first().setInputFiles(pdf);
  await page.waitForTimeout(1500);

  // 等终态
  for (let i = 0; i < 90; i++) {
    const st = await page.evaluate(async () => {
      const r = await fetch("/api/jobs?limit=5", { credentials: "include" });
      const d = await r.json();
      return (d.jobs || [])[0] || null;
    });
    if (st && ["done", "failed", "duplicate", "canceled"].includes(st.status)) {
      log("  任务终态:", st.status, "| result.category:", st.result && st.result.category);
      break;
    }
    await page.waitForTimeout(1000);
  }

  // 关键：必须等**前端真的把论文显示出来**，不能只看后端终态。
  // 前端切分类 + 重取列表是异步的，断言太早会误判为失败。
  let rowCount = 0;
  for (let i = 0; i < 30; i++) {
    rowCount = await page.locator("button.paper-row-head").count();
    if (rowCount >= 1) break;
    await page.waitForTimeout(1000);
  }
  log("\n[2] 列表中的论文行数:", rowCount, "(期望 >=1)");
  const activeTab = await page.locator(".cat-tab.active").first().innerText().catch(() => "(无)");
  log("  当前高亮的分类条:", activeTab.replace(/\s+/g, " ").trim());
  const counts = await page.locator(".cat-count").allTextContents();
  log("  分类条计数徽标:", counts.join(" | "));
  await page.screenshot({ path: path.join(OUT, "01-after-upload-visible.png"), fullPage: false });

  // 断言 3：手动切到一个空分类（没有计数徽标 = 该分类下 0 篇），
  // 应给出「你的论文在别的分类里」的引导
  log("\n[3] 切到空分类，检查引导");
  const tabs = page.locator(".cat-bar .cat-tab");
  const n = await tabs.count();
  let switched = false;
  for (let i = 0; i < n; i++) {
    const t = tabs.nth(i);
    const label = (await t.innerText()).replace(/\s+/g, " ").trim();
    const c = await t.locator(".cat-count").count();
    if (!c) { await t.click().catch(() => {}); switched = true; log("  切到:", label); break; }
  }
  if (!switched) log("  !! 没有空分类可切换");
  await page.waitForTimeout(2200);
  const emptyText = await page.locator(".state").first().innerText().catch(() => "");
  log("  空态文案:", emptyText.replace(/\s+/g, " ").trim().slice(0, 200));
  const guideBtn = await page.locator(".state-action button").count();
  log("  空态引导按钮数:", guideBtn);
  await page.screenshot({ path: path.join(OUT, "02-empty-state-guide.png") });

  // 点引导按钮，应跳到有论文的分类
  if (guideBtn) {
    await page.locator(".state-action button").first().click().catch(() => {});
    await page.waitForTimeout(1800);
    const back = await page.locator("button.paper-row-head").count();
    log("  点引导后论文行数:", back, "(期望 >=1)");
    await page.screenshot({ path: path.join(OUT, "03-after-guide-jump.png") });
  }

  log("\n===== 可见性专项验证 =====");
  log("论文可见:", rowCount >= 1 ? "PASS" : "FAIL");
  log("空态引导:", guideBtn > 0 ? "PASS" : "FAIL");
  log("pageerror:", pageErrors.length, pageErrors.slice(0, 3));
  await browser.close();
  process.exit(rowCount >= 1 && pageErrors.length === 0 ? 0 : 1);
})();
