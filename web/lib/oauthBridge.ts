/**
 * 扫码登录 iframe ⇄ 顶层窗口之间的协议常量。
 *
 * 真实通道的授权页只能内嵌（二维码由微信/QQ 渲染），厂商回调也落在
 * iframe 里；后端把跳转统一交给 `/login/done` 这一页，它 postMessage
 * 通知父窗口，父窗口（`ScanPanel`）收到后才整页跳转。
 *
 * 两处必须用同一个 type 字符串，放这里免得改一处忘一处。
 */
export const OAUTH_DONE_MSG = "rc-oauth-done";

/** 同源 WebSocket 之外，站内唯一能把用户送走的入口，必须校验。 */
export function safeNext(raw: string | null): string {
  if (!raw) return "/";
  // `//evil.com` 与 `/\evil.com` 都会被浏览器当成跨站地址
  if (!raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/\\")) {
    return "/";
  }
  return raw;
}
