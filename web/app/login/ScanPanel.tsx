"use client";
/**
 * 扫码登录面板。
 *
 * 三个通道，共用一套「出码 → 手机确认 → PC 拿到会话」的交互：
 *
 * - **微信 / QQ**：iframe 直接加载后端 `/oauth/{p}/start`，那里 302 到厂商
 *   授权页。二维码内容由厂商签发，本站既拿不到也不该伪造，所以只能内嵌。
 * - **演示通道**：本站签发的身份。用 `qrcode` 把扫码地址画成本地二维码，
 *   手机打开后点「确认登录」，PC 端轮询票据。
 *
 * 三条不做的事，都是「假登录」的常见形态：
 *
 * 1. **未开通不渲染入口**。微信/QQ 没配 AppID 时，`channels.oauth[p].ready`
 *    是 false，这里显示缺哪几项配置，而不是画一个扫不出东西的二维码。
 * 2. **不伪造二维码**。演示通道的码指向本站真实地址，扫开是一个真的确认页，
 *    不是一张示意图。
 * 3. **轮询单次失败不终止**。网络抖一下就把二维码判死，用户会以为是自己
 *    手机的问题。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import QRCode from "qrcode";
import { apiJson, errorMessage } from "../../lib/http";
import { OAUTH_DONE_MSG, safeNext } from "../../lib/oauthBridge";

export type OAuthStatus = {
  provider: string;
  label: string;
  kind: "oauth" | "demo";
  ready: boolean;
  missing: string[];
  note?: string;
  scan_ttl?: number;
  doc?: string;
};

export type Channels = {
  email: boolean;
  sms: boolean;
  sms_provider?: string | null;
  sms_missing?: string[];
  oauth?: Record<string, OAuthStatus>;
};

type DemoTicket = {
  tid: string;
  scan_path: string;
  /** 领取密钥：只在出码的这个浏览器里有。别人看到二维码也取不走会话。 */
  claim: string;
  expires_in: number;
};
type DemoPoll = {
  status: "pending" | "confirmed" | "expired" | "claimed_elsewhere" | "denied";
  redirect?: string;
  created?: boolean;
};

/** 展示顺序：微信 → QQ → 演示。演示放最后，它不是微信/QQ 的替代品。 */
const ORDER = ["wechat", "qq", "demo"] as const;
type ProviderKey = (typeof ORDER)[number];

function sortProviders(oauth?: Record<string, OAuthStatus>): OAuthStatus[] {
  if (!oauth) return [];
  return ORDER.map((k) => oauth[k]).filter(Boolean);
}

export default function ScanPanel({
  channels,
  next,
  onSwitch,
}: {
  channels: Channels;
  next: string;
  onSwitch: () => void;
}) {
  const providers = useMemo(() => sortProviders(channels.oauth), [channels.oauth]);
  // 默认挑第一个已开通的通道：一进来就停在「未开通」页面上，用户会以为
  // 整个登录都坏了。全部未开通时退到第一个，让它明确说明原因。
  const initial = providers.find((p) => p.ready)?.provider as ProviderKey | undefined;
  const [active, setActive] = useState<ProviderKey | undefined>(
    initial ?? (providers[0]?.provider as ProviderKey | undefined),
  );

  // 通道信息在挂载后异步到达，active 需要在那一刻补射一次
  useEffect(() => {
    if (active && providers.some((p) => p.provider === active)) return;
    const pick = providers.find((p) => p.ready) ?? providers[0];
    if (pick) setActive(pick.provider as ProviderKey);
  }, [providers, active]);

  // 真实通道的授权页在 iframe 里，厂商回调也落在 iframe 内，后端把回调
  // 统一改跳 /login/done，由那一页 postMessage 回来——这里负责整页跳转。
  // 只认同源消息：`event.origin` 是唯一可信的来源标记，别信 data 里的字段。
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.origin !== window.location.origin) return;
      const data = e.data as { type?: string; next?: string } | null;
      if (!data || data.type !== OAUTH_DONE_MSG) return;
      window.location.replace(safeNext(typeof data.next === "string" ? data.next : null));
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  const current = providers.find((p) => p.provider === active);

  if (!providers.length) {
    return (
      <div className="scan-panel">
        <div className="auth-banner info">
          扫码通道信息暂未取到，请直接使用账号密码登录。
        </div>
        <button className="auth-submit ghost" type="button" onClick={onSwitch}>
          使用账号密码登录
        </button>
      </div>
    );
  }

  return (
    <div className="scan-panel">
      <div className="scan-tabs" role="tablist" aria-label="扫码登录通道">
        {providers.map((p) => (
          <button
            key={p.provider}
            role="tab"
            aria-selected={active === p.provider}
            data-active={active === p.provider}
            data-ready={p.ready}
            onClick={() => setActive(p.provider as ProviderKey)}
          >
            {p.label}
            {!p.ready && <span className="scan-dot" aria-hidden="true" />}
          </button>
        ))}
      </div>

      {current && !current.ready ? (
        <NotReady status={current} />
      ) : current?.kind === "demo" ? (
        <DemoScan next={next} status={current} />
      ) : current ? (
        <OAuthFrame provider={current.provider} next={next} label={current.label} />
      ) : null}

      <div className="auth-divider">或</div>
      <button className="auth-submit ghost" type="button" onClick={onSwitch}>
        使用账号密码登录
      </button>
      <div className="auth-alt" style={{ marginTop: 10, justifyContent: "center" }}>
        登录后需要完善学校 / 院系等身份信息，才能使用问答与上传
      </div>
    </div>
  );
}

