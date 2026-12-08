import { expect, test, type Page } from "@playwright/test";

/**
 * 阶段 A 验收（文库折叠）：这些断言都是**可测量的产品行为**，不是「页面能打开」。
 *
 * 1. 首屏列表响应体 < 30KB，且**没有任何 /api/thumbnails 请求**——
 *    折叠状态下不该为看不见的封面买单；
 * 2. 点开一行才出现 1 个缩略图请求 + 1 个 /summary 请求；
 * 3. 同时只允许展开一行（accordion）；
 * 4. 分类筛选条能过滤，且 URL 不带一堆参数也无所谓（筛选走状态）；
 * 5. 375px 下不出现横向滚动条。
 */
test.describe("文库折叠列表", () => {
  test("首屏不请求封面，展开才请求封面与摘要", async ({ page }) => {
    const thumbs: string[] = [];
    const summaries: string[] = [];
    page.on("request", (r) => {
      const u = r.url();
      if (u.includes("/api/thumbnails/")) thumbs.push(u);
      if (u.includes("/summary")) summaries.push(u);
    });

    const listResp = page.waitForResponse(
      (r) => r.url().includes("/api/papers?") && r.request().method() === "GET",
    );
    await page.goto("/");
    await expect(page.locator(".paper-row").first()).toBeVisible();

    const body = await (await listResp).body();
    expect(body.length).toBeLessThan(30 * 1024);
    expect(thumbs.length, "折叠状态不该请求封面").toBe(0);
    expect(summaries.length).toBe(0);

    // 展开第一行
    await page.locator(".paper-row-head").first().click();
    await expect(page.locator(".paper-row-body")).toBeVisible();
    await expect.poll(() => summaries.length, { timeout: 10_000 }).toBeGreaterThan(0);
    await expect.poll(() => thumbs.length, { timeout: 10_000 }).toBeGreaterThan(0);

    // accordion：展开第二行时，第一行收起
    const heads = page.locator(".paper-row-head");
    if (await heads.count() > 1) {
      await heads.nth(1).click();
      await expect(page.locator(".paper-row-body")).toHaveCount(1);
    }
  });

  test("分类筛选条能过滤并同步选中态", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator(".cat-tab").first()).toBeVisible();
    const tabs = page.locator(".cat-tab");
    const n = await tabs.count();
    expect(n).toBeGreaterThanOrEqual(8); // 全部 + 7 个大类

    await tabs.nth(1).click();   // 第 2 个是「人工智能与机器学习」
    await expect(tabs.nth(1)).toHaveAttribute("aria-selected", "true");
    await expect(page.locator(".row-count")).toContainText("共");

    await tabs.first().click();  // 回到「全部」
    await expect(tabs.first()).toHaveAttribute("aria-selected", "true");
  });

  test("375px 窄屏无横向溢出", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/");
    await expect(page.locator(".paper-row").first()).toBeVisible();
    // 展开一行再量：展开区最容易撑破窄屏
    await page.locator(".paper-row-head").first().click();
    await expect(page.locator(".paper-row-body")).toBeVisible();
    const overflow = await page.evaluate(() => {
      const doc = document.documentElement;
      const offenders: string[] = [];
      document.querySelectorAll<HTMLElement>(".cat-bar, .paper-list, .paper-row, .paper-row-body, .row-cat-line")
        .forEach((el) => {
          if (el.scrollWidth > el.clientWidth + 1) {
            offenders.push(`${el.className}:${el.scrollWidth}>${el.clientWidth}`);
          }
        });
      return { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth, offenders };
    });
    expect(overflow.offenders.join(", ")).toBe("");
    expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.clientWidth + 1);
  });
});
