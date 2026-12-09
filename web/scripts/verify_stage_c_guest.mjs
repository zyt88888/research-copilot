/**
 * 阶段 C-4 验收：游客黄色提示条。
 *
 * 用法（先让站点跑起来，二选一）：
 *   cd web && node node_modules/next/dist/bin/next build && npx next start -p 3100
 *   powershell -ExecutionPolicy Bypass -File scripts\uitest.ps1 -KeepServers
 *   cd web && node scripts/verify_stage_c_guest.mjs
 *
 * 为什么不做成 tests/*.spec.ts：那套用例共用一个 e2e 正式账号（storageState），
 * 而黄条只在游客身份下出现，两种身份塞进同一个 project 只会互相踩。这里单独跑，
 * 每次自己建游客会话，不碰 storageState，也不进 CI 的并行矩阵。
 *
 * 为什么不在 dev 模式下跑：`next dev` 会给动态段路由（`app/api/[...path]`）现算
 * 一次 static paths，那一步要 fork 一个 jest-worker 子进程；某些受限环境里子进程
 * 起不来，整个 /api/* 直接 500（本机就复现过，Next 14.2.15）。生产模式没有这一步。
 */
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const BASE = process.env.BASE || "http://127.0.0.1:3100";
// 从脚本自身位置推仓库根，别依赖 cwd（在 web/ 还是仓库根执行都能跑）
const HERE = path.dirname(fileURLToPath(import.meta.url));
const SHOTS = path.resolve(HERE, "..", "..", "docs", "screenshots");
fs.mkdirSync(SHOTS, { recursive: true });

const log = (...a) => console.log(...a);
let pass = 0;
let fail = 0;
function check(name, ok, extra = "") {
  if (ok) { pass++; log(`  [OK] ${name}${extra ? " — " + extra : ""}`); }
  else { fail++; log(`  [FAIL] ${name}${extra ? " — " + extra : ""}`); }
}

const browser = await chromium.launch();

// ---------- 1. 桌面：游客登录 → 首页黄条 ----------
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();

// 走真实链路建游客会话（cookie 由 httpOnly 下发，脚本不去碰它）
const guestResp = await ctx.request.post(`${BASE}/api/auth/guest`);
const guestBody = await guestResp.json().catch(() => ({}));
log("\n[1] POST /api/auth/guest →", guestResp.status(), JSON.stringify(guestBody).slice(0, 160));
check("游客登录返回 200", guestResp.status() === 200);
const guestNotice = guestBody.notice || "";
check("登录响应本身带 notice", !!guestNotice, guestNotice);

// 关键：/me 也要带，否则前端一刷新提示条就丢
const meResp = await ctx.request.get(`${BASE}/api/auth/me`);
const me = await meResp.json();
log("[1] GET /api/auth/me →", meResp.status(), JSON.stringify(me).slice(0, 200));
check("/me 也带 notice（刷新不丢的依据）", !!me.notice && me.notice === guestNotice);
check("/me 标记 is_guest", me?.user?.is_guest === 1 || me?.user?.is_guest === true,
  String(me?.user?.is_guest));

await page.goto(`${BASE}/`, { waitUntil: "domcontentloaded" });
const banner = page.locator(".guest-banner");
await banner.waitFor({ state: "visible", timeout: 20000 });
const bannerText = (await banner.innerText()).replace(/\s+/g, " ").trim();
log("[1] 黄条文案：", bannerText);
check("黄条文案来自后端 notice", bannerText.includes(guestNotice));
check("黄条带「注册正式账号」入口", (await banner.locator(".guest-banner-cta").count()) === 1);
check("黄条写明不会自动迁移", bannerText.includes("不会自动迁移"));

// 样式核对：底色/边框/文字色
const style = await banner.evaluate((el) => {
  const s = getComputedStyle(el);
  return { bg: s.backgroundColor, bd: s.borderBottomColor, color: s.color, pos: s.position };
});
log("[1] 计算样式：", JSON.stringify(style));
check("底色为浅黄 #fffbeb", style.bg === "rgb(255, 251, 235)", style.bg);
check("下边框为 #fde68a", style.bd === "rgb(253, 230, 138)", style.bd);
check("文字色为 #92400e", style.color === "rgb(146, 64, 14)", style.color);

