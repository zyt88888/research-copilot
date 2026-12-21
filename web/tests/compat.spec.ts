import { expect, test, type Page } from "@playwright/test";

/**
 * 浏览器兼容冒烟（阶段 4）。
 *
 * 每个用例都对应 docs/浏览器兼容清单.md 里的一行风险，失败即代表那条降级策略失效。
 * 只断言「能不能用」，不断言像素——视觉回归交给截图，这里要的是三内核都能跑通。
 */

/** 收集页面未捕获异常与 console.error，任何一条都算失败。 */
function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(`console: ${m.text()}`);
  });
  return errors;
}

test("首页可渲染：顶栏与上传入口都在", async ({ page }) => {
  const errors = watchErrors(page);
  await page.goto("/");
  await expect(page.locator(".topbar")).toBeVisible();
  await expect(page.locator(".dropzone")).toBeVisible();
  // 不应出现 React 白屏（根节点空）或 hydration 报错
  expect(errors.filter((e) => !e.includes("favicon"))).toEqual([]);
});

test("论文列表非空（后端可达、列表接口可用）", async ({ page }) => {
  await page.goto("/");
  // 阶段 A 起文库是折叠列表：行是 .paper-row，卡片 .paper 只在展开后才存在
  const rows = page.locator(".paper-row");
  await expect(rows.first()).toBeVisible({ timeout: 20_000 });
  expect(await rows.count()).toBeGreaterThan(0);
});

test("上传入口可点击、可聚焦（键盘与触摸都能触发）", async ({ page }) => {
  await page.goto("/");
  const dz = page.locator(".dropzone");
  await expect(dz).toHaveAttribute("role", "button");
  await expect(dz).toHaveAttribute("tabindex", "0");
  await dz.focus();
  await expect(dz).toBeFocused();
  // 文件选择器被触发即可（不需要真的上传，避免污染演示库）
  const chooser = page.waitForEvent("filechooser", { timeout: 5_000 });
  await dz.press("Enter");
  await chooser;
});

test("窄屏无横向溢出（375px 硬约束）", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/");
  // 等列表真正渲染完再量：dev 模式首屏要编译，固定 sleep 会量到骨架屏
  await expect(page.locator(".paper-row").first()).toBeVisible({ timeout: 20_000 });
  const overflow = await page.evaluate(() => {
    const doc = document.documentElement;
    return {
      scrollWidth: doc.scrollWidth,
      clientWidth: doc.clientWidth,
      offenders: Array.from(document.querySelectorAll<HTMLElement>("body *"))
        .filter((el) => el.getBoundingClientRect().right > doc.clientWidth + 1)
        .slice(0, 5)
        .map((el) => `${el.tagName.toLowerCase()}.${el.className || "-"}`),
    };
  });
  expect(overflow.scrollWidth, `溢出元素：${overflow.offenders.join(", ")}`)
    .toBeLessThanOrEqual(overflow.clientWidth + 1);
});

test("危险操作弹窗在窄屏可用（vh → dvh 兜底）", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/");
  // 先等列表到位，再展开第一行——折叠行里没有按钮，删除按钮在展开区
  await expect(page.locator(".paper-row").first()).toBeVisible({ timeout: 20_000 });
  await page.locator(".paper-row-head").first().click();
  await expect(page.locator(".paper-row-body")).toBeVisible();
  // 展开区里的 PaperCard（删除按钮在里面）要等 /summary 回来才挂载。
  // 只等 .paper-row-body 可见是不够的——那只是外层容器，里面此刻还是骨架屏，
  // 于是「找不到删除按钮 → skip」，这条用例就永远跑不到弹窗那一步。
  await expect(page.locator(".paper-row-body .paper").first())
    .toBeVisible({ timeout: 20_000 });
  const del = page.locator(".paper-row-body").first()
    .getByRole("button", { name: /删除/ });
  if (!(await del.count())) test.skip(true, "当前文库没有可删除的论文");
  await del.click();
  const dialog = page.locator(".danger-dialog");
  await expect(dialog).toBeVisible();
  // 弹窗不得超出视口，否则底部「取消/确认」按钮点不到
  const box = await dialog.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.height).toBeLessThanOrEqual(812);
  await page.keyboard.press("Escape");
});

test("流式订阅的前置能力齐全，且视口单位有非零高度", async ({ page }) => {
  await page.goto("/");
  const probe = await page.evaluate(() => {
    const css = (prop: string, value: string): boolean => {
      try {
        return !!(window.CSS && CSS.supports(prop, value));
      } catch {
        return false;
      }
    };
    return {
      stream: typeof ReadableStream === "function",
      abort: typeof AbortController === "function",
      dvh: css("height", "100dvh"),
      // 顶栏高度来自 CSS；若 vh/dvh 全失效会塌成 0，这里顺带验兜底
      topbarHeight: document.querySelector(".topbar")?.getBoundingClientRect().height ?? 0,
    };
  });
  // compat.canStream() 的两个前提：缺任何一个都必须走轮询兜底（由单元测试覆盖）
  expect(probe.stream).toBe(true);
  expect(probe.abort).toBe(true);
  expect(probe.topbarHeight).toBeGreaterThan(0);
});

test("没有 ResizeObserver 时图谱仍可显示，并随窗口调整", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => {
    Object.defineProperty(window, "ResizeObserver", { configurable: true, value: undefined });
  });
  await page.route("**/api/graph", route => route.fulfill({ json: {
    nodes: [{ id: "compat-paper", title: "兼容测试论文", pagerank: 1, in_degree: 0, role: "normal", size: 10 }],
    links: [],
  } }));
  await page.route("**/api/future", route => route.fulfill({ status: 503, json: { detail: "暂不可用" } }));
  await page.setViewportSize({ width: 820, height: 820 });
  await page.goto("/graph");
  const svg = page.locator(".graph-scroll > svg");
  const measured = () => svg.evaluate(el => {
    const width = Math.max(320, Math.round(el.parentElement!.getBoundingClientRect().width));
    return { width, viewWidth: Number(el.getAttribute("viewBox")!.split(" ")[2]) };
  });
  await expect(svg).toBeVisible();
  await expect.poll(async () => { const { width, viewWidth } = await measured(); return Math.abs(viewWidth - width); }).toBeLessThanOrEqual(2);
  const initial = (await measured()).viewWidth;
  await page.setViewportSize({ width: 480, height: 740 });
  await expect.poll(async () => { const { width, viewWidth } = await measured(); return viewWidth < initial && Math.abs(viewWidth - width) <= 2; }).toBe(true);
  expect(errors).toEqual([]);
});
