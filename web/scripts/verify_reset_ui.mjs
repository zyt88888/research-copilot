/**
 * 找回密码的前端验收：登录页 →「忘记密码？」→ 邮箱收码 → 设新密码 →
 * 回登录页用新密码登录成功，旧密码被拒。
 *
 * 为什么要真点：后端 `/api/auth/reset` 早就有了，缺的是入口。这个脚本断言
 * 的第一件事就是「登录表单里能找到这个入口」，接口测试永远测不出这一点。
 *
 * 前置：后端已配 SMTP、信落到 MAIL_DIR（默认 data/smtp_ui/mail）、前端 3100 已起。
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

let passed = 0;
let failed = 0;
const check = (label, ok, detail = "") => {
  if (ok) { passed += 1; console.log(`  PASS  ${label}${detail ? `  [${detail}]` : ""}`); }
  else { failed += 1; console.log(`  FAIL  ${label}${detail ? `  [${detail}]` : ""}`); }
};
const step = (n, t) => console.log(`\n[${n}] ${t}`);

function decodeMimeWords(s) {
  return s.replace(/=\?([^?]+)\?([bBqQ])\?([^?]*)\?=/g, (_, _c, enc, data) => (
    enc.toLowerCase() === "b"
      ? Buffer.from(data, "base64").toString("utf8")
      : Buffer.from(data.replace(/_/g, " "), "latin1").toString("utf8")
  ));
}

function headValue(raw, name) {
  const re = new RegExp(`^${name}:((?:[^\\r\\n]|\\r\\n[ \\t])*)`, "mi");
  const m = re.exec(raw);
  if (!m) return "";
  return decodeMimeWords(m[1].replace(/\r\n[ \t]+/g, " ").trim()).replace(/\s+/g, " ");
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

const mailFiles = () => {
  if (!fs.existsSync(MAIL_DIR)) return [];
  return fs.readdirSync(MAIL_DIR).filter((f) => f.endsWith(".eml")).sort();
};

/** 等一封「新的」邮件：数量比发信前多，且主题/正文里能取到 6 位码。 */
async function waitForCode(before, timeoutMs = 20_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const files = mailFiles();
    if (files.length > before) {
      const raw = fs.readFileSync(path.join(MAIL_DIR, files[files.length - 1]), "utf8");
      const subject = headValue(raw, "Subject");
      const body = mimeParts(raw);
      const grab = (s) => (/(?<!\d)(\d{6})(?!\d)/.exec(s) || [])[1] || "";
      const code = grab(body.text) || grab(subject);
      if (/^\d{6}$/.test(code)) return { code, subject };
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  return null;
}

const account = `reset.ui.${Date.now()}@qq.com`;
const oldPassword = "abc12345";
const newPassword = "Newpass!7";
let stage = "boot";

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();

try {
  /* ---------- 先用接口把账号建出来（这一段不是本次要测的重点） ---------- */
  stage = "准备账号";
  let before = mailFiles().length;
  let r = await ctx.request.post(`${BASE}/api/auth/verify/send`, {
    data: { account, purpose: "register" },
  });
  check("注册验证码已发送", r.status() === 200, String(r.status()));
  const regMail = await waitForCode(before);
  check("收到注册邮件", !!regMail, regMail?.subject || "无");
  if (!regMail) throw new Error("没收到注册邮件");
  r = await ctx.request.post(`${BASE}/api/auth/register`, {
    data: {
      account, code: regMail.code, password: oldPassword,
      role: "student", display_name: "找回密码实测", phone: null,
    },
  });
  check("账号已创建", r.status() === 200, String(r.status()));
  r = await ctx.request.post(`${BASE}/api/auth/logout`);
  check("已退出，回到未登录态", (await (await ctx.request.get(`${BASE}/api/auth/me`)).status()) === 401);

  /* ---------- 1. 入口 ---------- */
  stage = "入口";
  await page.goto(`${BASE}/login`, { waitUntil: "networkidle" });
  // 真实路径：用户先在登录框敲了邮箱，发现密码想不起来，再点「忘记密码？」
  await page.fill("#login-account", account);
  const resetLink = page.locator(".auth-link", { hasText: "忘记密码" });
  check("登录表单里有「忘记密码？」", (await resetLink.count()) === 1);
  await resetLink.click();
  await page.waitForTimeout(250);

  stage = "找回密码视图";
  const heading = (await page.locator(".auth-head h2").textContent())?.trim();
  check("标题是「找回密码」", heading === "找回密码", heading || "");
  check("有「← 返回登录」", (await page.locator(".auth-back").count()) === 1);
  check("Tab 在找回密码视图里隐藏", (await page.locator(".auth-tabs").count()) === 0);
  check("账号被带过来（切视图不清空）",
    (await page.inputValue("#reset-account")) === account);

  /* ---------- 2. 发码 ---------- */
  stage = "发码";
  before = mailFiles().length;
  await page.locator(".auth-inline-btn").click();
  await page.waitForSelector(".auth-msg.ok", { timeout: 20_000 });
  const okText = (await page.locator(".auth-msg.ok").first().textContent())?.trim() || "";
  check("提示「若该邮箱已注册」而不是承诺必达", /若该邮箱已注册/.test(okText), okText);
  check("按钮进入倒计时", /s 后重发/.test((await page.locator(".auth-inline-btn").textContent()) || ""));

  const mail = await waitForCode(before);
  check("收到找回密码邮件", !!mail, mail?.subject || "无");
  if (!mail) throw new Error("没收到找回密码邮件");
  console.log(`     主题 ${mail.subject}`);
  console.log(`     取到验证码 ${mail.code}`);

  /* ---------- 3. 填表并提交 ---------- */
  stage = "设置新密码";
  await page.fill("#reset-code", mail.code);
  await page.fill("#reset-password", newPassword);
  await page.fill("#reset-confirm", newPassword);
  await page.waitForTimeout(200);
  check("按钮可点", !(await page.locator(".auth-submit[type=submit]").isDisabled()));
  await page.screenshot({ path: path.join(SHOTS, "stage_c_reset_form.png") });
  await page.locator(".auth-submit[type=submit]").click();

  await page.waitForSelector(".auth-banner.ok", { timeout: 20_000 });
  const doneText = (await page.locator(".auth-banner.ok").textContent())?.trim() || "";
  check("回到登录页并提示密码已重置", /密码已重置/.test(doneText), doneText);
  check("登录 Tab 重新出现", (await page.locator(".auth-tabs").count()) === 1);
  check("账号仍保留", (await page.inputValue("#login-account")) === account);
  await page.screenshot({ path: path.join(SHOTS, "stage_c_reset_done.png") });

  /* ---------- 4. 旧密码必须失效、新密码能登 ---------- */
  stage = "旧密码反证";
  await page.fill("#login-password", oldPassword);
  await page.locator(".auth-submit[type=submit]").click();
  await page.waitForSelector(".auth-banner[role=alert]", { timeout: 20_000 });
  const errText = (await page.locator(".auth-banner[role=alert]").textContent())?.trim() || "";
  check("旧密码被拒且文案不区分账号是否存在", /账号或密码错误/.test(errText), errText);
  check("仍停在登录页", new URL(page.url()).pathname.startsWith("/login"));

  stage = "新密码登录";
  await page.fill("#login-password", newPassword);
  await page.locator(".auth-submit[type=submit]").click();
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30_000 });
  await page.waitForSelector(".user-menu", { timeout: 20_000 });
  check("新密码登录成功", !new URL(page.url()).pathname.startsWith("/login"), new URL(page.url()).pathname);
  const name = (await page.locator(".user-name").first().textContent())?.trim();
  check("顶栏是同一个账号", name === "找回密码实测", name || "");

  console.log(`\n${"=".repeat(56)}`);
  console.log(`账号 ${account}  新密码 ${newPassword}`);
  console.log(`结果：${passed} passed / ${failed} failed`);
} catch (e) {
  console.log(`\n中断于「${stage}」：${e.message}`);
  failed += 1;
  await page.screenshot({ path: path.join(SHOTS, "stage_c_reset_error.png") }).catch(() => {});
} finally {
  await browser.close();
}

process.exit(failed === 0 ? 0 : 1);
