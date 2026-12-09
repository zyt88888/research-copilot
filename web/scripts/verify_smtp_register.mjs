/**
 * 4.11 第 10 条的前端一半：在真实浏览器里点「获取验证码」→ 从收到的邮件里
 * 取码 → 填回表单 → 注册成功。
 *
 * 为什么要走 UI 而不是只调接口：接口通不代表用户能用。倒计时按钮、短信未
 * 开通时手机号的处置、协议勾选、注册后顶栏的用户区，这些都只有真点一遍才
 * 看得见。
 *
 * 前置：后端已配 SMTP 且收到信会落到 MAIL_DIR（默认 data/smtp_ui/mail）；
 *      前端 3100 已起。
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
const OUT = path.join(REPO, "data", "smtp_ui");

let passed = 0;
let failed = 0;
const check = (label, ok, detail = "") => {
  if (ok) { passed += 1; console.log(`  PASS  ${label}${detail ? `  [${detail}]` : ""}`); }
  else { failed += 1; console.log(`  FAIL  ${label}${detail ? `  [${detail}]` : ""}`); }
};
const step = (n, t) => console.log(`\n[${n}] ${t}`);

/** 解码 RFC 2047 的 =?utf-8?b?...?= —— 主题里的验证码就是这样编的。 */
function decodeMimeWords(s) {
  return s.replace(/=\?([^?]+)\?([bBqQ])\?([^?]*)\?=/g, (_, _charset, enc, data) => {
    if (enc.toLowerCase() === "b") {
      return Buffer.from(data, "base64").toString("utf8");
    }
    return Buffer.from(data.replace(/_/g, " "), "latin1").toString("utf8");
  });
}

/** 取头部字段，跨折行（续行以空格/Tab 开头）。 */
function headValue(raw, name) {
  const re = new RegExp(`^${name}:((?:[^\\r\\n]|\\r\\n[ \\t])*)`, "mi");
  const m = re.exec(raw);
  if (!m) return "";
  // 折行处补的空格会跟原文里的空格叠成两个，收成一个纯粹为了日志好读
  return decodeMimeWords(m[1].replace(/\r\n[ \t]+/g, " ").trim()).replace(/\s+/g, " ");
}

/** 从原始 MIME 里取 text/html 与 text/plain —— 只为截图与读码，够用即可。 */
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

const newestMail = () => {
  if (!fs.existsSync(MAIL_DIR)) return null;
  const files = fs.readdirSync(MAIL_DIR).filter((f) => f.endsWith(".eml")).sort();
  return files.length ? path.join(MAIL_DIR, files[files.length - 1]) : null;
};

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();

const account = `smtp.ui.${Date.now()}@qq.com`;
const password = "abc12345";

