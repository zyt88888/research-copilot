# 浏览器兼容清单（阶段 4）

目标不是「兼容一切」，而是**把兼容性变成可枚举的清单**：每一项都写清楚
在哪个浏览器上会坏、坏成什么样、我们退到什么形态、以及怎么验证。
凡是清单里没列的特性，默认「不做特殊处理」，出问题按清单缺项补。

## 1. 支持矩阵

| 内核 | 版本下限 | 说明 |
|---|---|---|
| Chromium（Chrome / Edge / 国内双核浏览器极速模式） | 110 | `web/package.json` 的 `browserslist` 字段写死下限，不用 `last 2 versions` |
| Firefox | 115（ESR） | 政企/科研单位常见 |
| Safari（macOS） | 16 | 16.4 起流式 `fetch` 才稳定，故 SSE 有轮询兜底 |
| iOS Safari | 16 | 移动端主战场，375×812 为验收视口 |
| Android Chrome | 110 | WebView 同源问题见 §4 |

低于上述版本的浏览器不保证可用，但**不允许白屏**：所有新 API 都经过
`web/lib/compat.ts`，取不到就走降级路径。

## 2. 特性 / 风险 / 降级策略

| 特性 | 风险 | 降级策略 |
|---|---|---|
| `structuredClone` | Safari < 15.4、老 Edge 无此函数，直接调用抛 `TypeError`，整棵 React 树崩成白屏 | `compat.clone()`：原生 → `JSON.parse(JSON.stringify())` → 浅拷贝，三层兜底；含函数/DOM 节点的值走 JSON 会失败，捕获后返回原值 |
| `Array.prototype.at` | Safari < 15.4 无此方法，`arr.at(-1)` 抛错 | `compat.last(arr)` / `compat.at(arr, i)`，负数索引自己算 |
| `Object.hasOwn` | Safari < 15.4、Firefox < 92 无 | `compat.hasOwn(obj, key)` → `Object.prototype.hasOwnProperty.call` |
| `fetch` + `ReadableStream`（SSE 订阅任务进度） | Safari 16.4 之前流式 `fetch` 不稳定，会先挂 8 秒再超时；部分国产浏览器直接不给 `response.body` | `compat.canStream()` 探测；不支持时 `subscribeJobEvents()` 立刻回调 `onFallback`，前端转 1.5s 间隔轮询 `GET /api/jobs/{id}`，**不先发一个注定读不动的请求** |
| `AbortController`（全站 10s 超时） | 极老浏览器无；无它则请求无法中断，10 秒兜底提示永远不触发 | `canStream()` 同时要求 `abort`；无 `AbortController` 时退化为「不设超时 + 依赖后端超时」，UI 仍显示「仍在后台处理」 |
| `IntersectionObserver`（封面懒加载） | 老 Safari 有，但部分内嵌 WebView 被裁掉 | 探测不到时一次性加载全部封面（23 篇量级可接受），不做无限滚动 |
| CSS `100dvh` | Safari < 15.4 不认，`height: 100dvh` 整条声明被丢弃 → 侧栏塌成 0 高 | 先写 `100vh`，再在 `@supports (height: 100dvh)` 里覆盖成 `dvh`；`.chat-aside`、`.graph-page`、`.danger-dialog` 三处均如此 |
| `backdrop-filter` | 必须带 `-webkit-` 前缀，否则 Safari 顶栏不模糊；完全不支持时顶栏半透明会透出正文，文字糊在一起 | 双写 `backdrop-filter` + `-webkit-backdrop-filter`；`@supports not (...)` 时退回 `rgba(255,255,255,.96)` 近不透明背景（暗色模式单独一条 `rgba(17,24,39,.96)`） |
| flex `gap` | Safari < 14.1 的 flex 容器忽略 `gap`，按钮/表单项会粘在一起 | `@supports not (gap: 1px)` 分支用 `> * + * { margin-left }` 补间距 |
| `:has()` | Safari 15.4 才有，且**不能作为唯一判据**——不支持时整条选择器失效，样式直接丢失 | 全站未把 `:has()` 用作唯一判据；需要「父级随子级变化」的地方改用显式 class（如 `.paper.has-actions`） |
| HTML5 拖放（`dragover` / `drop`） | iOS Safari 完全不支持文件拖放；Android 上也常失效 | 拖拽只是增强入口：同时保留 `<input type="file">` 点选；`compat.caps().touch` 为真时不挂 `onDragOver/onDragLeave/onDrop`，文案改成「📂 点这里选择 PDF」，`.dropzone` 加 `role="button" tabIndex=0` 支持回车/空格触发 |
| `prefers-color-scheme` | 老浏览器恒为 light，暗色不生效 | 仅影响观感，不阻断功能；不做 JS 兜底 |
| `100vh` + iOS 地址栏 | 地址栏展开时 `100vh` 比可视区高，底部按钮被压到屏幕外 | 同上，`dvh` 覆盖；`.danger-dialog` 另有 `max-height: 90vh → 90dvh` 与 `overflow: auto` |
| 375px 窄屏按钮溢出 | 「删除 / 取消 / 确认」三个按钮横排会顶出屏幕，出现横向滚动条 | `@media (max-width: 420px)` 下 `.danger-actions`、`.paper .actions` 改 `flex-wrap: wrap` + `flex: 1 1 auto; min-width: 0` |
| `gzip` 响应（`GET /api/papers` 245KB → 21KB） | 极老客户端不发 `Accept-Encoding: gzip`，拿到的仍是原始体积 | 服务端 `GZipMiddleware(minimum_size=1024)` 只在客户端声明支持时压缩，不声明就返回明文，功能不受影响（只是慢） |

