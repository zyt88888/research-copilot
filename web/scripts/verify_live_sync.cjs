/**
 * 核验线上部署的产物是否包含本次修复。
 *
 * 为什么不能只看时间戳：发布是「上传目录 → 沙箱重新装依赖 → 启动」，
 * 中间任何一步失败或被跳过，线上跑的都可能不是本地刚构建的产物。
 * 唯一可靠的判据是**线上实际返回的内容里有没有这次的修复标记**。
 *
 * 检查两组标记：
 *  A. 前端静态产物（JS chunk）——本次修复都在前端 bundle 里
 *  B. 后端行为（API 响应）——后端是 Python，运行时加载源码，标记在响应里
 */
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const BASE = process.env.VERIFY_BASE || "https://research-copilot-demo-35667.app.workbuddy.host";
const SHARE = process.env.VERIFY_SHARE || "KDLPLBD2OB";

// 前端 bundle 里必须能找到的标记（任一命中即说明该修复已上线）
const FRONTEND_MARKERS = [
  ["category_counts", "后端分类计数契约（前端消费）"],
  ["cat-count", "分类条计数徽标样式类"],
  ["已为你切换到该分类", "上传后自动切换到论文所在分类"],
  ["你的文库里有", "空态引导：论文在其它学科"],
  ["非 JSON 内容", "apiJson 非 JSON 响应防护"],
];

