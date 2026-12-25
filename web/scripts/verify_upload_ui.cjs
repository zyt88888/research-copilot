/**
 * 上传链路端到端回归（Playwright + 本机 Edge）。
 *
 * 覆盖用户反馈的三个真实故障：
 *   1. 单文件上传后 `Cannot read properties of undefined (reading 'name')` 页面崩溃；
 *   2. 异步解析判为重时任务卡在「检测到重复，等待确认」，无确认入口；
 *   3. 批量上传报错 / 假失败。
 *
 * 用法：
 *   node web/scripts/verify_upload_ui.cjs
 *   VERIFY_BASE=https://... VERIFY_SHARE=... node web/scripts/verify_upload_ui.cjs
 */
const { chromium } = require("@playwright/test");
const fs = require("node:fs");
const path = require("node:path");

const BASE = process.env.VERIFY_BASE || "http://127.0.0.1:3000";
const SHARE = process.env.VERIFY_SHARE || "";
const ACCOUNT = process.env.VERIFY_ACCOUNT || "15182200051";
const PASSWORD = process.env.VERIFY_PASSWORD || "kyxzs12345678";
const ROOT = path.resolve(__dirname, "../..");
const UNIQUE_PDF = process.env.VERIFY_UNIQUE_PDF
  || path.resolve(ROOT, "../verify/test-upload-unique.pdf");
const DUP_PDF = path.resolve(ROOT, "data/uploads/1409.0473.pdf");
const OUT = path.resolve(ROOT, "../verify");
fs.mkdirSync(OUT, { recursive: true });

const withShare = (u) => SHARE ? `${u}${u.includes("?") ? "&" : "?"}sharecode=${SHARE}` : u;

async function waitJob(page, filename, statuses, timeout = 120000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    const jobs = await page.evaluate(async () => {
      const r = await fetch("/api/jobs?limit=20", { credentials: "include" });
      return (await r.json()).jobs || [];
    });
    const hit = jobs.find(j => j.filename === filename && statuses.includes(j.status));
    if (hit) return hit;
    await page.waitForTimeout(500);
  }
  const jobs = await page.evaluate(async () => {
    const r = await fetch("/api/jobs?limit=20", { credentials: "include" });
    return (await r.json()).jobs || [];
  });
  throw new Error(`等待任务超时 ${filename} (${statuses.join("/")})，当前: `
    + JSON.stringify(jobs.slice(0, 3).map(j => ({ f: j.filename, s: j.status, m: j.message }))));
}

async function paperCount(page) {
  return page.evaluate(async () => {
    const r = await fetch("/api/papers?limit=1", { credentials: "include" });
    return (await r.json()).total;
  });
}

async function upload(page, files) {
  await page.locator('input[type="file"]').setInputFiles(files);
}

