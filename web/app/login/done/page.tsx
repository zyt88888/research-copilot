"use client";
/**
 * 扫码登录中转页 —— 微信 / QQ 通道「最后一跳」的落脚点。
 *
 * 为什么需要它：这两家的二维码只能由厂商渲染，所以整个授权页是内嵌在
 * iframe 里的（`ScanPanel` 的 OAuthFrame）。厂商授权完成后回调也落在
 * **同一个 iframe** 上——后端如果直接 302 到 `/onboard`，跳的只是那个框，
 * 顶层窗口一动不动，用户看到的是资料页被塞进一个小方框里。
 *
 * 所以后端所有登录跳转都先到这里，由这一页决定怎么跳：
 *
 * - 在 iframe 里：`postMessage` 通知父窗口（同源），父窗口做整页跳转。
 *   不用 `window.top.location`：iframe 的 sandbox 没有授予
 *   `allow-top-navigation`，顶层跳转会被浏览器直接拒绝，且没有任何报错。
 * - 不在 iframe 里（用户点了「在新窗口打开」）：自己 replace 过去。
 *
 * `next` 必须在这里再校验一次。它来自查询串，也是唯一一处能把用户送到
 * 别处的入口，`//evil.com` 这种协议相对地址直接 replace 就是开放重定向
 * ——后端已经过滤过，但这一页也可能被人直接构造链接打开。
 */
import { useEffect, useState } from "react";
import { OAUTH_DONE_MSG, safeNext } from "../../../lib/oauthBridge";
import "./done.css";

export default function OAuthDonePage() {
  const [next, setNext] = useState("/");
  const [framed, setFramed] = useState(false);
  const [stuck, setStuck] = useState(false);

  useEffect(() => {
    const target = safeNext(new URLSearchParams(window.location.search).get("next"));
    setNext(target);

    if (window.self === window.top) {
      window.location.replace(target);
      return;
    }

    setFramed(true);
    try {
      // targetOrigin 用自身 origin：跨站的父页面收不到是故意的，
      // 它本来也不该被我们驱动跳转。
      window.parent.postMessage(
        { type: OAUTH_DONE_MSG, next: target },
        window.location.origin,
      );
    } catch {
      /* 父级不可达时交给下面的手点兜底 */
    }
    // 父窗口没装监听（比如页面是新版本、iframe 是旧的缓存）时不能干等
    const timer = window.setTimeout(() => setStuck(true), 1800);
    return () => window.clearTimeout(timer);
  }, []);

  const failed = next.includes("oauth_error=");

  return (
    <div className="done-shell">
      <div className="done-card" role="status" aria-live="polite">
        {!framed && !stuck ? (
          <div className="done-spin" aria-hidden="true" />
        ) : (
          <div className={failed ? "done-mark err" : "done-mark"} aria-hidden="true">
            {failed ? "!" : "✓"}
          </div>
        )}

        <h1>{failed ? "登录未完成" : "已登录"}</h1>
        <p className="done-text">
          {failed
            ? "正在回到登录页，那里会说明具体原因。"
            : framed
              ? "正在回到你刚才访问的页面。"
              : "正在跳转…"}
        </p>

        {stuck && (
          <>
            <p className="done-hint">
              这个页面没有收到上级窗口的响应。如果你是单独打开这个链接的，
              点下面继续；如果它嵌在登录框里，关掉登录框重新扫码会更稳妥。
            </p>
            <a className="done-link" href={next} target="_top" rel="noreferrer">
              继续前往
            </a>
          </>
        )}
      </div>
    </div>
  );
}
