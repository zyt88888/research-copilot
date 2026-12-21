import { randomInt } from "node:crypto";
import { expect, test } from "@playwright/test";

// 两个用例都从匿名状态开始，即使项目的其它用例共用登录态文件。
test.use({ storageState: { cookies: [], origins: [] } });

function newPhone() {
  return `199${randomInt(0, 100_000_000).toString().padStart(8, "0")}`;
}

const PASSWORD = "Research42!";

// 服务端渲染的输入框在 React hydration 前把值写进去会丢失（浏览器内核越慢越明显）。
// 点一次「显示密码」并等到类型变化，证明事件处理器已经挂上，再开始填表。
async function waitInteractive(page: import("@playwright/test").Page) {
  await page.getByRole("button", { name: "显示密码" }).click();
  await expect(page.locator("#auth-password")).toHaveAttribute("type", "text");
}

test("手机号注册不需要邮箱或验证码", async ({ page }) => {
  const account = newPhone();
  const sideRequests: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (/^\/api\/auth\/(verify|reset|oauth)(\/|$)/.test(path)) sideRequests.push(path);
  });

  await page.goto("/login");
  await expect(page.getByRole("button", { name: "手机号登录" })).toHaveAttribute("aria-pressed", "true");
  await waitInteractive(page);
  await page.getByLabel("手机号").fill(account);
  await page.getByRole("button", { name: "去注册" }).click();
  await expect(page.getByLabel("手机号")).toHaveValue(account);
  await expect(page.locator('input[type="email"], input[autocomplete="one-time-code"]')).toHaveCount(0);
  await page.getByLabel("设置密码").fill(PASSWORD);
  await page.getByLabel("确认密码").fill("different42!");
  await page.getByRole("button", { name: "注册并登录" }).click();
  // Next 自己会渲染一个空的 #__next-route-announcer__（role=alert），
  // 宽泛的 getByRole("alert") 会撞 strict mode，限定到表单提示条。
  await expect(page.locator(".auth-banner[role='alert']")).toHaveText("两次输入的密码不一致");

  await page.getByLabel("确认密码").fill(PASSWORD);
  const registerResponse = page.waitForResponse((r) => new URL(r.url()).pathname === "/api/auth/register");
  await page.getByRole("button", { name: "注册并登录" }).click();
  const registered = await registerResponse;
  expect(registered.ok()).toBeTruthy();
  expect(registered.request().postDataJSON()).toEqual({ account, password: PASSWORD });
  // 注册成功后整页跳转，跳转后的 Response 不能再读 body；用共享 cookie 的接口核验。
  await expect(page).toHaveURL(/\/(?!login)/);
  await page.waitForLoadState("domcontentloaded");
  const me = await (await page.request.get("/api/auth/me")).json();
  expect(me).toMatchObject({ user: { account } });
  expect(sideRequests).toEqual([]);
});

test("手机号密码登录", async ({ page, request }) => {
  const account = newPhone();
  // 建号走接口，把浏览器用例聚焦在登录表单本身
  expect((await request.post("/api/auth/register", {
    data: { account, password: PASSWORD },
  })).ok()).toBeTruthy();

  await page.goto("/login");
  await waitInteractive(page);
  await page.getByLabel("手机号").fill(account);
  await page.getByLabel("密码", { exact: true }).fill(PASSWORD);
  const loginResponse = page.waitForResponse((r) => new URL(r.url()).pathname === "/api/auth/login");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  const authenticated = await loginResponse;
  expect(authenticated.ok()).toBeTruthy();
  expect(authenticated.request().postDataJSON()).toEqual({ account, password: PASSWORD, remember: true });
  await expect(page).toHaveURL(/\/(?!login)/);
  await page.waitForLoadState("domcontentloaded");
  const me = await (await page.request.get("/api/auth/me")).json();
  expect(me).toMatchObject({ user: { account } });
});
