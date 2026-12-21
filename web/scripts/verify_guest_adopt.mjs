/**
 * 4.7 加分项的浏览器验收：游客传一篇 → 顶栏说「注册并保留 1 篇」→
 * 点进去注册 → 注册完直接在新账号里看到那篇。
 *
 * 为什么要走 UI：后端单测能证明数据行改了 user_id，但证明不了「用户点得到的
 * 按钮文案是否诚实」。上一版这里写的是「当前文库不会自动迁移」，现在真迁移了，
 * 文案、入口参数（keep=1）、注册页提示条必须一起对，否则用户会以为数据丢了。
 *
 * 前置：run_smtp_ui.ps1 起好三件套（后端 8000 / 前端 3100 / SMTP 2536）。
 */
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, "..", "..");
const BASE = process.env.BASE || "http://127.0.0.1:3100";
const MAIL_DIR = process.env.MAIL_DIR || path.join(REPO, "data", "smtp_ui", "mail");
const SHOTS = path.join(REPO, "docs", "screenshots");
const FIXTURE = path.join(REPO, "backend", "tests", "load", "fixtures", "load_1mb.pdf");

let passed = 0;
let failed = 0;
const check = (label, ok, detail = "") => {
  if (ok) { passed += 1; console.log(`  PASS  ${label}${detail ? `  [${detail}]` : ""}`); }
  else { failed += 1; console.log(`  FAIL  ${label}${detail ? `  [${detail}]` : ""}`); }
};
const step = (n, t) => console.log(`\n[${n}] ${t}`);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function headValue(raw, name) {
  const m = new RegExp(`^${name}:((?:[^\\r\\n]|\\r\\n[ \\t])*)`, "mi").exec(raw);
  if (!m) return "";
  return m[1].replace(/\r\n[ \t]+/g, " ").trim();
}

function mimeParts(raw) {
  const m = /boundary="?([^"\r\n;]+)"?/i.exec(raw);
  const parts = m ? raw.split(`--${m[1]}`) : [raw];
  const out = { html: "", text: "" };
  for (const p of parts) {
    const type = /content-type:\s*text\/(html|plain)/i.exec(p);
    if (!type) continue;
    const cut = p.indexOf("\r\n\r\n");
    let body = cut >= 0 ? p.slice(cut + 4) : p;
    body = body.replace(/\r\n$/, "");
    if (/content-transfer-encoding:\s*base64/i.test(p)) {
      body = Buffer.from(body.replace(/\s/g, ""), "base64").toString("utf8");
    }
    if (type[1].toLowerCase() === "html") out.html = body;
    else out.text = body;
    if (out.html && out.text) break;
  }
  return out;
}

const mailCount = () => (fs.existsSync(MAIL_DIR)
  ? fs.readdirSync(MAIL_DIR).filter((f) => f.endsWith(".eml")).length : 0);

async function waitForCode(before, timeoutMs = 20_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const files = fs.existsSync(MAIL_DIR)
      ? fs.readdirSync(MAIL_DIR).filter((f) => f.endsWith(".eml")).sort() : [];
    if (files.length > before) {
      const raw = fs.readFileSync(path.join(MAIL_DIR, files[files.length - 1]), "utf8");
      const body = mimeParts(raw);
      const grab = (s) => (/(?<!\d)(\d{6})(?!\d)/.exec(s) || [])[1] || "";
      const code = grab(body.text) || grab(headValue(raw, "Subject"));
      if (/^\d{6}$/.test(code)) return code;
    }
    await sleep(300);
  }
  return "";
}

const account = `adopt.ui.${Date.now()}@qq.com`;
const password = "abc12345";

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();
let stage = "boot";

