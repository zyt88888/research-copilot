import { defineConfig, devices } from "@playwright/test";
import path from "path";

/**
 * 摘掉进程里的出口代理变量。
 *
 * Chromium 被 Playwright 启动时默认带 `--no-proxy-server`，但 Firefox / WebKit
 * 会照用环境里的 `http_proxy`。本机沙箱有个出口代理，它会把 127.0.0.1 上的
 * `/_next/static/*` 回成 308，且 Location 少了 scheme，浏览器当成相对路径处理，
 * 于是 `/_next/...` 变成 `/127.0.0.1:3100/_next/...` 一路加长，页面白屏。
 *
 * 这个故障最有欺骗性的地方：**服务端日志里连一条 308 都没有**（请求根本没到
 * Next），表现却像前端代码坏了，而且只有 firefox / webkit / mobile-375 红，
 * chromium 全绿。`proxy: { server: "direct://" }` 也不行——firefox/webkit 会把
 * 字符串 "direct" 当成代理主机名，直接 `NS_ERROR_UNKNOWN_PROXY_HOST`。
 * 所以只能在配置加载时把变量删掉，让测试只依赖本机回环。
 */
for (const k of ["http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"]) {
  delete process.env[k];
}

/** 登录态文件，由 tests/auth.setup.ts 写入，各 project 复用。 */
const AUTH_STATE = process.env.PW_AUTH_STATE || path.resolve(__dirname, "tests/.auth/user.json");
/** 测试专用数据目录：不碰演示库 data/app.db。 */
const E2E_DATA_DIR = process.env.PW_DATA_DIR || path.resolve(__dirname, "../data/e2e");
const BACKEND_PORT = process.env.PW_BACKEND_PORT || "8000";
const PYTHON = process.env.PYTHON || "python";

/** 浏览器冒烟：默认覆盖三内核，另加 iOS/Android 视口模拟；品牌浏览器按需启用。
 * WebKit 移动模拟不能替代 iPhone 真机，不能复现真实 Safari 地址栏和系统交互。
 */
export default defineConfig({
  testDir: "./tests",
  // 失败产物默认落在 test-results/。跑第二次时 Playwright 会先整目录删除，
  // 在上万个小文件（trace.zip + 截图）的情况下这步很慢，也容易撞上「批量删除」
  // 类安全策略。CI 里用 PW_OUTPUT_DIR 指到一个按时间戳新建的目录即可绕开。
  outputDir: process.env.PW_OUTPUT_DIR || "./test-results",
  timeout: 45_000,
  expect: { timeout: 10_000 },
  // 三内核 + 一个移动视口共 24 条用例。默认按 CPU 核数开满 worker 时，
  // webkit 在 Windows 上会被 Next dev 的首屏编译挤到崩溃（browser has been
  // closed），Firefox 的窄屏用例也会因编译抖动误报溢出。固定 2 个 worker
  // 并把重试留给 CI，是这套冒烟在本机/流水线都能稳定复现的配置。
  fullyParallel: true,
  workers: 2,
  retries: process.env.CI ? 1 : 1,
  reporter: [["list"]],
  use: {
    baseURL: "http://127.0.0.1:3100",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    // 先跑一次登录，把会话 cookie 存进 tests/.auth/user.json。
    // 阶段 B 之后所有业务接口都要鉴权，没有这一步后面 4 个 project 全是 401。
    { name: "setup", testMatch: /auth\.setup\.ts/ },
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"], storageState: AUTH_STATE },
      dependencies: ["setup"],
    },
    {
      name: "firefox",
      use: { ...devices["Desktop Firefox"], storageState: AUTH_STATE },
      dependencies: ["setup"],
    },
    {
      name: "webkit",
      use: { ...devices["Desktop Safari"], storageState: AUTH_STATE },
      dependencies: ["setup"],
    },
    {
      name: "mobile-375",
      use: {
        ...devices["iPhone SE"],
        viewport: { width: 375, height: 812 },
        storageState: AUTH_STATE,
      },
      dependencies: ["setup"],
    },
    {
      name: "android-chrome",
      use: { ...devices["Pixel 7"], storageState: AUTH_STATE },
      dependencies: ["setup"],
    },
    ...(process.env.PW_EDGE === "1" ? [{
      name: "edge",
      use: { ...devices["Desktop Edge"], channel: "msedge", storageState: AUTH_STATE },
      dependencies: ["setup"],
    }] : []),
  ],
  // 冒烟的断言不只看「前端能渲染」，还要「列表非空」——首页的论文来自
  // :8000 的后端。所以这里把后端一起拉起来，否则 `npx playwright test`
  // 单跑必然卡在「论文列表非空」上，得靠人工先起服务，CI 里也不可复现。
  webServer: process.env.PW_EXTERNAL_SERVERS === "1" ? undefined : [
    {
      command: "npm run dev -- -p 3100",
      env: { BACKEND_INTERNAL: `http://127.0.0.1:${BACKEND_PORT}` },
      // 探活打 /login 而不是 /：阶段 C 加了路由守卫后，未登录访问 / 会 307 到
      // /login?next=…，探活请求跟着跳一次偶发会把 Location 里的绝对地址当成
      // 相对路径，变成 /login?next=/127.0.0.1:3100/login… 的自我循环，
      // 于是卡满 120s 报 "Timed out waiting from config.webServer"。
      // /login 是白名单页面，恒 200，没有跳转可跟。
      url: "http://127.0.0.1:3100/login",
      reuseExistingServer: !process.env.CI,
      timeout: 180_000,
      // On Windows this timeout does not apply. The npm test:compat runner
      // manages its own servers instead of using Playwright's webServer teardown.
      stdout: "ignore",
      stderr: "ignore",
      gracefulShutdown: { signal: "SIGTERM", timeout: 500 },
    },
    {
      command: `"${PYTHON}" -m uvicorn app.main:app --host 127.0.0.1 --port ${BACKEND_PORT}`,
      cwd: path.resolve(__dirname, "../backend"),
      url: `http://127.0.0.1:${BACKEND_PORT}/api/health`,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "ignore",
      gracefulShutdown: { signal: "SIGTERM", timeout: 500 },
      env: {
        // 前端跑在 3100，后端默认只放行 3000；显式放开免得浏览器直接跨域被拦
        CORS_ORIGINS:
          "http://localhost:3000,http://127.0.0.1:3000," +
          "http://localhost:3100,http://127.0.0.1:3100",
        // 测试用独立数据目录：用例会上传论文、建账号，不能让演示库变脏。
        // 注意 reuseExistingServer=true 时若你已手动起过后端（指向演示库），
        // 这里不会生效——auth.setup.ts 的报错信息会提示这一点。
        DATA_DIR: E2E_DATA_DIR,
        // 拒绝登录等用例要走演示扫码通道（本站自签，无需第三方凭据）
        OAUTH_DEMO_ENABLED: "1",
      },
    },
  ],
});
