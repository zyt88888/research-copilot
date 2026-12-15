import { expect, test, type Page } from "@playwright/test";

/**
 * 扫码登录的「最后一跳」：iframe 里的回调怎么让顶层窗口跳转。
 *
 * 背景：微信 / QQ 的二维码只能由厂商渲染，所以整个授权页是内嵌在 iframe 里
 * 的，厂商回调也落在**同一个 iframe** 上。后端因此不直接 302 到 `/onboard`
 * （那只会跳那个框），而是统一跳到 `/login/done`，由那一页 postMessage 通知
 * 父窗口，父窗口再整页跳转。
 *
 * 这里要钉住两个方向：
 * 1. 在 iframe 里 → 消息到达父窗口、父窗口真的换了整页地址（这是真实通道
 *    唯一一处无法用凭据实测的环节，只能这样验）；
 * 2. 顶层打开 → 自己跳；被塞进来的外部地址不能被当成跳转目标。
 *
 * 为什么既不用 `page.waitForURL` 也不信 `page.url()`：
 * 中转页在 `useEffect` 里调 `location.replace()`，而这时文档可能还没跑完
 * load。Firefox 会把这种「被新导航顶掉」判成 `NS_BINDING_ABORTED` 并让
 * `waitForURL` 直接 reject；Chromium 不报错，但 `page.url()` 会停在旧值
 * ——实测快照里 DOM 已经是首页上传区，`page.url()` 还写着 `/login/done`。
 * 换句话说，Playwright 记的「当前地址」在这条路径上不可信。
 *
 * 所以断言一律读**页面自己的** `location`：它反映的是真正在渲染的那份文档。
 * 导航中途执行上下文会被销毁（evaluate 抛异常），当成「还没到位」继续轮询。
 */
async function livePath(page: Page): Promise<string> {
  try {
    return await page.evaluate(() => window.location.pathname);
  } catch {
    // Execution context was destroyed：正在换文档，下一轮再看
    return "";
  }
}

async function liveHref(page: Page): Promise<string> {
  try {
    return await page.evaluate(() => window.location.href);
  } catch {
    return "";
  }
}

/** 等顶层文档真的落到目标路径（不是 iframe 的）。 */
async function expectTopPath(page: Page, expected: string) {
  await expect.poll(() => livePath(page), { timeout: 15_000 }).toBe(expected);
}

/** 模拟厂商授权页最后那一步：只是一个 iframe 内部的 302 到 /login/done。 */
async function loadBridgeInIframe(page: Page, next: string) {
  await page.evaluate((target) => {
    const f = document.createElement("iframe");
    f.id = "oauth-frame-probe";
    f.src = "/login/done?next=" + encodeURIComponent(target);
    document.body.appendChild(f);
  }, next);
}

test("中转页在 iframe 里会让顶层窗口整页跳转", async ({ page }) => {
  await page.goto("/login?mode=scan");
  // 扫码面板挂载后才有父窗口的 message 监听
  await expect(page.locator(".scan-tabs")).toBeVisible();

  await loadBridgeInIframe(page, "/o/bridge-iframe-1");

  // 关键断言：换的是**顶层**地址。top 上的 `/o/[tid]` 会渲染成「二维码无效」，
  // 地址栏仍是这个 tid——而这正是整页跳转发生过的证据。
  await expectTopPath(page, "/o/bridge-iframe-1");
});

test("顶层打开中转页时自己跳，不依赖父窗口", async ({ page }) => {
  await page.goto("/login/done?next=" + encodeURIComponent("/o/bridge-top-1"));
  await expectTopPath(page, "/o/bridge-top-1");
});

test("中转页不会把用户送到站外", async ({ page, baseURL }) => {
  // `//evil.com` 是协议相对地址，直接 replace 就是开放重定向
  await page.goto("/login/done?next=" + encodeURIComponent("//evil.com"));

  // 先等它真的离开中转页（`/login/done` 本身也含 /login，用路径判断而不是正则）
  await expect
    .poll(() => livePath(page), { timeout: 15_000 })
    .not.toBe("/login/done");

  const href = await liveHref(page);
  expect(href).not.toBe("");
  expect(href).not.toContain("evil.com");
  // 折回 `/` 之后会被路由守卫再送一程，所以断言 origin 而不是具体路径
  expect(new URL(href).origin).toBe(new URL(baseURL!).origin);
});

test("父窗口只认自己的消息类型，别的 postMessage 不该触发跳转", async ({ page }) => {
  await page.goto("/login?mode=scan");
  await expect(page.locator(".scan-tabs")).toBeVisible();
  await page.evaluate(() => {
    // 站内其它功能也可能 postMessage，不能被当成跳转指令
    window.postMessage({ type: "some-other-feature", next: "/o/should-not-happen" }, "*");
  });
  await page.waitForTimeout(800);
  expect(await liveHref(page)).not.toContain("/o/should-not-happen");
  expect(await livePath(page)).toBe("/login");
});
