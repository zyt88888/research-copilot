/**
 * 全页面巡检：真实浏览器逐个打开所有页面，记录 pageerror 与控制台错误。
 *
 * 背景：之前的验证只覆盖首页与文库页。竞赛演示/评委访问的往往是
 * /chat、/compare、/copilot、/graph、/reader、/settings 这些页面，
 * 任何一个在「空文库 / 新账号」状态下崩掉，用户看到的都是
 * 「这网站坏了」。静态扫描查不出这类问题——必须真的打开每个页面。
 *
 * 每页都在**新账号 + 空文库**这个最苛刻的条件下访问：
 * 空数组、undefined、null 响应最容易在这种状态下打脸。
 */
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const BASE = process.env.VERIFY_BASE || "http://127.0.0.1:3000";
const SHARE = process.env.VERIFY_SHARE || "";
const VERIFY_DIR = path.join(__dirname, "..", "..", "..", "verify");
const OUT = path.join(VERIFY_DIR, "pages");
fs.mkdirSync(OUT, { recursive: true });

// 全部业务页面（排除 /login、/onboard、/o/*：它们需要特定前置状态）
const PAGES = [
  ["/", "home"],
  ["/chat", "chat"],
  ["/compare", "compare"],
  ["/copilot", "copilot"],
  ["/graph", "graph"],
  ["/reader", "reader"],
  ["/track", "track"],
  ["/settings", "settings"],
  ["/help", "help"],
  ["/agent", "agent"],
];

const IGNORE = /401|Unauthorized|Failed to load resource|net::ERR_ABORTED|the server responded with a status of 4/i;

(async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    headless: true,
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();

  let current = "";
  const findings = [];

  page.on("pageerror", (e) => {
    findings.push({ page: current, kind: "pageerror", text: String(e.message || e) });
    console.log(`  [PAGEERROR] ${current}: ${e.message}`);
  });
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    const t = m.text();
    if (IGNORE.test(t)) return;
    findings.push({ page: current, kind: "console", text: t.slice(0, 300) });
    console.log(`  [CONSOLE] ${current}: ${t.slice(0, 200)}`);
  });

  // 注册一个全新账号
  const stamp = Date.now().toString().slice(-8);
  const account = `137${stamp}`;
  const password = "Audit12345678";
  console.log("注册账号:", account);
  await page.goto(`${BASE}/login`, { waitUntil: "domcontentloaded" });
  if (SHARE) await page.goto(`${BASE}/login?sharecode=${SHARE}`, { waitUntil: "domcontentloaded" }).catch(() => {});
  await page.waitForTimeout(1000);
  const regTab = page.locator("text=注册").first();
  if (await regTab.count()) { await regTab.click().catch(() => {}); await page.waitForTimeout(500); }
  const inputs = page.locator("input");
  await inputs.nth(0).fill(account);
  await inputs.nth(1).fill(password);
  if (await inputs.count() >= 3) await inputs.nth(2).fill(password);
  const roleBtn = page.locator(".auth-roles button[aria-pressed]").first();
  if (await roleBtn.count()) await roleBtn.click().catch(() => {});
  await page.locator('button:has-text("注册并登录")').first().click().catch(() => {});
  await page.waitForTimeout(2500);
  console.log("注册后 URL:", page.url());
  if (page.url().includes("/onboard")) {
    console.log("需要补资料");
    await page.goto(`${BASE}/`, { waitUntil: "domcontentloaded" });
  }

  // 逐页巡检
  for (const [route, name] of PAGES) {
    current = route;
    console.log(`\n[${route}]`);
    const before = findings.length;
    try {
      await page.goto(`${BASE}${route}`, { waitUntil: "domcontentloaded", timeout: 30000 });
      await page.waitForTimeout(2600);
      // 触发页面内的懒加载/交互渲染
      await page.mouse.wheel(0, 600);
      await page.waitForTimeout(700);
      const bodyText = await page.evaluate(() => document.body.innerText.slice(0, 400));
      const hasErrorUi = /页面出错了|Application error|Something went wrong/i.test(bodyText);
      const newCount = findings.length - before;
      console.log(`  新增问题: ${newCount}${hasErrorUi ? "  [!! 页面显示错误兜底 UI]" : ""}`);
      if (hasErrorUi) {
        findings.push({ page: route, kind: "error-ui", text: bodyText.slice(0, 200) });
      }
      await page.screenshot({ path: path.join(OUT, `${name}.png`) });
    } catch (e) {
      console.log(`  [NAV ERROR] ${e.message.slice(0, 160)}`);
      findings.push({ page: route, kind: "nav", text: e.message.slice(0, 200) });
    }
  }

  fs.writeFileSync(path.join(OUT, "page-audit.json"), JSON.stringify(findings, null, 2));
  console.log("\n===== 全页面巡检汇总 =====");
  const byPage = {};
  for (const f of findings) {
    byPage[f.page] = byPage[f.page] || [];
    byPage[f.page].push(`${f.kind}: ${f.text.slice(0, 120)}`);
  }
  for (const [p, list] of Object.entries(byPage)) {
    console.log(`\n${p}  (${list.length})`);
    list.slice(0, 5).forEach((x) => console.log("   -", x));
  }
  console.log(`\n总计问题: ${findings.length}`);
  await browser.close();
  process.exit(findings.length > 0 ? 1 : 0);
})();
