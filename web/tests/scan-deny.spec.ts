/**
 * 扫码确认页的「拒绝登录」。
 *
 * 拒绝和确认是对称的两个出口：票据从 pending 出发，要么 confirmed、
 * 要么 denied，之后都不可逆。PC 端轮询必须如实收到 denied 并停止等待，
 * 而不是傻等到二维码过期。
 *
 * 全程走演示通道（OAUTH_DEMO_ENABLED=1，见 playwright.config.ts），
 * 不需要第三方凭据；出票借 request fixture 直接打同源 API。
 */
import { expect, test } from "@playwright/test";

test("确认页可以拒绝登录，PC 端轮询收到 denied", async ({ page, request }) => {
  // PC 侧出票（不用页面上下文，模拟「另一台设备」扫出的码）
  const t = await (
    await request.post("/api/auth/oauth/demo/ticket", {
      data: { next_path: "/" },
    })
  ).json();
  expect(t.tid).toBeTruthy();

  // 手机打开确认页
  await page.goto(t.scan_path);
  await expect(
    page.getByRole("heading", { name: "允许这台电脑登录？" }),
  ).toBeVisible();

  await page.getByRole("button", { name: /拒绝登录/ }).click();
  await expect(page.getByRole("heading", { name: "已拒绝这次登录" })).toBeVisible();

  // PC 轮询：拿到 denied 而不是继续 pending 或误报过期
  const r = await request.get(
    `/api/auth/oauth/demo/poll?tid=${encodeURIComponent(t.tid)}` +
      `&claim=${encodeURIComponent(t.claim)}`,
  );
  expect((await r.json()).status).toBe("denied");
});

test("拒绝是终态：拒绝后不能再确认", async ({ page, request }) => {
  const t = await (
    await request.post("/api/auth/oauth/demo/ticket", {
      data: { next_path: "/" },
    })
  ).json();

  await page.goto(t.scan_path);
  await page.getByRole("button", { name: /拒绝登录/ }).click();
  await expect(page.getByRole("heading", { name: "已拒绝这次登录" })).toBeVisible();

  // 票已 denied，确认请求必须被服务端拒绝（410），不能让「拒绝过的码」复活
  const r = await request.post("/api/auth/oauth/demo/confirm", {
    data: { tid: t.tid },
  });
  expect(r.status()).toBe(410);
});

test("放行前先亮身份：老设备显示昵称并预填，新设备只见「将创建新账号」", async ({
  page,
  browser,
  request,
}) => {
  // 这台「手机」首次扫码：亮「还没有登录过」
  const t1 = await (
    await request.post("/api/auth/oauth/demo/ticket", { data: {} })
  ).json();
  await page.goto(t1.scan_path);
  await expect(page.getByText("这台手机还没有登录过")).toBeVisible();
  await page.getByLabel("怎么称呼你").fill("王五");
  await page.getByRole("button", { name: /确认登录这台电脑/ }).click();
  await expect(page.getByRole("heading", { name: "已确认登录" })).toBeVisible();

  // PC 端取走结果：绑定（oauth_identities）正是在 PC claim 建号这一步落库的，
  // 没有这一环，第二次 peek 查不到绑定、身份不会变「已知」。
  // 注意成功时 status 仍是 "confirmed"（附带 created/user/redirect），
  // "claimed" 只是内部票据状态，不出现在响应里。
  const claimed = await request.get(
    `/api/auth/oauth/demo/poll?tid=${encodeURIComponent(t1.tid)}` +
      `&claim=${encodeURIComponent(t1.claim)}`,
  );
  const claimOut = await claimed.json();
  expect(claimOut.status).toBe("confirmed");
  expect(claimOut.created).toBe(true);

  // 同一台设备（cookie 已在本 context 里）再扫一张：亮出「王五」，昵称预填
  const t2 = await (
    await request.post("/api/auth/oauth/demo/ticket", { data: {} })
  ).json();
  await page.goto(t2.scan_path);
  await expect(page.getByText(/这台手机将以/)).toBeVisible();
  await expect(page.getByText("王五")).toBeVisible();
  await expect(page.getByLabel("怎么称呼你")).toHaveValue("王五");

  // 另一台设备打开同一张票：只见「新账号」，看不到「王五」——
  // 亮身份只认调用方自己的设备，拍下二维码的人探测不到出码人
  const stranger = await browser.newContext();
  const sp = await stranger.newPage();
  await sp.goto(t2.scan_path);
  await expect(sp.getByText("这台手机还没有登录过")).toBeVisible();
  await expect(sp.getByText(/这台手机将以/)).toHaveCount(0);
  await stranger.close();
});
