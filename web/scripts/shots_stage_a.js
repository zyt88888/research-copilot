// 阶段 A 交付截图：折叠列表 / 展开一行 / 375px 窄屏。
// 前置：后端 :8000、前端 :3100 已在跑（用 scripts/uitest.ps1 -KeepServers 或手动起）。
const { chromium } = require("playwright");
const path = require("path");

const OUT = path.resolve(__dirname, "../../docs/screenshots");

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  await page.goto("http://127.0.0.1:3100/", { waitUntil: "networkidle" });
  await page.locator(".paper-row").first().waitFor({ timeout: 60_000 });

  // 折叠态：把列表滚到视口顶部，一屏能看到 10+ 行
  await page.locator(".paper-list").scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/stage_a_列表_折叠.png`, fullPage: false });

  await page.locator(".paper-row-head").first().click();
  await page.locator(".paper-row-body").waitFor();
  await page.waitForTimeout(1500);            // 等封面与摘要渲染完
  await page.locator('.paper-row[data-open="true"]').scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/stage_a_列表_展开.png`, fullPage: false });

  const mobile = await browser.newPage({ viewport: { width: 375, height: 812 } });
  await mobile.goto("http://127.0.0.1:3100/", { waitUntil: "networkidle" });
  await mobile.locator(".paper-row").first().waitFor({ timeout: 60_000 });
  await mobile.locator(".paper-list").scrollIntoViewIfNeeded();
  await mobile.waitForTimeout(400);
  await mobile.screenshot({ path: `${OUT}/stage_a_列表_375.png`, fullPage: false });

  await browser.close();
  console.log("截图完成 →", OUT);
})();
