/** @type {import('next').NextConfig} */
module.exports = {
  reactStrictMode: true,
  // Allow a local test server to use its own build artifacts.
  distDir: process.env.NEXT_DIST_DIR || ".next",
  ...(process.env.PW_TS_CONFIG ? { typescript: { tsconfigPath: process.env.PW_TS_CONFIG } } : {}),
  // 目标浏览器写在 package.json 的 `browserslist` 字段里：Next 只从那里读，
  // 写在 next.config.js 会被 schema 校验拒绝（曾出现 invalid-next-config 警告，
  // 等于兼容下限根本没生效）。版本下限与 docs/浏览器兼容清单.md 一致，
  // 显式写死而不是 `last 2 versions`，保证半年后同一份代码产物不变。

  // 这里**故意没有 rewrites**：后端转发全部由 app/api/[...path]/route.ts 完成。
  // 原因有二，都不是洁癖：
  // 1) rewrites 会把 text/event-stream 整体缓冲，SSE 进度条和逐字输出会卡住；
  // 2) 两套转发规则并存时，「某个请求到底走的哪条」要靠猜，排查成本高。
  // 旧的 `/api/backend/:path*` 已随 public/health.js 一起改到 `/api/health`。

  // 安全响应头：Caddy 也会发一份，这里是「不经过 Caddy 时也有」的兜底
  // （本地直连 3000 端口调试、或有人把容器端口直接映射出去）。
  // 改造前全仓搜不到任何一个安全头，点击劫持与 MIME 嗅探都是敞开的。
  async headers() {
    // 开发模式必须放行 'unsafe-eval'：Next 的 dev 运行时（webpack HMR、
    // React Refresh）用 `new Function` 执行热更新补丁，CSP 一旦不含
    // 'unsafe-eval'，浏览器的报错是
    //   Content-Security-Policy: blocked a JavaScript eval (script-src)
    // 而症状**不是**「热更新失效」而是整页白屏：客户端 bundle 起不来，
    // 所有按钮都点不到。生产构建不打 eval，所以只在非生产放开。
    // 这一条是被 playwright 回归逼出来的——dev 下 69 条用例全红。
    const isDev = process.env.NODE_ENV !== "production";
    const base = [
      "default-src 'self'",
      // Next 的图片优化与论文封面走 data:/blob:；字体用 data: 内联
      "img-src 'self' data: blob:",
      "font-src 'self' data:",
      // Next 需要内联样式与内联 hydration 脚本；不用 nonce 是因为静态导出
      // 与 ISR 页面拿不到请求级 nonce，强行上会把首屏样式全部阻断
      "style-src 'self' 'unsafe-inline'",
      `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
      // 前后端同源（C-0 同源代理），因此不需要放行任何外部 connect
      "connect-src 'self'",
      // 扫码登录：微信 / QQ 的二维码由厂商页面渲染，只能内嵌。
      // 不写这一条，iframe 会被 default-src 'self' 拦成一块空白——
      // 而且报错只在控制台里，界面上看就是「二维码没出来」。
      "frame-src 'self' https://open.weixin.qq.com https://graph.qq.com",
      "base-uri 'self'",
      "form-action 'self'",
    ];
    // 默认：本页不允许被任何站点 iframe（含同源），扫码确认页是靠扫码打开的，
    // 不需要嵌套；允许嵌套反而给了点击劫持的着力点。
    const csp = [...base, "frame-ancestors 'none'"].join("; ");
    // 例外：中转页必须允许**同源**内嵌。厂商授权页在 iframe 里，授权完成后
    // 回调 302 到这一页，它本身就是被 frame 的；`frame-ancestors 'none'` 会把
    // 它拦成一个 chrome-error 黑页——于是「授权成功、页面上什么都没有」，
    // 控制台里只有一条 Framing violates CSP。只给这一条路径开口。
    const cspFramed = [...base, "frame-ancestors 'self'"].join("; ");
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: csp },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy",
            value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
      {
        // 放在 catch-all 之后：Next 按规则顺序落响应头，同名的后者覆盖前者。
        source: "/login/done",
        headers: [
          { key: "Content-Security-Policy", value: cspFramed },
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
        ],
      },
      {
        // PDF 与图片允许同源内嵌预览，但禁止被别的站点 iframe
        source: "/api/:path*",
        headers: [{ key: "X-Frame-Options", value: "SAMEORIGIN" }],
      },
    ];
  },
};