(async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    headless: true,
  });
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  const url = `${BASE}/?sharecode=${SHARE}`;

  console.log("打开线上站点:", url);
  await page.goto(url, { waitUntil: "networkidle", timeout: 60000 });
  await page.waitForTimeout(2500);

  // 必须先登录再进文库页：**不同路由加载的是不同的 chunk**。
  // 只看登录页的 chunk 会误判「线上没更新」——文库页的 page chunk 与登录页
  // 完全是两个文件（实测登录页 page-a49cea57…、文库页 page-39ab1f29…）。
  const stamp = Date.now().toString().slice(-8);
  const account = `133${stamp}`;
  const password = "Audit12345678";
  await page.goto(`${BASE}/login?sharecode=${SHARE}`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(1000);
  const regTab = page.locator("text=注册").first();
  if (await regTab.count()) { await regTab.click().catch(() => {}); await page.waitForTimeout(500); }
  const ins = page.locator("input");
  await ins.nth(0).fill(account);
  await ins.nth(1).fill(password);
  if (await ins.count() >= 3) await ins.nth(2).fill(password);
  await page.locator(".auth-roles button[aria-pressed]").first().click().catch(() => {});
  await page.locator('button:has-text("注册并登录")').first().click().catch(() => {});
  await page.waitForTimeout(2500);
  await page.goto(`${BASE}/?sharecode=${SHARE}`, { waitUntil: "networkidle", timeout: 60000 });
  await page.waitForTimeout(2500);

  // 收集文库页加载的所有 JS chunk 内容
  const chunks = await page.evaluate(async () => {
    const urls = Array.from(document.querySelectorAll('script[src]'))
      .map(s => s.src).filter(u => u.includes("/_next/static/"));
    const texts = [];
    for (const u of urls) {
      try {
        const r = await fetch(u);
        texts.push(await r.text());
      } catch (e) { /* 单个 chunk 失败不影响整体判断 */ }
    }
    // 也把内联的 __NEXT_DATA__ 与页面源码算进去
    texts.push(document.documentElement.innerHTML);
    return texts.join("\n");
  });

  console.log(`\n收集到前端产物内容 ${(chunks.length / 1024).toFixed(0)} KB\n`);
  const frontendResults = [];
  for (const [marker, desc] of FRONTEND_MARKERS) {
    const hit = chunks.includes(marker);
    frontendResults.push({ marker, desc, hit });
    console.log(`  ${hit ? "[有]" : "[无]"} ${desc}  ← "${marker}"`);
  }

  // 最强判据：线上文库页 chunk 的文件名 hash 与本地构建产物是否一致。
  // hash 一致 → 线上跑的就是本地这份构建，逐字节相同，无需再看标记。
  const onlineChunks = await page.evaluate(() =>
    performance.getEntriesByType("resource")
      .map(e => e.name).filter(u => u.includes("/_next/static/chunks/app/"))
      .map(u => u.split("/").pop()));
  let localChunks = [];
  try {
    const dir = path.join(__dirname, "..", ".next-v43", "static", "chunks", "app");
    localChunks = fs.readdirSync(dir).filter(f => f.startsWith("page-"));
  } catch (e) { /* 本地没有构建产物时跳过这一项 */ }
  const shared = onlineChunks.filter(c => localChunks.includes(c));
  console.log(`\n  线上 app chunk: ${onlineChunks.length} 个，本地: ${localChunks.length} 个`);
  console.log(`  ${shared.length ? "[一致]" : "[不一致]"} hash 相同的 chunk: ${shared.length} 个`
    + (shared.length ? ` → ${shared.slice(0, 3).join(", ")}` : ""));
  const hashMatch = shared.length > 0;

  // 后端行为核验：注册新账号 → 上传 → 检查分类自动切换链路
  console.log("\n=== 后端行为核验（线上真实请求） ===");
  const api = await page.evaluate(async () => {
    const r = await fetch("/api/papers?limit=5", { credentials: "include" });
    const d = await r.json();
    return { keys: Object.keys(d).sort(), counts: d.category_counts };
  });
  console.log("  GET /api/papers 返回字段:", api.keys.join(","));
  console.log("  category_counts 存在:", api.counts !== undefined);
  const apiResults = [
    ["category_counts 字段", api.counts !== undefined],
    ["total_all 字段", api.keys.includes("total_all")],
    ["available_years 字段", api.keys.includes("available_years")],
  ];
  for (const [d, ok] of apiResults) console.log(`  ${ok ? "[有]" : "[无]"} ${d}`);

  // 上传并验证自动切分类
  const VERIFY_DIR = path.join(__dirname, "..", "..", "..", "verify");
  await page.goto(`${BASE}/?sharecode=${SHARE}`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(1800);
  await page.locator('input[type=file]').first()
    .setInputFiles(path.join(VERIFY_DIR, "test-upload-math.pdf")).catch(() => {});
  let switched = false, rows = 0, cat = "";
  for (let i = 0; i < 60; i++) {
    await page.waitForTimeout(1000);
    const st = await page.evaluate(() => {
      const active = document.querySelector(".cat-tab.active");
      return {
        tab: active ? active.innerText.replace(/\s+/g, " ").trim() : "",
        rows: document.querySelectorAll("button.paper-row-head").length,
        counts: document.querySelectorAll(".cat-count").length,
      };
    });
    rows = st.rows; cat = st.tab;
    if (st.rows > 0 && st.tab.includes("数学")) { switched = true; break; }
  }
  console.log(`  上传后自动切到「${cat}」，论文行数 ${rows}，徽标存在: ${await page.locator(".cat-count").count() > 0}`);
  console.log(`  ${switched ? "[有]" : "[无]"} 上传后自动切换到论文所在分类并显示`);

  await browser.close();

  const allFrontend = frontendResults.every(r => r.hit);
  const allApi = apiResults.every(r => r[1]);
  const ok = allFrontend && allApi && switched && hashMatch;
  console.log("\n===== 线上产物核验结论 =====");
  console.log("前端修复标记全部命中:", allFrontend);
  console.log("后端契约字段全部命中:", allApi);
  console.log("上传后自动切换生效:", switched);
  console.log("线上 chunk 与本地构建 hash 一致:", hashMatch);
  console.log(ok ? "\n结论：线上已是本次修改的最新版本。"
    : "\n结论：线上存在未同步的修改。");
  process.exit(ok ? 0 : 1);
})();