/** 未开通：把「缺什么」原样列出来，而不是一句「暂不可用」。 */
function NotReady({ status }: { status: OAuthStatus }) {
  return (
    <div className="scan-stub">
      <div className="scan-stub-title">{status.label}扫码登录尚未开通</div>
      <ul className="scan-missing">
        {status.missing.map((m) => (
          <li key={m}>
            <code>{m}</code>
          </li>
        ))}
      </ul>
      <p className="scan-hint">
        这些是需要运维补的环境变量，不是你在界面上能解决的。开通后此入口自动出现。
        {status.doc && (
          <>
            {" "}
            <a href={status.doc} target="_blank" rel="noreferrer noopener">
              开通指引
            </a>
          </>
        )}
      </p>
      <p className="scan-hint">
        换用下面的「演示通道」或账号密码，功能完全相同。
      </p>
    </div>
  );
}

/** 微信 / QQ：内嵌厂商授权页，二维码由厂商渲染。 */
function OAuthFrame({
  provider,
  next,
  label,
}: {
  provider: string;
  next: string;
  label: string;
}) {
  // 直接指向 start（不是 channels 里的静态 URL）：每次挂载都要一张新票据，
  // state 是一次性的，复用旧地址会在回调时被判「已使用」。
  const src = `/api/auth/oauth/${provider}/start?next=${encodeURIComponent(next)}`;
  return (
    <div className="scan-frame-wrap">
      <iframe
        className="scan-frame"
        src={src}
        title={`${label}扫码登录`}
        // 授权页只需要读，不给它任何额外能力
        sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
        referrerPolicy="no-referrer"
      />
      <div className="scan-hint">
        在手机上打开{label}，扫一扫上面的二维码并确认授权。
      </div>
      {/* sandbox 没给 allow-top-navigation（给了等于让 iframe 能劫持整页），
          所以回调必须靠父窗口代跳；万一厂商页面设了 X-Frame-Options 直接
          拒绝被内嵌，这里还有一条顶层的路。 */}
      <a className="scan-newwin" href={src} target="_blank" rel="noreferrer noopener">
        二维码没显示出来？在新窗口打开
      </a>
    </div>
  );
}

