/**
 * 登录页首屏 < 1.5s（提示词第 5 节的 10 秒 SLA 里最容易被忽略的一条）。
 *
 * 为什么用真实浏览器：`curl /login` 量到的是 HTML 的 TTFB，而登录页是
 * client component，真正的「能看到东西」要等 hydration 之后的 LCP。
 * 只量 TTFB 会得到「200ms，很好」的假结论。
 *
 * 用法：前端已起在 3100 时 `node scripts/measure_login_perf.mjs`
 */
import { chromium } from "playwright";

const BASE = process.env.BASE || "http://127.0.0.1:3100";
const RUNS = Number(process.env.RUNS || 3);
const BUDGET_MS = 1500;

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();

const samples = [];
for (let i = 0; i < RUNS; i += 1) {
  // 每次都新建上下文，避免第 2 次命中 HTTP/内存缓存——那样量到的是缓存，不是首屏
  const c = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const p = await c.newPage();
  await p.addInitScript(() => {
    window.__lcp = 0;
    try {
      new PerformanceObserver((list) => {
        const entries = list.getEntries();
        window.__lcp = entries[entries.length - 1].startTime;
      }).observe({ type: "largest-contentful-paint", buffered: true });
    } catch { /* 老内核不支持就算了，下面还有 loadEventEnd 兜底 */ }
  });
  const t0 = Date.now();
  await p.goto(`${BASE}/login`, { waitUntil: "load" });
  const wall = Date.now() - t0;
  await p.waitForSelector(".auth-card", { timeout: 10_000 });
  // 给 LCP 一点时间落定（它是在渲染后才报的）
  await p.waitForTimeout(400);
  const m = await p.evaluate(() => {
    const nav = performance.getEntriesByType("navigation")[0] || {};
    return {
      lcp: window.__lcp || 0,
      dcl: nav.domContentLoadedEventEnd || 0,
      load: nav.loadEventEnd || 0,
      ttfb: nav.responseStart || 0,
    };
  });
  samples.push({ ...m, wall });
  console.log(
    `  第 ${i + 1} 次  ttfb ${m.ttfb.toFixed(0)}ms  DCL ${m.dcl.toFixed(0)}ms  ` +
    `load ${m.load.toFixed(0)}ms  LCP ${m.lcp.toFixed(0)}ms  墙钟 ${wall}ms`,
  );
  await c.close();
}

const med = (key) => {
  const v = samples.map((s) => s[key]).sort((a, b) => a - b);
  return v[Math.floor(v.length / 2)];
};
const lcp = med("lcp");
const load = med("load");
const wall = med("wall");
const firstPaint = lcp || load;
const ok = firstPaint < BUDGET_MS;

console.log(`\n中位数：LCP ${lcp.toFixed(0)}ms / load ${load.toFixed(0)}ms / 墙钟 ${wall}ms`);
console.log(`${ok ? "PASS" : "FAIL"}  首屏 < ${BUDGET_MS}ms（实测 ${firstPaint.toFixed(0)}ms，${RUNS} 次中位数）`);

await browser.close();
process.exit(ok ? 0 : 1);
