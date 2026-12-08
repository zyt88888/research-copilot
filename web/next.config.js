/** @type {import('next').NextConfig} */
const backend = process.env.NEXT_PUBLIC_BACKEND || "http://localhost:8000";

module.exports = {
  reactStrictMode: true,
  // 目标浏览器写在 package.json 的 `browserslist` 字段里：Next 只从那里读，
  // 写在 next.config.js 会被 schema 校验拒绝（曾出现 invalid-next-config 警告，
  // 等于兼容下限根本没生效）。版本下限与 docs/浏览器兼容清单.md 一致，
  // 显式写死而不是 `last 2 versions`，保证半年后同一份代码产物不变。
  async rewrites() {
    return [{ source: "/api/backend/:path*", destination: `${backend}/:path*` }];
  },
};