/** 演示通道：本站签发身份，二维码指向本站确认页。 */
function DemoScan({ next, status }: { next: string; status: OAuthStatus }) {
  const [ticket, setTicket] = useState<DemoTicket | null>(null);
  const [qr, setQr] = useState("");
  const [err, setErr] = useState("");
  const [state, setState] = useState<
    "loading" | "waiting" | "expired" | "claimed" | "rejected"
  >("loading");
  const [left, setLeft] = useState(0);
  // 轮询与倒计时都会在重开时被替换，用 ref 保证只有最新一轮在跑
  const alive = useRef(true);

  const issue = useCallback(async () => {
    setErr("");
    setQr("");
    setState("loading");
    try {
      const t = await apiJson<DemoTicket>("/api/auth/oauth/demo/ticket", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ next_path: next }),
      });
      if (!alive.current) return;
      setTicket(t);
      setLeft(t.expires_in);
      setState("waiting");
    } catch (e) {
      if (alive.current) setErr(errorMessage(e));
    }
  }, [next]);

  useEffect(() => {
    alive.current = true;
    issue();
    return () => {
      alive.current = false;
    };
  }, [issue]);

  // 二维码内容 = 当前站点 origin + 后端给的 scan_path。
  // 不拼绝对地址（后端不知道用户从哪个域名/端口进来的）。
  useEffect(() => {
    if (!ticket) return;
    let ok = true;
    const url = `${window.location.origin}${ticket.scan_path}`;
    QRCode.toDataURL(url, { margin: 1, width: 220, errorCorrectionLevel: "M" })
      .then((d) => {
        if (ok) setQr(d);
      })
      .catch(() => {
        // 画不出来就把地址亮出来，用户还能手输/复制——总比一片空白好
        if (ok) setQr("");
      });
    return () => {
      ok = false;
    };
  }, [ticket]);

  useEffect(() => {
    if (!ticket || state !== "waiting") return;
    let stop = false;
    const tick = async () => {
      try {
        const r = await apiJson<DemoPoll>(
          `/api/auth/oauth/demo/poll?tid=${encodeURIComponent(ticket.tid)}`
          + `&claim=${encodeURIComponent(ticket.claim)}`,
        );
        if (stop) return;
        if (r.status === "confirmed") {
          // 用 replace 而不是路由跳转：会话是刚种下的 cookie，整页重载
          // 才能让首屏所有请求都带上它。
          window.location.replace(r.redirect || "/");
          return;
        }
        if (r.status === "expired") {
          setState("expired");
          stop = true;
        } else if (r.status === "denied") {
          // 手机端明确点了「拒绝」——和过期一样终止轮询，但文案要说清是谁拒的
          setState("rejected");
          stop = true;
        } else if (r.status === "claimed_elsewhere") {
          setState("claimed");
          stop = true;
        }
      } catch {
        // 单次失败不终止轮询：这多半是网络抖动，不该让用户重扫
      }
    };
    const id = setInterval(tick, 2000);
    tick();
    return () => {
      stop = true;
      clearInterval(id);
    };
  }, [ticket, state]);

  useEffect(() => {
    if (state !== "waiting") return;
    const id = setInterval(() => {
      setLeft((s) => {
        if (s <= 1) {
          clearInterval(id);
          setState("expired");
          return 0;
        }
        return s - 1;
      });
    }, 1000);
    return () => clearInterval(id);
  }, [state]);

  return (
    <div className="scan-body">
      {err && <div className="auth-banner" role="alert">{err}</div>}

      {state === "expired" && (
        <div className="scan-stub">
          <div className="scan-stub-title">二维码已过期</div>
          <p className="scan-hint">
            二维码有效期 {status.scan_ttl ?? 180} 秒，超时后需要重新生成。
          </p>
          <button className="auth-submit ghost" type="button" onClick={issue}>
            重新生成二维码
          </button>
        </div>
      )}

      {state === "rejected" && (
        <div className="scan-stub">
          <div className="scan-stub-title">手机端已拒绝这次登录</div>
          <p className="scan-hint">
            如果不是你在手机上操作的，那正说明防护生效了。确认是你本人后点下面重新生成。
          </p>
          <button className="auth-submit ghost" type="button" onClick={issue}>
            重新生成二维码
          </button>
        </div>
      )}

      {state === "claimed" && (
        <div className="scan-stub">
          <div className="scan-stub-title">已在另一个窗口完成登录</div>
          <p className="scan-hint">
            同一个二维码只能换一次会话。若那个窗口不是你要用的，刷新本页重新扫码。
          </p>
          <button className="auth-submit ghost" type="button" onClick={issue}>
            重新生成二维码
          </button>
        </div>
      )}

      {(state === "loading" || state === "waiting") && (
        <>
          <div className="scan-qr-box">
            {qr ? (
              <img className="scan-qr" src={qr} alt="扫码登录二维码" width={220} height={220} />
            ) : (
              <div className="scan-qr-placeholder">
                {state === "loading" ? "正在生成二维码…" : "二维码渲染失败"}
              </div>
            )}
          </div>
          <div className="scan-status" aria-live="polite">
            {state === "waiting"
              ? `等待手机确认… ${left > 0 ? `${left} 秒后失效` : ""}`
              : "正在准备…"}
          </div>
          {ticket && !qr && (
            <div className="scan-fallback">
              无法显示二维码？在手机上打开：
              <code>{`${typeof window !== "undefined" ? window.location.origin : ""}${ticket.scan_path}`}</code>
            </div>
          )}
          {status.note && <div className="scan-hint">{status.note}</div>}
          <div className="scan-actions">
            <button type="button" className="auth-link" onClick={issue}>
              换一张
            </button>
          </div>
        </>
      )}
    </div>
  );
}
