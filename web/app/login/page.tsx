"use client";

import { useEffect, useState, type FormEvent } from "react";
import { apiJson, errorMessage } from "../../lib/http";
import { safeNext } from "../../lib/oauthBridge";
import { validatePassword } from "../../lib/password";
import ScanPanel, { type Channels } from "./ScanPanel";
import "./auth.css";

type Mode = "login" | "register" | "legacy" | "scan";
const MOBILE = /^1[3-9][0-9]{9}$/;

export default function LoginPage() {
  const [mode, setMode] = useState<Mode>("login");
  const [next, setNext] = useState("/");
  const [account, setAccount] = useState("");
  const [keepGuest, setKeepGuest] = useState(false);
  const [oauthError, setOauthError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const sp = new URLSearchParams(window.location.search);
    setNext(safeNext(sp.get("next")));
    const view = sp.get("mode");
    if (view === "register" || view === "legacy" || view === "scan") setMode(view);
    setKeepGuest(sp.get("keep") === "1");
    setOauthError(sp.get("oauth_error") || "");
  }, []);

  function switchMode(target: Mode) {
    if (mode === "legacy" || target === "legacy") setAccount("");
    setOauthError("");
    setMode(target);
  }

  return (
    <div className="auth-shell">
      <aside className="auth-brand">
        <div className="auth-brand-logo"><span className="dot-mark">🔬</span><span>科研小助手</span></div>
        <h1>把一篇 PDF，<br />读成一张<em>可追溯</em>的知识网</h1>
        <p className="lead">细粒度解析、抗幻觉问答、引用图谱、跨版本比对——每个结论都能点回到原文的那一段。</p>
        <ul className="auth-points">
          <li>按页、按段落切分，回答永远带出处</li>
          <li>引用关系自动成图，顺着脉络找上下游工作</li>
          <li>你的文库只有你能看到，别人的论文 ID 一律 404</li>
        </ul>
        <div className="auth-foot">本地优先 · 数据不离开你的账号</div>
      </aside>
      <section className="auth-panel">
        <div className="auth-card">
          <div className="auth-mobile-brand"><span className="dot-mark">🔬</span><span>科研小助手</span></div>
          <div className="auth-tabs" role="group" aria-label="登录或注册">
            <button type="button" aria-pressed={mode === "login"} data-active={mode === "login"}
              disabled={busy} onClick={() => switchMode("login")}>手机号登录</button>
            <button type="button" aria-pressed={mode === "register"} data-active={mode === "register"}
              disabled={busy} onClick={() => switchMode("register")}>注册</button>
          </div>
          {oauthError && <div className="auth-banner" role="alert">{oauthError}</div>}
          {mode === "scan" ? (
            <LegacyScan next={next} onSwitch={() => switchMode("login")} />
          ) : (
            <CredentialsForm key={mode} mode={mode} account={account} setAccount={setAccount}
              go={() => window.location.replace(safeNext(next))} keepGuest={keepGuest}
              busy={busy} setBusy={setBusy} switchMode={switchMode} />
          )}
        </div>
      </section>
    </div>
  );
}

// 兼容旧扫码链接；默认登录页不会申请二维码票据。
function LegacyScan({ next, onSwitch }: { next: string; onSwitch: () => void }) {
  const [channels, setChannels] = useState<Channels>({ email: false, sms: false });
  useEffect(() => {
    let alive = true;
    apiJson<Channels>("/api/auth/channels")
      .then((data) => { if (alive) setChannels(data); })
      .catch(() => { /* 通道不可用时仍可返回手机号登录 */ });
    return () => { alive = false; };
  }, []);
  return <ScanPanel channels={channels} next={next} onSwitch={onSwitch} />;
}

