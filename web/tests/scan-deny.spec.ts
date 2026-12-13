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