try {
  step(1, "打开注册页");
  await page.goto(`${BASE}/login?mode=register`, { waitUntil: "networkidle" });
  const regTab = page.locator('.auth-tabs [role="tab"]').nth(1);
  check("落在注册 Tab", (await regTab.getAttribute("aria-selected")) === "true");
  const hintText = await page.locator('label[for="reg-account"] .hint').textContent();
  check("账号标签写明「仅支持邮箱」", /仅支持邮箱/.test(hintText || ""), hintText?.trim());

  step(2, "未配短信时，填手机号必须被拦住（截图）");
  await page.fill("#reg-account", "13800138000");
  await page.waitForTimeout(700);
  const warn = page.locator(".auth-msg.warn");
  const warnText = (await warn.count()) ? (await warn.first().textContent())?.trim() : "";
  check("出现警告「短信通道未开通」", /短信通道未开通/.test(warnText || ""), warnText);
  const sendDisabled = await page.locator(".auth-inline-btn").isDisabled();
  check("「获取验证码」按钮已禁用", sendDisabled);
  const ph = await page.getAttribute("#reg-account", "placeholder");
  check("输入框只提示邮箱格式", ph === "you@example.com", ph || "");
  await page.screenshot({ path: path.join(SHOTS, "stage_c_smtp_phone_disabled.png") });

  step(3, "换成邮箱并请求验证码");
  await page.fill("#reg-account", "");
  await page.fill("#reg-account", account);
  await page.waitForTimeout(400);
  check("填邮箱后按钮恢复可点", !(await page.locator(".auth-inline-btn").isDisabled()));
  await page.locator(".auth-inline-btn").click();
  await page.waitForSelector(".auth-msg.ok", { timeout: 20_000 });
  const okText = (await page.locator(".auth-msg.ok").first().textContent())?.trim();
  check("提示「验证码已发送」", /验证码已发送/.test(okText || ""), okText);
  check("按钮进入倒计时", /s 后重发/.test((await page.locator(".auth-inline-btn").textContent()) || ""));

  step(4, "SMTP 侧真的有这封信");
  let mail = null;
  for (let i = 0; i < 40 && !mail; i += 1) {
    mail = newestMail();
    if (!mail) await page.waitForTimeout(300);
  }
  check("收到 .eml", !!mail, mail ? path.basename(mail) : "无");
  if (!mail) throw new Error("没有收到邮件，后续步骤无法进行");
  const raw = fs.readFileSync(mail, "utf8");
  const subject = headValue(raw, "Subject");
  const body = mimeParts(raw);
  const grab = (s) => (/(?<!\d)(\d{6})(?!\d)/.exec(s) || [])[1] || "";
  // 正文里找最稳（主题是 RFC 2047 编码的，得先解码才能看到码）
  const code = grab(body.text) || grab(subject);
  console.log(`     主题 ${subject}`);
  console.log(`     取到验证码 ${code}`);
  check("从邮件里取到 6 位码", /^\d{6}$/.test(code), code);

  step(5, "填完表单并提交");
  await page.fill("#reg-code", code);
  await page.fill("#reg-password", password);
  await page.fill("#reg-confirm", password);
  await page.locator('.auth-roles [role="radio"]', { hasText: "教师" }).click();
  await page.fill("#reg-name", "SMTP 实测");
  await page.locator(".auth-check input[type=checkbox]").check();
  await page.waitForTimeout(200);
  check("提交按钮可点", !(await page.locator(".auth-submit").isDisabled()));
  await page.locator(".auth-submit").click();

  step(6, "注册即登录");
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 30_000 });
  await page.waitForSelector(".user-menu", { timeout: 20_000 });
  const nickname = (await page.locator(".user-name").first().textContent())?.trim();
  check("顶栏显示昵称", nickname === "SMTP 实测", nickname || "");
  const roleBadge = (await page.locator(".user-role").first().textContent())?.trim();
  check("身份徽标是「教师」", roleBadge === "教师", roleBadge || "");
  check("已离开登录页", !new URL(page.url()).pathname.startsWith("/login"), new URL(page.url()).pathname);
  await page.screenshot({ path: path.join(SHOTS, "stage_c_smtp_registered.png") });

  step(7, "截一封邮件原文（HTML 版渲染出来）");
  check("邮件含 HTML 版", body.html.length > 0, `${body.html.length} 字符`);
  check("邮件含纯文本版", body.text.includes(code), `${body.text.length} 字符`);
  fs.mkdirSync(OUT, { recursive: true });
  fs.writeFileSync(path.join(OUT, "mail_preview.html"), body.html, "utf8");
  fs.copyFileSync(mail, path.join(OUT, "mail.eml"));
  const shot = await ctx.newPage();
  await shot.setViewportSize({ width: 680, height: 620 });
  await shot.setContent(
    `<body style="margin:0;background:#f3f4f6;padding:16px">${body.html}</body>`,
    { waitUntil: "load" },
  );
  // 按内容高度裁：fullPage 会取 max(内容, 视口)，底部留一大片灰
  const card = await shot.locator("body > div").first().boundingBox();
  const height = Math.ceil((card?.y ?? 16) + (card?.height ?? 300) + 16);
  await shot.screenshot({
    path: path.join(SHOTS, "stage_c_smtp_mail.png"),
    clip: { x: 0, y: 0, width: 680, height },
  });
  await shot.close();

  console.log(`\n${"=".repeat(56)}`);
  console.log(`账号 ${account}`);
  console.log(`结果：${passed} passed / ${failed} failed`);
} catch (e) {
  console.log(`\n中断：${e.message}`);
  failed += 1;
  await page.screenshot({ path: path.join(SHOTS, "stage_c_smtp_error.png") }).catch(() => {});
} finally {
  await browser.close();
}

process.exit(failed === 0 ? 0 : 1);