## 3. 怎么验证

`web/tests/compat.spec.ts`（Playwright）6 个用例 × 4 个项目 = 24 条，跑同一组冒烟。
下表是 **2026-12-08 09:21 本机实跑结果**（`data/reports/pw_run2.log`，
`24 passed (38.1s)`，退出码 0），不是「预期应该通过」：

| 用例（断言） | chromium | firefox | webkit | 375×812（webkit） |
|---|---|---|---|---|
| 首页可渲染（`.topbar` + `.dropzone` 可见） | ✅ | ✅ | ✅ | ✅ |
| 无 `pageerror`（主页未捕获异常，忽略 favicon） | ✅ | ✅ | ✅ | ✅ |
| 论文列表非空（`.paper` ≥ 1 条，即后端可达） | ✅ | ✅ | ✅ | ✅ |
| 上传入口可点（`role=button` + `tabindex=0` + 可聚焦） | ✅ | ✅ | ✅ | ✅ |
| 无横向溢出（`scrollWidth <= clientWidth + 1`，报出越界元素） | ✅ | ✅ | ✅ | ✅ |
| 删除弹窗在 375px 可打开且高度 ≤ 812 | ✅ | ✅ | ✅ | ✅ |
| 流式前提能力（`ReadableStream` + `AbortController` + 顶栏高度 > 0） | ✅ | ✅ | ✅ | ✅ |

> 最后一行只验「SSE 降级分支的前提能力在不在」，不验「真的走了哪条分支」。
> 分支选择逻辑在 `web/lib/compat.ts`（`canStream()` 同时要求 `ReadableStream` 与
> `AbortController`），目前**没有单元测试**覆盖——项目没有引入 jest/vitest，
> 这条分支是在真机上靠「webkit 里能不能收到进度」人工确认的，属于遗留缺口。

跑法：

```bash
cd web
npm i -D @playwright/test
npx playwright install chromium firefox webkit
npx playwright test                 # 24 条，热启动 40 秒左右；冷启动大头是 next dev 首屏编译
npx playwright test --project=webkit --grep 375   # 只验窄屏
```

四个项目定义在 `playwright.config.ts`：`chromium` / `firefox` / `webkit` 三个桌面内核，
外加 `mobile-375`（`devices["iPhone SE"]` 的 webkit 内核 + 强制 375×812 视口）。
`webServer` 同时拉起后端（:8000）与 `next dev`（:3100），所以单跑 `npx playwright test`
不需要人工先起服务。

两个环境相关的坑已写进配置/脚本，改之前先看注释：

- `outputDir` 走 `PW_OUTPUT_DIR`。默认 `test-results/` 会在下次运行前被整目录删除，
  上万个 trace/截图文件时这一步又慢又容易撞上批量删除限制；CI 里指到按时间戳新建的目录。
- **别让 Playwright 自己管服务**。它默认通过 `webServer` 拉起后端和 `next dev`，
  但在这台机器上收尾时会一直等这两个进程退出：用例 38 秒跑完，进程不退，整套测试
  就挂在汇总之前（实测多挂 7 分钟到数小时）。`gracefulShutdown` 和 `stdout: "ignore"`
  都治不了。用 `scripts\uitest.ps1`：脚本先起服务并等健康检查，Playwright 检测到
  已就绪就不再接管（`reuseExistingServer`），跑完按进程树强杀。

```powershell
# 一键：起服务 → 跑 24 条 → 收服务（推荐）
powershell -ExecutionPolicy Bypass -File scripts\uitest.ps1
powershell -ExecutionPolicy Bypass -File scripts\uitest.ps1 -Project webkit -Grep 375
```

服务已手动起好时，`npx playwright test` 也能直接用（它检测到 3100/8000 已在监听就不接管）。

### 这套冒烟测不到什么

- **不是真机**：`webkit` 是 Windows 上的 WebKit 版本，`iPhone SE` 是视口+UA 模拟。
  真机 iOS Safari 的地址栏收缩、`100vh` 抖动、切后台挂起 `fetch` 都测不到，
  只能靠 §2 的降级策略兜。
- **国产双核浏览器**（360/QQ/搜狗）没有自动化入口，按 Chromium 110 内核推定，
  兼容模式（IE 内核）直接不支持。
- **不测视觉**：没有截图基线比对，改样式导致的错位不会报警，只测「有没有溢出/塌陷」。

## 4. 已知限制（不在本期解决）

1. **iOS 上无法后台续传**：切后台后 `fetch` 会被系统挂起，长解析任务只能靠
   轮询恢复——这已经是当前实现（轮询兜底），但用户会看到进度条「跳一下」。
2. **Android WebView 混合内容**：若宿主 App 用 `http://` 加载，`fetch` 到
   `https://` 后端会被拦。部署时前后端同协议，已在 README 部署章节标注。
3. **国产双核浏览器的「兼容模式」（IE 内核）不支持**，页面会提示升级；
   极速模式按 Chromium 110 对待。
4. **`backdrop-filter` 在低端 Android 上开销明显**，滚动时掉帧；已用
   `@media (pointer: coarse)` 之外的降级路径保留关闭开关（暗色/无模糊背景）。
