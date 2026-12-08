/** @type {import('next').NextConfig} */
module.exports = {
  reactStrictMode: true,
  // 目标浏览器写在 package.json 的 `browserslist` 字段里：Next 只从那里读，
  // 写在 next.config.js 会被 schema 校验拒绝（曾出现 invalid-next-config 警告，
  // 等于兼容下限根本没生效）。版本下限与 docs/浏览器兼容清单.md 一致，
  // 显式写死而不是 `last 2 versions`，保证半年后同一份代码产物不变。

  // 这里**故意没有 rewrites**：后端转发全部由 app/api/[...path]/route.ts 完成。
  // 原因有二，都不是洁癖：
  // 1) rewrites 会把 text/event-stream 整体缓冲，SSE 进度条和逐字输出会卡住；
  // 2) 两套转发规则并存时，「某个请求到底走的哪条」要靠猜，排查成本高。
  // 旧的 `/api/backend/:path*` 已随 public/health.js 一起改到 `/api/health`。
};