(async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    headless: true,
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error" && !/favicon|404/.test(m.text())) errors.push(`console: ${m.text()}`);
  });

  const report = { base: BASE, errors, steps: {} };
  const loginUrl = withShare(`${BASE}/login?next=%2F`);
  await page.goto(loginUrl, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("#auth-account", { timeout: 30000 });
  await page.fill("#auth-account", ACCOUNT);
  await page.fill("#auth-password", PASSWORD);
  await page.click("button.auth-submit");
  await page.waitForURL((u) => !u.pathname.includes("/login"), { timeout: 45000 });
  await page.waitForSelector(".paper-row", { timeout: 45000 });

  const createdIds = [];
  const baseline = await paperCount(page);
  report.steps.baseline = baseline;

  // ---- 1. 单文件新论文：验证不崩溃、任务完成入库 ----
  await upload(page, UNIQUE_PDF);
  const uniqueName = path.basename(UNIQUE_PDF);
  await waitJob(page, uniqueName, ["done", "failed", "duplicate"], 120000);
  const uniqueJob = await waitJob(page, uniqueName, ["done", "failed", "duplicate"], 1000);
  report.steps.uniqueUpload = { status: uniqueJob.status, message: uniqueJob.message };
  const crashed1 = await page.locator("text=页面出错了").count();
  report.steps.uniqueUpload.crashed = crashed1;
  report.steps.uniqueUpload.afterCount = await paperCount(page);
  if (uniqueJob.status === "done") {
    createdIds.push(uniqueJob.result?.paper_id || "");
  }
  await page.screenshot({ path: path.join(OUT, "10-upload-unique.png") });

  // ---- 1b. 覆盖旧记录（删旧留新）：用刚上传的临时论文自测，不碰演示库 ----
  if (uniqueJob.status === "done") {
    await upload(page, UNIQUE_PDF);
    const ovJob = await waitJob(page, uniqueName, ["duplicate", "failed"], 120000);
    const ovBtn = page.locator('button[type="button"]', { hasText: "覆盖旧记录" }).first();
    await ovBtn.waitFor({ timeout: 20000 });
    const beforeOv = await paperCount(page);
    await ovBtn.click();
    await page.waitForTimeout(2500);
    const afterOv = await paperCount(page);
    report.steps.overwriteDecision = {
      status: ovJob.status, before: beforeOv, after: afterOv,
      targetMatched: ovJob.duplicate?.paper_id === uniqueJob.result?.paper_id,
    };
    await page.screenshot({ path: path.join(OUT, "10b-upload-overwrite.png") });
  }

  // ---- 2. 重复论文：任务条必须出现确认按钮，并可并存入库 ----
  const dupName = path.basename(DUP_PDF);
  await upload(page, DUP_PDF);
  const dupJob = await waitJob(page, dupName, ["duplicate", "failed"], 120000);
  report.steps.duplicateDetected = { status: dupJob.status, error_code: dupJob.error_code };
  await page.waitForTimeout(800);
  const keepBtn = page.locator('button[type="button"]', { hasText: "并存入库" }).first();
  await keepBtn.waitFor({ timeout: 20000 }); // 终态任务靠轮询同步，最多 10s
  report.steps.duplicateButtons = await page.locator("button", { hasText: /覆盖旧记录|并存入库|不入库/ }).count();
  await page.screenshot({ path: path.join(OUT, "11-duplicate-buttons.png") });
  await keepBtn.click();
  await page.waitForTimeout(2500);
  const afterKeep = await paperCount(page);
  report.steps.keepDecision = { afterCount: afterKeep, delta: afterKeep - baseline };
  // 瘦字段列表不含 filename，按标题找出并存入库那篇的新 id 以便清理
  const expectedAfterUnique = baseline + (uniqueJob.status === "done" ? 1 : 0);
  if (afterKeep > expectedAfterUnique) {
    const q = encodeURIComponent((dupJob.duplicate?.title || "NEURAL MACHINE TRANSLATION").slice(0, 24));
    const sameTitle = await page.evaluate(async (qq) => {
      const r = await fetch(`/api/papers?limit=100&q=${qq}`, { credentials: "include" });
      return (await r.json()).papers || [];
    }, q);
    const oldId = dupJob.duplicate?.paper_id;
    for (const p of sameTitle) if (p.id !== oldId) createdIds.push(p.id);
  }
  await page.screenshot({ path: path.join(OUT, "11-upload-duplicate-keep.png") });

  // ---- 3. 重复论文选「不入库」：任务清除且论文数不变 ----
  await upload(page, DUP_PDF);
  await waitJob(page, dupName, ["duplicate", "failed"], 120000);
  await page.waitForTimeout(800);
  const beforeSkip = await paperCount(page);
  const skipBtn = page.locator('button[type="button"]', { hasText: "不入库" }).first();
  await skipBtn.waitFor({ timeout: 20000 });
  await skipBtn.click();
  await page.waitForTimeout(1500);
  report.steps.skipDecision = { before: beforeSkip, after: await paperCount(page) };

  // ---- 4. 批量上传（1 新 + 1 重复）----
  await upload(page, [UNIQUE_PDF, DUP_PDF]);
  await page.waitForTimeout(3000);
  const batchJobs = await page.evaluate(async () => {
    const r = await fetch("/api/jobs?limit=20", { credentials: "include" });
    return ((await r.json()).jobs || []).slice(0, 4).map(j => ({ f: j.filename, s: j.status }));
  });
  report.steps.batch = { jobs: batchJobs, crashed: await page.locator("text=页面出错了").count() };
  await page.screenshot({ path: path.join(OUT, "12-upload-batch.png") });

  // ---- 清理测试产生的论文与任务 ----
  const cleanup = await page.evaluate(async (ids) => {
    const out = [];
    for (const id of ids) {
      if (!id) continue;
      const r = await fetch(`/api/papers/${id}`, { method: "DELETE", credentials: "include" });
      out.push({ id, status: r.status });
    }
    const jobs = await (await fetch("/api/jobs?limit=50", { credentials: "include" })).json();
    for (const j of jobs.jobs || []) {
      await fetch(`/api/jobs/${j.job_id}?purge=true`, { method: "DELETE", credentials: "include" });
    }
    return out;
  }, createdIds);
  report.steps.cleanup = cleanup;
  report.steps.finalCount = await paperCount(page);
  report.passed = errors.length === 0
    && report.steps.uniqueUpload.status === "done"
    && report.steps.uniqueUpload.crashed === 0
    && report.steps.duplicateButtons >= 3
    && report.steps.batch.crashed === 0
    && report.steps.finalCount === baseline
    && (!report.steps.overwriteDecision
      || (report.steps.overwriteDecision.after === report.steps.overwriteDecision.before
        && report.steps.overwriteDecision.targetMatched));

  console.log(JSON.stringify(report, null, 2));
  await browser.close();
  process.exit(report.passed ? 0 : 1);
})().catch((e) => {
  console.error("VERIFY FAILED:", e);
  process.exit(1);
});
