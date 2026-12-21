/**
 * 扫码登录全链路实拍。
 *
 * 用两个独立的 browser context 模拟「电脑」和「手机」：它们不共享 cookie，
 * 所以手机上的确认是真的另一次会话，而不是同一个页面自己点自己。
 *
 * 产出：
 *   docs/screenshots/scan_login_qr.png      PC 登录页（二维码 + 等待状态）
 *   docs/screenshots/scan_notready.png      PC 登录页（微信通道未开通时的说明）
 *   docs/screenshots/scan_phone.png         手机端确认页
 *   docs/screenshots/scan_onboard.png       资料完善页
 *   docs/screenshots/scan_done.png          填完资料后的文库
 */
const { chromium } = require("@playwright/test");
const fs = require("fs");

const BASE = process.env.BASE || "http://127.0.0.1:3101";
const OUT = process.env.OUT || "../docs/screenshots";

async function main() {
  if (!fs.existsSync(OUT)) fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();

  // ---------- 电脑端 ----------
  const pc = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await pc.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push("console: " + m.text().slice(0, 200));
  });

  // 出票请求里拿 tid：二维码是一张 data URL，从 DOM 里抠不出来。
  // 监听必须**在导航之前**注册——票据是面板挂载时立刻要的，等到
  // waitForSelector 之后再去等，响应早就回完了，只能等到超时。
  const ticketP = page
    .waitForResponse((r) => r.url().includes("/oauth/demo/ticket"), { timeout: 15000 })
    .then((r) => r.json());

  await page.goto(`${BASE}/login`, { waitUntil: "networkidle" });
  await page.waitForSelector(".scan-tabs");

  const tabs = await page.locator(".scan-tabs button").allTextContents();
  console.log("通道页签:", tabs.map((t) => t.trim()).join(" | "));

  const ticketResp = await ticketP;
  console.log("票据:", ticketResp.tid, "有效期", ticketResp.expires_in, "秒");

  // 等二维码真的画出来（不是占位图）
  await page.waitForSelector(".scan-qr", { timeout: 15000 });
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${OUT}/scan_login_qr.png` });
  console.log("PC 二维码已渲染");

  // 未开通通道的说明页用**另一个页面**拍：在主流程页面上切页签会卸载
  // DemoScan、停掉轮询，后面手机确认完 PC 就收不到结果了。
  const side = await pc.newPage();
  await side.goto(`${BASE}/login`, { waitUntil: "networkidle" });
  await side.waitForSelector(".scan-tabs");
  await side.locator(".scan-tabs button", { hasText: "微信" }).click();
  await side.waitForSelector(".scan-stub");
  const missing = await side.locator(".scan-missing code").allTextContents();
  console.log("微信未开通，缺:", missing);
  await side.screenshot({ path: `${OUT}/scan_notready.png` });
  await side.close();

  // ---------- 手机端 ----------
  const phone = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    deviceScaleFactor: 2,
  });
  const mobile = await phone.newPage();
  await mobile.goto(`${BASE}/o/${ticketResp.tid}`, { waitUntil: "networkidle" });
  await mobile.waitForSelector(".confirm-btn", { timeout: 15000 });
  const headline = await mobile.locator(".confirm-card h1").textContent();
  console.log("手机页标题:", headline);
  await mobile.fill("#cf-name", "陈老师");
  await mobile.screenshot({ path: `${OUT}/scan_phone.png` });

  await mobile.locator(".confirm-btn").click();
  await mobile.waitForSelector(".confirm-icon.ok", { timeout: 15000 });
  console.log("手机端已确认");

  // ---------- 电脑端应当自动落到资料页 ----------
  await page.waitForURL((u) => u.pathname.startsWith("/onboard"), { timeout: 20000 });
  await page.waitForSelector(".onboard-form", { timeout: 15000 });
  const prefill = await page.locator("#ob-name").inputValue();
  console.log("资料页已打开，预填称呼:", prefill);
  await page.screenshot({ path: `${OUT}/scan_onboard.png` });

  await page.fill("#ob-inst", "示范大学");
  await page.fill("#ob-dept", "计算机科学与技术学院");
  await page.fill("#ob-field", "自然语言处理");
  await page.locator(".onboard-roles button", { hasText: "科研工作者" }).click();
  await page.locator(".onboard-submit").click();

  await page.waitForURL((u) => !u.pathname.startsWith("/onboard"), { timeout: 20000 });
  await page.waitForTimeout(1500);
  console.log("填完资料后落地:", new URL(page.url()).pathname);
  const who = await page.locator(".usermenu-name, .usermenu button, .user-menu").first()
    .textContent().catch(() => "");
  console.log("顶栏用户区:", (who || "").trim().slice(0, 40));
  await page.screenshot({ path: `${OUT}/scan_done.png` });

  // 资料补完后 428 应该消失：直接打接口确认
  const after = await page.evaluate(async () => {
    const r = await fetch("/api/papers?limit=1", { credentials: "include" });
    return r.status;
  });
  console.log("补完资料后 /api/papers:", after);

  if (errors.length) console.log("页面错误:", errors.slice(0, 5));
  else console.log("无 JS 报错");

  await browser.close();
}

main().catch((e) => {
  console.error("ERR", e.message);
  process.exit(1);
});