try {
  /* ---------- 1. 游客身份 + 用接口传一篇（上传不是本次要测的路径） ---------- */
  stage = "游客上传";
  let r = await ctx.request.post(`${BASE}/api/auth/guest`);
  check("游客会话已建立", r.status() === 200, String(r.status()));
  const blob = fs.readFileSync(FIXTURE);
  r = await ctx.request.post(`${BASE}/api/papers/upload`, {
    // sync=true 走同步解析：异步任务要 spawn 子进程，本机沙箱会把进程池杀成
    // BrokenProcessPool。本次要验的是「游客数据能否迁到新账号」，不是任务队列。
    multipart: {
      sync: "true",
      file: { name: "guest-adopt.pdf", mimeType: "application/pdf", buffer: blob },
    },
  });
  check("上传已入库", r.status() === 200, String(r.status()));

  let total = 0;
  for (let i = 0; i < 90; i += 1) {
    const list = await (await ctx.request.get(`${BASE}/api/papers?limit=10`)).json();
    total = list.total || 0;
    const items = list.papers || [];
    if (total > 0 && items.every((p) => p.status === "ready")) break;
    await sleep(1000);
  }
  check("论文已解析入库", total === 1, `total=${total}`);

  /* ---------- 2. 顶栏提示条 ---------- */
  stage = "提示条";
  await page.goto(`${BASE}/`, { waitUntil: "networkidle" });
  await page.waitForSelector(".guest-banner", { timeout: 15_000 });
  const cta = (await page.locator(".guest-banner-cta").textContent())?.trim() || "";
  check("CTA 写明保留数量", /注册并保留 1 篇/.test(cta), cta);
  const note = (await page.locator(".guest-banner-note").textContent())?.trim() || "";
  check("备注承诺会转过去", /会转到新账号/.test(note), note);
  await page.screenshot({ path: path.join(SHOTS, "stage_c_guest_adopt_banner.png") });

  /* ---------- 3. 注册页带着 keep=1 ---------- */
  stage = "注册";
  await page.locator(".guest-banner-cta").click();
  await page.waitForURL(/\/login\?.*mode=register/, { timeout: 15_000 });
  check("落到注册 Tab 且带 keep=1", /keep=1/.test(page.url()), page.url());
  // 直接读文本断言：`locator(sel, {hasText})` 与 `filter({hasText})` 在这个
  // Playwright 版本上对中文都返回 0（allTextContents 却能拿到），不值得继续绕
  await page.waitForTimeout(300);
  const tipText = (await page.locator(".auth-banner").first().textContent()) || "";
  check("注册页提示会迁移", /游客数据/.test(tipText), tipText.trim());

  await page.fill("#reg-account", account);
  const before = mailCount();
  await page.locator(".auth-inline-btn").click();
  // 发码失败会显示 .auth-msg.err（例如同一 IP 每小时 10 条），不要只等成功态
  await page.waitForSelector(".auth-msg.ok, .auth-msg.err", { timeout: 20_000 });
  if (await page.locator(".auth-msg.err").count()) {
    const e = (await page.locator(".auth-msg.err").first().textContent())?.trim();
    throw new Error(`发码失败：${e}`);
  }
  const code = await waitForCode(before);
  check("收到注册验证码", /^\d{6}$/.test(code), code);
  await page.fill("#reg-code", code);
  await page.fill("#reg-password", password);
  await page.fill("#reg-confirm", password);
  await page.locator('.auth-roles [role="radio"]', { hasText: "学生" }).click();
  await page.locator(".auth-check input[type=checkbox]").check();
  await page.locator(".auth-submit[type=submit]").click();
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30_000 });

  /* ---------- 4. 数据跟过来了 ---------- */
  stage = "迁移结果";
  await page.waitForSelector(".paper-row", { timeout: 20_000 });
  check("新账号里能看到那篇", (await page.locator(".paper-row").count()) >= 1);
  check("游客提示条已消失", (await page.locator(".guest-banner").count()) === 0);
  const me = await (await ctx.request.get(`${BASE}/api/auth/me`)).json();
  check("当前身份是注册用户", me.user?.is_guest === 0 || me.user?.is_guest === false,
    String(me.user?.is_guest));
  await page.screenshot({ path: path.join(SHOTS, "stage_c_guest_adopt_after.png") });

  console.log(`\n${"=".repeat(56)}`);
  console.log(`账号 ${account}`);
  console.log(`结果：${passed} passed / ${failed} failed`);
} catch (e) {
  console.log(`\n中断于「${stage}」：${e.message}`);
  failed += 1;
  await page.screenshot({ path: path.join(SHOTS, "stage_c_guest_adopt_error.png") }).catch(() => {});
} finally {
  await browser.close();
}

process.exit(failed === 0 ? 0 : 1);