// 位置：在顶栏下方、正文上方
const order = await page.evaluate(() => {
  const bar = document.querySelector(".guest-banner");
  const head = document.querySelector("header");
  const main = document.querySelector("main");
  return {
    afterHeader: !!(bar && head && (head.compareDocumentPosition(bar) & Node.DOCUMENT_POSITION_FOLLOWING)),
    beforeMain: !!(bar && main && (bar.compareDocumentPosition(main) & Node.DOCUMENT_POSITION_FOLLOWING)),
  };
});
check("黄条在顶栏之后", order.afterHeader);
check("黄条在 main 之前", order.beforeMain);

await page.screenshot({ path: path.join(SHOTS, "stage_c_guest_banner.png"), fullPage: false });

// ---------- 2. 刷新后仍在 ----------
await page.reload({ waitUntil: "domcontentloaded" });
await page.locator(".guest-banner").waitFor({ state: "visible", timeout: 20000 });
await page.waitForTimeout(300);
const afterReload = (await page.locator(".guest-banner").innerText()).replace(/\s+/g, " ").trim();
check("[2] 刷新后黄条仍在（不依赖登录时的响应）", afterReload.includes(guestNotice));

// ---------- 3. CTA → 注册 Tab ----------
await page.locator(".guest-banner-cta").click();
await page.waitForURL(/\/login/, { timeout: 15000 });
const url = new URL(page.url());
// ?mode=register 是在 useEffect 里读的，要等水合后 state 才生效——不能刚跳过来就问
const regTab = page.locator('.auth-tabs [role="tab"]').nth(1);
await regTab.waitFor({ state: "visible", timeout: 15000 });
for (let i = 0; i < 40; i++) {
  if ((await regTab.getAttribute("aria-selected")) === "true") break;
  await page.waitForTimeout(150);
}
const regSelected = await regTab.getAttribute("aria-selected");
log("[3] 跳到", page.url(), "注册 Tab aria-selected =", regSelected);
check("[3] CTA 带 mode=register", url.searchParams.get("mode") === "register");
check("[3] 落在注册 Tab 而非登录 Tab", regSelected === "true");
const bannerOnLogin = await page.locator(".guest-banner").isVisible().catch(() => false);
check("[3] 登录页不显示黄条（整屏两栏不被压）", bannerOnLogin === false);
await page.screenshot({ path: path.join(SHOTS, "stage_c_guest_banner_register.png"), fullPage: false });

// ---------- 4. 退出后黄条消失 ----------
await page.goto(`${BASE}/`, { waitUntil: "domcontentloaded" });
await page.locator(".guest-banner").waitFor({ state: "visible", timeout: 20000 });
const logout = await ctx.request.post(`${BASE}/api/auth/logout`);
check("[4] 退出返回 200", logout.status() === 200, String(logout.status()));
await page.goto(`${BASE}/login`, { waitUntil: "domcontentloaded" });
await page.waitForTimeout(600);
const afterLogout = await page.locator(".guest-banner").isVisible().catch(() => false);
check("[4] 退出后不再出现黄条", afterLogout === false);

// ---------- 5. 375px ----------
const m = await browser.newContext({ viewport: { width: 375, height: 667 }, isMobile: true, hasTouch: true });
const mp = await m.newPage();
await m.request.post(`${BASE}/api/auth/guest`);
await mp.goto(`${BASE}/`, { waitUntil: "domcontentloaded" });
await mp.locator(".guest-banner").waitFor({ state: "visible", timeout: 20000 });
const overflowX = await mp.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const mStyle = await mp.locator(".guest-banner").evaluate((el) => {
  const s = getComputedStyle(el);
  return { pad: s.paddingLeft, wrap: s.flexWrap, h: el.getBoundingClientRect().height };
});
log("[5] 375px：横向溢出", overflowX, "px，样式", JSON.stringify(mStyle));
check("[5] 375px 无横向溢出", overflowX <= 0);
check("[5] 375px 允许换行（不挤压）", mStyle.wrap === "wrap");
await mp.screenshot({ path: path.join(SHOTS, "stage_c_guest_banner_375.png"), fullPage: false });

await browser.close();
log(`\n通过 ${pass} / 失败 ${fail}`);
process.exit(fail === 0 ? 0 : 1);