function CredentialsForm({ mode, account, setAccount, go, keepGuest, busy, setBusy, switchMode }: {
  mode: Exclude<Mode, "scan">;
  account: string;
  setAccount: (value: string) => void;
  go: () => void;
  keepGuest: boolean;
  busy: boolean;
  setBusy: (value: boolean) => void;
  switchMode: (mode: Mode) => void;
}) {
  const registering = mode === "register";
  const legacy = mode === "legacy";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [remember, setRemember] = useState(true);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const value = account.trim();
    if (legacy ? !value : !MOBILE.test(value)) {
      return setError(legacy ? "请输入原账号" : "请输入有效的 11 位手机号");
    }
    if (registering) {
      const validation = validatePassword(password);
      if (!validation.ok) return setError(validation.reason);
      if (password !== confirm) return setError("两次输入的密码不一致");
    } else if (!password) {
      return setError("请输入密码");
    }
    await send(registering ? "register" : "login", registering
      ? { account: value, password }
      : { account: value, password, remember });
  }

  async function send(action: "login" | "register" | "guest", body?: object) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await apiJson(`/api/auth/${action}`, {
        method: "POST",
        ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
      });
      go();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={submit} noValidate>
      {legacy && <h2>旧账号登录</h2>}
      {registering && keepGuest && <p className="auth-banner ok">注册后将保留当前游客会话的数据。</p>}
      {error && <div className="auth-banner" role="alert">{error}</div>}
      <div className="auth-field">
        <label className="auth-label" htmlFor="auth-account">{legacy ? "原账号" : "手机号"}</label>
        <input id="auth-account" className="auth-input" name="username"
          type={legacy ? "text" : "tel"} inputMode={legacy ? undefined : "tel"}
          autoComplete="username" placeholder={legacy ? "请输入原账号" : "请输入 11 位手机号"}
          value={account} onChange={(event) => setAccount(event.target.value)} required />
      </div>
      <div className="auth-field">
        <label className="auth-label" htmlFor="auth-password">{registering ? "设置密码" : "密码"}</label>
        <div className="auth-input-wrap">
          <input id="auth-password" className="auth-input" style={{ paddingRight: 56 }}
            type={showPassword ? "text" : "password"} name="password"
            autoComplete={registering ? "new-password" : "current-password"}
            value={password} onChange={(event) => setPassword(event.target.value)} required />
          <button type="button" className="auth-eye" onClick={() => setShowPassword(!showPassword)}
            aria-label={showPassword ? "隐藏密码" : "显示密码"}>{showPassword ? "隐藏" : "显示"}</button>
        </div>
        {registering && <div className="auth-msg">8–32 位，字母、数字和 ! . , ? 中至少包含两类。</div>}
      </div>
      {registering ? (
        <div className="auth-field">
          <label className="auth-label" htmlFor="auth-confirm">确认密码</label>
          <input id="auth-confirm" className="auth-input" type="password" autoComplete="new-password"
            value={confirm} onChange={(event) => setConfirm(event.target.value)} required />
        </div>
      ) : (
        <label className="auth-check"><input type="checkbox" checked={remember}
          onChange={(event) => setRemember(event.target.checked)} /><span>记住我</span></label>
      )}
      <button type="submit" className="auth-submit" disabled={busy}>
        {busy ? "处理中…" : registering ? "注册并登录" : "登录"}
      </button>
      {registering && <p className="auth-msg">手机号仅作为登录账号，不验证归属，也不能用于自助找回密码。</p>}
      {!legacy && <div className="auth-alt">
        {registering ? "已有账号？" : "还没有账号？"}
        <button type="button" disabled={busy} onClick={() => switchMode(registering ? "login" : "register")}>
          {registering ? "去登录" : "去注册"}
        </button>
      </div>}
      {mode === "login" && <>
        <div className="auth-divider">或</div>
        <button className="auth-submit ghost" type="button" disabled={busy}
          onClick={() => void send("guest")}>游客登录</button>
        <div className="auth-msg" style={{ justifyContent: "center" }}>游客数据仅保留 24 小时，退出即清除</div>
        <div className="auth-alt"><button type="button" disabled={busy}
          onClick={() => switchMode("legacy")}>旧账号登录</button></div>
      </>}
      {legacy && <div className="auth-alt"><button type="button" disabled={busy}
        onClick={() => switchMode("scan")}>使用原扫码方式</button></div>}
    </form>
  );
}
