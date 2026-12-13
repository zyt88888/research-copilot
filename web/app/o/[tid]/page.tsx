"use client";
/**
 * 手机端扫码确认页。
 *
 * 用户用手机扫 PC 上的二维码后打开的，就是这一页。它**必须匿名可访问**——
 * 此刻手机还没登录，任何鉴权都会把扫码流程掐死在第一步。
 *
 * 待确认的票据由 PC 端签出，服务端只认「状态从 pending 变 confirmed」这
 * 一次转变，所以连点两下、刷新后重提，都只会生效一次；重复提交会拿到
 * 410，页面据此显示「已经确认过了」，而不是一个红叉。
 *
 * 身份不是这里给的：后端按设备 cookie 签发 subject，服务端算，前端不参与。
 * 放行前页面会先亮出「这台手机将以谁的身份进入」（老设备显示昵称，
 * 新设备提示将创建新账号），用户看清再点「确认 / 拒绝」。
 */
import { useEffect, useState } from "react";
import { apiJson, errorMessage } from "../../../lib/http";
import "./confirm.css";

type PeekIdentity = { known: boolean; display_name: string };
type Peek = {
  tid: string;
  expires_at: string;
  next_path: string;
  identity?: PeekIdentity;
};
type Phase = "loading" | "ready" | "saving" | "done" | "refused" | "dead";

export default function ConfirmPage({ params }: { params: { tid: string } }) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [peek, setPeek] = useState<Peek | null>(null);
  const [name, setName] = useState("");
  const [msg, setMsg] = useState("");

  useEffect(() => {
    let alive = true;
      apiJson<Peek>(`/api/auth/oauth/demo/peek/${encodeURIComponent(params.tid)}`)
      .then((d) => {
        if (!alive) return;
        setPeek(d);
        // 老设备把上次的昵称预填进称呼框：confirm 侧「只补空、不覆盖」，
        // 用户不改就原样续用，想改也能直接改。
        if (d.identity?.known && d.identity.display_name) {
          setName((cur) => cur || d.identity!.display_name);
        }
        setPhase("ready");
      })
      .catch((e) => {
        if (!alive) return;
        // 404/410 是「码已失效/已用过」，属于预期内的状态而不是错误，
        // 用死胡同页讲清楚，别给用户一个技术性报错。
        setMsg(errorMessage(e));
        setPhase("dead");
      });
    return () => {
      alive = false;
    };
  }, [params.tid]);

  async function confirm() {
    if (phase !== "ready") return;
    setPhase("saving");
    setMsg("");
    try {
      await apiJson("/api/auth/oauth/demo/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tid: params.tid, nickname: name.trim() }),
      });
      setPhase("done");
    } catch (e) {
      const text = errorMessage(e);
      // 「已用过」不是失败：可能刚才点了一下没等到响应，其实已经成功了
      if (text.includes("使用过")) {
        setMsg("这个二维码已经确认过了，请直接回到电脑上查看。");
        setPhase("done");
        return;
      }
      setMsg(text);
      setPhase("ready");
    }
  }

  async function refuse() {
    if (phase !== "ready") return;
    setPhase("saving");
    setMsg("");
    try {
      await apiJson("/api/auth/oauth/demo/deny", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tid: params.tid }),
      });
      setPhase("refused");
    } catch (e) {
      const text = errorMessage(e);
      // 「已确认过」不是失败：可能刚才点过确认没等到响应
      if (text.includes("确认过了")) {
        setMsg("这个二维码已经确认过了，请直接回到电脑上查看。");
        setPhase("done");
        return;
      }
      setMsg(text);
      setPhase("ready");
    }
  }

  return (
    <div className="confirm-shell">
      <div className="confirm-card">
        {phase === "loading" && <div className="confirm-loading">正在校验二维码…</div>}

        {phase === "dead" && (
          <>
            <div className="confirm-icon dead">⚠️</div>
            <h1>二维码不可用</h1>
            <p className="confirm-lede">{msg || "这个二维码已失效或已被使用。"}</p>
            <p className="confirm-hint">
              请回到电脑上，点「换一张」重新生成二维码后再扫。
            </p>
          </>
        )}

        {phase === "done" && (
          <>
            <div className="confirm-icon ok">✓</div>
            <h1>已确认登录</h1>
            <p className="confirm-lede">
              {msg || "这台手机已经授权，电脑端会在几秒内自动进入。"}
            </p>
            <p className="confirm-hint">
              你现在可以关掉这个页面，也可以直接切回电脑继续。
            </p>
          </>
        )}

        {phase === "refused" && (
          <>
            <div className="confirm-icon dead">🚫</div>
            <h1>已拒绝这次登录</h1>
            <p className="confirm-lede">
              那台电脑不会进入你的账号。如果刚才其实是你在操作，请回到电脑上点「重新生成二维码」再扫一次。
            </p>
            <p className="confirm-hint">这个二维码已作废，不用再管它。</p>
          </>
        )}

        {(phase === "ready" || phase === "saving") && (
          <>
            <div className="confirm-icon">🖥</div>
            <h1>允许这台电脑登录？</h1>
            <p className="confirm-lede">
              你刚扫描的是一台电脑上的登录二维码。确认后，那台电脑会以你的身份进入。
            </p>
            {peek?.identity && (
              <div className="confirm-ident" data-known={peek.identity.known}>
                {peek.identity.known ? (
                  <>
                    这台手机将以 <b>{peek.identity.display_name || "之前的账号"}</b>{" "}
                    的身份登录
                  </>
                ) : (
                  <>这台手机还没有登录过，确认后将创建一个新账号</>
                )}
              </div>
            )}
            <label className="confirm-field" htmlFor="cf-name">
              怎么称呼你 <span>可选，之后也能改</span>
            </label>
            <input
              id="cf-name"
              type="text"
              maxLength={40}
              placeholder="例如：李老师 / 小王"
              value={name}
              onChange={(e) => setName(e.target.value)}
              autoComplete="nickname"
            />

            {msg && (
              <div className="confirm-msg" role="alert">
                {msg}
              </div>
            )}

            <button
              className="confirm-btn"
              type="button"
              onClick={confirm}
              disabled={phase === "saving"}
            >
              {phase === "saving" ? "正在确认…" : "确认登录这台电脑"}
            </button>
            <button
              className="confirm-refuse"
              type="button"
              onClick={refuse}
              disabled={phase === "saving"}
            >
              不是我的操作，拒绝登录
            </button>
            <div className="confirm-hint">
              {peek && (
                <>
                  这个二维码会在{" "}
                  {new Date(peek.expires_at).toLocaleTimeString("zh-CN", {
                    hour: "2-digit",
                    minute: "2-digit",
                  })}{" "}
                  前后失效。
                </>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
