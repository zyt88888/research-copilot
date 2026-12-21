"use client";

import { useEffect, useState, type FormEvent } from "react";
import { apiJson, errorMessage } from "../../lib/http";
import { safeNext } from "../../lib/oauthBridge";
import { ROLE_OPTIONS, validatePassword } from "../../lib/password";
import "./auth.css";

type Mode = "login" | "register" | "legacy";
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
    if (view === "register" || view === "legacy") setMode(view);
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
        <div className="auth-brand-kicker">RESEARCH COPILOT · 与你同行的阅读搭子</div>
        <h1>一页一页读过的辛苦，<br />交给一张<em>有来处的</em>知识网</h1>
        <p className="lead">厚重的文献被轻轻裁开，编成一目了然的脉络；每次问答都注明出自哪一段——读到哪里、想到哪里，皆有迹可循。</p>

        <div className="auth-chips" aria-label="核心能力">
          <span>🔍 细读入微</span>
          <span>🛡 答必有据</span>
          <span>🕸 脉络成图</span>
          <span>📊 版本对照</span>
        </div>

        <div className="auth-flow" aria-label="使用流程">
          <span className="auth-flow-step"><b>01</b> 放进一篇 PDF</span>
          <span className="auth-flow-arrow">→</span>
          <span className="auth-flow-step"><b>02</b> 慢慢读透</span>
          <span className="auth-flow-arrow">→</span>
          <span className="auth-flow-step"><b>03</b> 有出处地追问</span>
          <span className="auth-flow-arrow">→</span>
          <span className="auth-flow-step"><b>04</b> 顺着脉络找文献</span>
        </div>

        <ul className="auth-points">
          <li><span className="auth-point-ico">📄</span><span><b>逐页逐段细读</b>，回答都能落回原文那一段，不张冠李戴</span></li>
          <li><span className="auth-point-ico">🔗</span><span><b>引用自动织成网</b>，顺藤摸瓜，上下游工作一目了然</span></li>
          <li><span className="auth-point-ico">🌐</span><span><b>中英两相宜</b>，公式、引用编号与链接皆原样保留</span></li>
          <li><span className="auth-point-ico">🔒</span><span><b>文库只属于你</b>，按账号隔离，数据从不串门</span></li>
        </ul>
        <div className="auth-foot">📖 把厚书读薄 · 让每一次思考都有来处</div>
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
          <CredentialsForm key={mode} mode={mode} account={account} setAccount={setAccount}
            go={() => window.location.replace(safeNext(next))} keepGuest={keepGuest}
            busy={busy} setBusy={setBusy} switchMode={switchMode} />
        </div>
      </section>
    </div>
  );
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
  // 身份默认空：注册时必须显式选一个，避免用户跳过。
  const [role, setRole] = useState("");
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
      if (!role) return setError("请选择你的身份");
      const validation = validatePassword(password);
      if (!validation.ok) return setError(validation.reason);
      if (password !== confirm) return setError("两次输入的密码不一致");
    } else if (!password) {
      return setError("请输入密码");
    }
    await send(registering ? "register" : "login", registering
      ? { account: value, password, role }
      : { account: value, password, remember });
  }

  async function send(action: "login" | "register", body: object) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      // 登录/注册本身是很轻的接口，正常应在 1 秒内返回；给 5 秒上限，
      // 超时就明确报错，绝不让用户对着「处理中…」干等。
      await apiJson(`/api/auth/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }, 5000);
      go();
    } catch (e) {
      const msg = errorMessage(e);
      setError(/超时|timeout/i.test(msg)
        ? "网络较慢，登录未在 5 秒内完成，请重试；若已进入首页可直接刷新使用"
        : msg);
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
        <>
          <div className="auth-field">
            <label className="auth-label" htmlFor="auth-confirm">确认密码</label>
            <input id="auth-confirm" className="auth-input" type="password" autoComplete="new-password"
              value={confirm} onChange={(event) => setConfirm(event.target.value)} required />
          </div>
          <div className="auth-field">
            <span className="auth-label">你的身份 <span style={{ color: "#f87171" }}>*</span>
              <span className="hint">注册后可在个人主页修改</span></span>
            <div className="auth-roles" role="group" aria-label="选择身份">
              {ROLE_OPTIONS.map(r => (
                <button key={r.value} type="button" data-active={role === r.value}
                  aria-pressed={role === r.value} onClick={() => setRole(r.value)}>
                  {r.label}
                </button>
              ))}
            </div>
          </div>
        </>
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
      {mode === "login" && <div className="auth-alt"><button type="button" disabled={busy}
        onClick={() => switchMode("legacy")}>旧账号登录</button></div>}
    </form>
  );
}
