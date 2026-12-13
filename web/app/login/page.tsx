"use client";
/**
 * 登录 / 注册页。
 *
 * 三件事值得先说清楚，都是踩过之后才写对的：
 *
 * 1) `next` 参数必须校验。`/login?next=//evil.com` 这种协议相对 URL 会让
 *    浏览器跳到外站，是标准的开放重定向。只接受以单个 `/` 开头的站内路径。
 *
 * 2) 两个 Tab 共用同一个 `account` 状态。用户在登录页填了账号、发现没注册、
 *    切到注册页，账号应该还在——否则要重敲一遍，是最容易被骂的细节。
 *
 * 3) 倒计时的 interval 必须在卸载/重发时清掉。定时器泄漏在这里的表现是
 *    「切到注册页再切回来，倒计时数字乱跳」。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiJson, errorMessage } from "../../lib/http";
import {
  detectAccountType,
  ROLE_OPTIONS,
  strength,
  validatePassword,
} from "../../lib/password";
import ScanPanel, { type Channels } from "./ScanPanel";
import "./auth.css";

type Mode = "scan" | "login" | "register" | "reset";

const COUNTDOWN_SECONDS = 60;

/**
 * 60 秒倒计时。注册与找回密码共用——两处如果各写一份，必然有一处忘了
 * 在卸载时 clearInterval，表现为「切回来数字乱跳」。
 */
function useCountdown() {
  const [left, setLeft] = useState(0);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const stop = useCallback(() => {
    if (timer.current) {
      clearInterval(timer.current);
      timer.current = null;
    }
  }, []);
  useEffect(() => stop, [stop]);

  const start = useCallback(
    (seconds: number) => {
      stop();
      setLeft(seconds);
      timer.current = setInterval(() => {
        setLeft((s) => {
          if (s <= 1) {
            stop();
            return 0;
          }
          return s - 1;
        });
      }, 1000);
    },
    [stop],
  );

  return { left, start };
}

export default function LoginPage() {
  // 默认落在扫码：新用户不需要邮箱验证码就能进站，扫码后补身份。
  // 邮箱通道没配的环境里，密码登录也走不通（注册要验证码），扫码是唯一活路。
  const [mode, setMode] = useState<Mode>("scan");
  const [next, setNext] = useState("/");
  const [channels, setChannels] = useState<Channels>({ email: false, sms: false });
  // 扫码回调失败时后端 302 回 /login?oauth_error=...，这里接住并原样展示。
  const [oauthError, setOauthError] = useState("");
  // 找回密码成功后的绿色提示：带回登录 Tab 显示，避免用户以为没成功
  const [notice, setNotice] = useState("");
  // 来自游客提示条的「注册并保留数据」：注册时后端会迁移游客数据
  const [keepGuest, setKeepGuest] = useState(false);

  // 三个视图共享，切 Tab 不清空
  const [account, setAccount] = useState("");

  useEffect(() => {
    const sp = new URLSearchParams(window.location.search);
    // 只接受站内路径，挡掉 //evil.com 这类协议相对地址
    const raw = sp.get("next") || "/";
    setNext(raw.startsWith("/") && !raw.startsWith("//") ? raw : "/");
    // 游客提示条上的「注册正式账号」直接落到注册 Tab，省一次手动切换
    if (sp.get("mode") === "register") setMode("register");
    // 扫码回调失败：后端把原因塞在 oauth_error 里跳回来。这条不落到
    // 登录表单的 notice 上——那条是绿色的成功样式，红绿反了会误导。
    const oe = sp.get("oauth_error");
    if (oe) {
      setOauthError(oe);
      setMode("login");
    }
    // keep=1 表示「带着游客数据来注册」，注册页要先把这件事说清楚
    if (sp.get("keep") === "1") setKeepGuest(true);
  }, []);

  useEffect(() => {
    let alive = true;
    apiJson<Channels>("/api/auth/channels")
      .then((c) => { if (alive) setChannels(c); })
      .catch(() => { /* 拿不到就按「都不可用」处理，获取验证码时会给出原因 */ });
    return () => { alive = false; };
  }, []);

  const go = useCallback((target: string) => {
    // replace 而不是 push：登录页不该留在后退历史里
    window.location.replace(target || "/");
  }, []);

  return (
    <div className="auth-shell">
      <aside className="auth-brand">
        <div className="auth-brand-logo">
          <span className="dot-mark">🔬</span>
          <span>科研小助手</span>
        </div>
        <h1>
          把一篇 PDF，<br />
          读成一张<em>可追溯</em>的知识网
        </h1>
        <p className="lead">
          细粒度解析、抗幻觉问答、引用图谱、跨版本比对——每个结论都能点回到原文的那一段。
        </p>
        <ul className="auth-points">
          <li>按页、按段落切分，回答永远带出处</li>
          <li>引用关系自动成图，顺着脉络找上下游工作</li>
          <li>你的文库只有你能看到，别人的论文 ID 一律 404</li>
        </ul>
        <div className="auth-foot">本地优先 · 数据不离开你的账号</div>
      </aside>

      <section className="auth-panel">
        <div className="auth-card">
          <div className="auth-mobile-brand">
            <span className="dot-mark">🔬</span>
            <span>科研小助手</span>
          </div>

          {mode === "reset" ? (
            <div className="auth-head">
              <button
                type="button"
                className="auth-back"
                onClick={() => { setNotice(""); setMode("login"); }}
              >
                ← 返回登录
              </button>
              <h2>找回密码</h2>
              <p>用注册邮箱收一个验证码，验证通过后直接设置新密码。</p>
            </div>
          ) : (
            <div className="auth-tabs" role="tablist" aria-label="登录或注册">
              <button
                role="tab"
                aria-selected={mode === "scan"}
                data-active={mode === "scan"}
                onClick={() => { setOauthError(""); setNotice(""); setMode("scan"); }}
              >
                扫码登录
              </button>
              <button
                role="tab"
                aria-selected={mode === "login"}
                data-active={mode === "login"}
                onClick={() => { setOauthError(""); setNotice(""); setMode("login"); }}
              >
                密码登录
              </button>
              <button
                role="tab"
                aria-selected={mode === "register"}
                data-active={mode === "register"}
                onClick={() => { setOauthError(""); setMode("register"); }}
              >
                注册
              </button>
            </div>
          )}

          {oauthError && (
            <div className="auth-banner" role="alert">
              {oauthError}
              <button
                type="button"
                className="auth-banner-x"
                onClick={() => setOauthError("")}
                aria-label="关闭提示"
              >
                ×
              </button>
            </div>
          )}

          {mode === "scan" && (
            <ScanPanel
              channels={channels}
              next={next}
              onSwitch={() => { setOauthError(""); setMode("login"); }}
            />
          )}

          {mode === "login" && (
            <LoginForm
              account={account}
              setAccount={setAccount}
              next={next}
              go={go}
              notice={notice}
              clearNotice={() => setNotice("")}
              onNeedRegister={() => setMode("register")}
              onNeedReset={() => { setNotice(""); setMode("reset"); }}
            />
          )}
          {mode === "register" && (
            <RegisterForm
              account={account}
              setAccount={setAccount}
              channels={channels}
              next={next}
              go={go}
              keepGuest={keepGuest}
              onNeedLogin={() => setMode("login")}
            />
          )}
          {mode === "reset" && (
            <ResetForm
              account={account}
              setAccount={setAccount}
              channels={channels}
              onDone={() => {
                setNotice("密码已重置，请用新密码登录");
                setMode("login");
              }}
              onBack={() => setMode("login")}
            />
          )}
        </div>
      </section>
    </div>
  );
}

/* ============================== 登录 ============================== */

function LoginForm({
  account, setAccount, next, go, notice, clearNotice, onNeedRegister, onNeedReset,
}: {
  account: string;
  setAccount: (v: string) => void;
  next: string;
  go: (t: string) => void;
  notice: string;
  clearNotice: () => void;
  onNeedRegister: () => void;
  onNeedReset: () => void;
}) {
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [remember, setRemember] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [guestLoading, setGuestLoading] = useState(false);
  const [err, setErr] = useState("");
  const [fieldErr, setFieldErr] = useState<{ account?: string; password?: string }>({});

  const type = detectAccountType(account);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (submitting) return;
    const fe: typeof fieldErr = {};
    if (!account.trim()) fe.account = "请输入邮箱或手机号";
    if (!password) fe.password = "请输入密码";
    setFieldErr(fe);
    setErr("");
    if (Object.keys(fe).length) return;

    setSubmitting(true);
    try {
      await apiJson("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ account: account.trim(), password, remember }),
      });
      go(next);
    } catch (e) {
      // 429 是账号级/ IP 级锁定，提示里已经带了「15 分钟后再试」
      setErr(errorMessage(e));
      setSubmitting(false);
    }
  }

  async function asGuest() {
    if (guestLoading) return;
    setGuestLoading(true);
    setErr("");
    try {
      await apiJson("/api/auth/guest", { method: "POST" });
      go(next);
    } catch (e) {
      setErr(errorMessage(e));
      setGuestLoading(false);
    }
  }

  return (
    <form className="auth-form" onSubmit={submit} noValidate>
      {notice && (
        <div className="auth-banner ok" role="status">
          {notice}
          <button type="button" className="auth-banner-x" onClick={clearNotice} aria-label="关闭提示">
            ×
          </button>
        </div>
      )}
      {err && <div className="auth-banner" role="alert">{err}</div>}

      <div className="auth-field">
        <label className="auth-label" htmlFor="login-account">
          账号
          {type !== "unknown" && (
            <span className="hint">{type === "phone" ? "手机号" : "邮箱"}</span>
          )}
        </label>
        <div className="auth-input-wrap">
          <input
            id="login-account"
            className="auth-input"
            type="text"
            inputMode="email"
            autoComplete="username"
            placeholder="邮箱或手机号"
            value={account}
            aria-invalid={!!fieldErr.account}
            onChange={(e) => {
              setAccount(e.target.value);
              if (fieldErr.account) setFieldErr({ ...fieldErr, account: undefined });
            }}
          />
        </div>
        {fieldErr.account && <div className="auth-msg err">{fieldErr.account}</div>}
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="login-password">密码</label>
        <div className="auth-input-wrap">
          <input
            id="login-password"
            className="auth-input"
            style={{ paddingRight: 56 }}
            type={showPw ? "text" : "password"}
            autoComplete="current-password"
            placeholder="请输入密码"
            value={password}
            aria-invalid={!!fieldErr.password}
            onChange={(e) => {
              setPassword(e.target.value);
              if (fieldErr.password) setFieldErr({ ...fieldErr, password: undefined });
            }}
          />
          <button
            type="button"
            className="auth-eye"
            onClick={() => setShowPw((v) => !v)}
            aria-label={showPw ? "隐藏密码" : "显示密码"}
          >
            {showPw ? "隐藏" : "显示"}
          </button>
        </div>
        {fieldErr.password && <div className="auth-msg err">{fieldErr.password}</div>}
      </div>

      <div className="auth-row">
        <label className="auth-check">
          <input
            type="checkbox"
            checked={remember}
            onChange={(e) => setRemember(e.target.checked)}
          />
          <span>记住我</span>
        </label>
        <button type="button" className="auth-link" onClick={onNeedReset}>
          忘记密码？
        </button>
      </div>

      <button className="auth-submit" type="submit" disabled={submitting}>
        {submitting && <span className="auth-spinner" />}
        {submitting ? "登录中…" : "登录"}
      </button>

      <div className="auth-divider">或</div>

      <button
        className="auth-submit ghost"
        type="button"
        onClick={asGuest}
        disabled={guestLoading}
      >
        {guestLoading ? "正在进入…" : "游客登录"}
      </button>
      <div className="auth-msg" style={{ justifyContent: "center" }}>
        游客数据仅保留 24 小时，退出即清除
      </div>

      <div className="auth-alt" style={{ marginTop: 4 }}>
        还没有账号？
        <button type="button" onClick={onNeedRegister}>去注册</button>
      </div>
    </form>
  );
}

/* ============================== 注册 ============================== */

function RegisterForm({
  account, setAccount, channels, next, go, keepGuest, onNeedLogin,
}: {
  account: string;
  setAccount: (v: string) => void;
  channels: Channels;
  next: string;
  go: (t: string) => void;
  keepGuest: boolean;
  onNeedLogin: () => void;
}) {
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [role, setRole] = useState<string>("student");
  const [displayName, setDisplayName] = useState("");
  const [agreed, setAgreed] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [sending, setSending] = useState(false);
  const [codeMsg, setCodeMsg] = useState("");
  const [codeErr, setCodeErr] = useState("");
  const [err, setErr] = useState("");
  const [fieldErr, setFieldErr] = useState<{ account?: string; code?: string; password?: string; confirm?: string; agree?: string }>({});

  // 倒计时与找回密码共用同一个实现，卸载时自动清理 interval
  const { left: countdown, start: startCountdown } = useCountdown();

  // 查重的「最后一次输入」标记：失焦查重是异步的，用户改完账号再回来时，

  const type = detectAccountType(account);

  // 这里曾有「失焦调 /api/auth/check-account 查重」，随接口一起删除：
  // 那是个免鉴权、无限流的账号枚举口子（输入任意邮箱即可判断是否注册）。
  // 现在已注册的邮箱点「获取验证码」会收到一封「该邮箱已注册」的提示信，
  // 只有邮箱主人看得到，界面上一律显示「若未注册，验证码已发送」。
  const pw = useMemo(() => strength(password), [password]);
  const pwCheck = useMemo(() => validatePassword(password), [password]);

  // 手机号通道没开通时，明确告诉用户为什么不能填手机号
  const smsBlocked = type === "phone" && !channels.sms;
  const channelLabel = type === "phone" ? "短信" : "邮箱";

  async function sendCode() {
    if (sending || countdown > 0) return;
    setCodeErr("");
    setCodeMsg("");
    if (type === "unknown") {
      setCodeErr("请先填写正确的邮箱或手机号");
      return;
    }
    if (smsBlocked) {
      setCodeErr("短信通道未开通，请使用邮箱注册");
      return;
    }
    setSending(true);
    try {
      const r = await apiJson<{ ok: boolean; channel: string; cooldown: number }>(
        "/api/auth/verify/send",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ account: account.trim(), purpose: "register" }),
        },
      );
      startCountdown(r.cooldown || COUNTDOWN_SECONDS);
      setCodeMsg(
        `验证码已发送到${r.channel === "phone" ? "手机" : "邮箱"}，5 分钟内有效`,
      );
    } catch (e) {
      setCodeErr(errorMessage(e));
    } finally {
      setSending(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (submitting) return;
    const fe: typeof fieldErr = {};
    if (!account.trim()) fe.account = "请输入邮箱或手机号";
    if (!code.trim()) fe.code = "请先完成验证码";
    if (!pwCheck.ok) fe.password = pwCheck.reason;
    if (password !== confirm) fe.confirm = "两次输入的密码不一致";
    if (!agreed) fe.agree = "请先阅读并同意服务条款";
    setFieldErr(fe);
    setErr("");
    if (Object.keys(fe).length) return;

    setSubmitting(true);
    try {
      await apiJson("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account: account.trim(),
          code: code.trim(),
          password,
          role,
          display_name: displayName.trim(),
          phone: type === "phone" ? account.trim() : null,
        }),
      });
      // 后端注册即种会话，直接进站，不回登录页
      go(next);
    } catch (e) {
      const msg = errorMessage(e);
      setErr(msg);
      if (msg.includes("已注册")) {
        setFieldErr({ account: "该账号已注册，请直接登录" });
      }
      setSubmitting(false);
    }
  }

  const codeDisabled = !code.trim();
  const canSubmit = !submitting && !codeDisabled && pwCheck.ok && password === confirm;

  return (
    <form className="auth-form" onSubmit={submit} noValidate>
      {/* 本地开发常常没配 SMTP。与其让用户填完表单才收到 503，
          不如一进来就说清楚——这条只在两个通道都没配时出现。 */}
      {!channels.email && !channels.sms && (
        <div className="auth-banner info">
          当前环境未配置邮件 / 短信服务，暂时无法获取验证码。
        </div>
      )}
      {keepGuest && (
        <div className="auth-banner info">
          检测到游客数据：注册完成后这些文献会自动转到新账号。
        </div>
      )}
      {err && <div className="auth-banner" role="alert">{err}</div>}

      <div className="auth-field">
        <label className="auth-label" htmlFor="reg-account">
          账号
          <span className="hint">
            {channels.sms ? "邮箱或手机号" : "仅支持邮箱"}
          </span>
        </label>
        <div className="auth-input-wrap">
          <input
            id="reg-account"
            className="auth-input"
            type="text"
            inputMode="email"
            autoComplete="username"
            placeholder={channels.sms ? "you@example.com 或 手机号" : "you@example.com"}
            value={account}
            aria-invalid={!!fieldErr.account}
            onChange={(e) => {
              setAccount(e.target.value);
              setCodeMsg("");
              setCodeErr("");
              if (fieldErr.account) setFieldErr({ ...fieldErr, account: undefined });
            }}
          />
        </div>
        {smsBlocked && (
          <div className="auth-msg warn">短信通道未开通，请改用邮箱注册</div>
        )}
        {fieldErr.account && <div className="auth-msg err">{fieldErr.account}</div>}
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="reg-code">
          验证码
          <span className="hint">{channelLabel}</span>
        </label>
        <div className="auth-input-wrap">
          <input
            id="reg-code"
            className="auth-input"
            style={{ paddingRight: 118, letterSpacing: "0.16em" }}
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            placeholder="6 位数字"
            value={code}
            aria-invalid={!!fieldErr.code}
            onChange={(e) => {
              setCode(e.target.value.replace(/\D/g, "").slice(0, 6));
              if (fieldErr.code) setFieldErr({ ...fieldErr, code: undefined });
            }}
          />
          <button
            type="button"
            className="auth-inline-btn"
            onClick={sendCode}
            disabled={sending || countdown > 0 || smsBlocked}
          >
            {sending ? "发送中…" : countdown > 0 ? `${countdown}s 后重发` : "获取验证码"}
          </button>
        </div>
        {codeErr && <div className="auth-msg err">{codeErr}</div>}
        {!codeErr && codeMsg && <div className="auth-msg ok">{codeMsg}</div>}
        {fieldErr.code && <div className="auth-msg err">{fieldErr.code}</div>}
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="reg-password">
          密码
          <span className="hint">8-32 位，字母 / 数字 / 符号 至少两类</span>
        </label>
        <div className="auth-input-wrap">
          <input
            id="reg-password"
            className="auth-input"
            style={{ paddingRight: 56 }}
            type={showPw ? "text" : "password"}
            autoComplete="new-password"
            placeholder="设置登录密码"
            value={password}
            aria-invalid={!!fieldErr.password}
            onChange={(e) => {
              setPassword(e.target.value);
              if (fieldErr.password) setFieldErr({ ...fieldErr, password: undefined });
            }}
          />
          <button
            type="button"
            className="auth-eye"
            onClick={() => setShowPw((v) => !v)}
            aria-label={showPw ? "隐藏密码" : "显示密码"}
          >
            {showPw ? "隐藏" : "显示"}
          </button>
        </div>

        <div className="auth-strength" aria-live="polite">
          <span className={`dot ${pw.letters ? "on" : ""}`} title="字母" />
          <span className={`dot ${pw.digits ? "on" : ""}`} title="数字" />
          <span className={`dot ${pw.symbols ? "on" : ""}`} title="符号" />
          <span className="auth-strength-text">
            {password
              ? pw.classes >= 2
                ? pwCheck.ok
                  ? "可以提交"
                  : pwCheck.reason
                : "还差一类字符"
              : "字母 / 数字 / 符号，亮两个即可"}
          </span>
        </div>
        {fieldErr.password && <div className="auth-msg err">{fieldErr.password}</div>}
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="reg-confirm">确认密码</label>
        <div className="auth-input-wrap">
          <input
            id="reg-confirm"
            className="auth-input"
            type={showPw ? "text" : "password"}
            autoComplete="new-password"
            placeholder="再输入一次"
            value={confirm}
            aria-invalid={!!fieldErr.confirm}
            onChange={(e) => {
              setConfirm(e.target.value);
              if (fieldErr.confirm) setFieldErr({ ...fieldErr, confirm: undefined });
            }}
          />
        </div>
        {confirm && confirm !== password && (
          <div className="auth-msg err">两次输入的密码不一致</div>
        )}
        {fieldErr.confirm && <div className="auth-msg err">{fieldErr.confirm}</div>}
      </div>

      <div className="auth-field">
        <span className="auth-label">身份<span className="hint">用于界面措辞，不影响权限</span></span>
        <div className="auth-roles" role="radiogroup" aria-label="身份">
          {ROLE_OPTIONS.map((r) => (
            <button
              key={r.value}
              type="button"
              role="radio"
              aria-checked={role === r.value}
              data-active={role === r.value}
              onClick={() => setRole(r.value)}
            >
              {r.label}
            </button>
          ))}
        </div>
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="reg-name">
          昵称<span className="hint">可选</span>
        </label>
        <div className="auth-input-wrap">
          <input
            id="reg-name"
            className="auth-input"
            type="text"
            autoComplete="nickname"
            placeholder="怎么称呼你"
            maxLength={24}
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
          />
        </div>
      </div>

      <div className="auth-field">
        <label className="auth-check">
          <input
            type="checkbox"
            checked={agreed}
            onChange={(e) => {
              setAgreed(e.target.checked);
              if (fieldErr.agree) setFieldErr({ ...fieldErr, agree: undefined });
            }}
          />
          <span>我已阅读并同意服务条款与隐私说明</span>
        </label>
        {fieldErr.agree && <div className="auth-msg err">{fieldErr.agree}</div>}
      </div>

      <button className="auth-submit" type="submit" disabled={!canSubmit}>
        {submitting && <span className="auth-spinner" />}
        {submitting ? "正在创建…" : "注册并登录"}
      </button>
      {codeDisabled && (
        <div className="auth-msg" style={{ justifyContent: "center" }}>
          请先完成验证码
        </div>
      )}

      <div className="auth-alt">
        已经有账号了？
        <button type="button" onClick={onNeedLogin}>直接登录</button>
      </div>
    </form>
  );
}

/* ============================ 找回密码 ============================ */

/**
 * 验证码 → 新密码。后端 `/api/auth/reset/send` 对「邮箱未注册」也返回 200
 * 但不发信（防枚举），所以文案只能写「若该邮箱已注册」——不能承诺一定送达，
 * 也不能提示「账号不存在」，否则这个接口就成了账号探测器。
 */
function ResetForm({
  account, setAccount, channels, onDone, onBack,
}: {
  account: string;
  setAccount: (v: string) => void;
  channels: Channels;
  onDone: () => void;
  onBack: () => void;
}) {
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPw, setShowPw] = useState(false);

  const [sending, setSending] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [codeMsg, setCodeMsg] = useState("");
  const [codeErr, setCodeErr] = useState("");
  const [err, setErr] = useState("");
  const [fieldErr, setFieldErr] = useState<{
    account?: string; code?: string; password?: string; confirm?: string;
  }>({});

  const { left: countdown, start: startCountdown } = useCountdown();

  const type = detectAccountType(account);
  const pw = useMemo(() => strength(password), [password]);
  const pwCheck = useMemo(() => validatePassword(password), [password]);
  const smsBlocked = type === "phone" && !channels.sms;

  async function sendCode() {
    if (sending || countdown > 0) return;
    setCodeErr("");
    setCodeMsg("");
    if (type !== "email") {
      setCodeErr(
        type === "phone"
          ? "短信通道未开通，请用注册邮箱找回"
          : "请先填写注册时使用的邮箱",
      );
      return;
    }
    setSending(true);
    try {
      const r = await apiJson<{ ok: boolean; cooldown: number }>(
        "/api/auth/reset/send",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ account: account.trim(), purpose: "reset" }),
        },
      );
      startCountdown(r.cooldown || COUNTDOWN_SECONDS);
      setCodeMsg("若该邮箱已注册，验证码已发送，5 分钟内有效（请检查垃圾邮件）");
    } catch (e) {
      setCodeErr(errorMessage(e));
    } finally {
      setSending(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (submitting) return;
    const fe: typeof fieldErr = {};
    if (!account.trim()) fe.account = "请输入注册邮箱";
    else if (type !== "email") fe.account = "请填写注册时使用的邮箱";
    if (!code.trim()) fe.code = "请填写验证码";
    if (!pwCheck.ok) fe.password = pwCheck.reason;
    if (password !== confirm) fe.confirm = "两次输入的密码不一致";
    setFieldErr(fe);
    setErr("");
    if (Object.keys(fe).length) return;

    setSubmitting(true);
    try {
      await apiJson("/api/auth/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account: account.trim(),
          code: code.trim(),
          new_password: password,
        }),
      });
      onDone();
    } catch (e) {
      const msg = errorMessage(e);
      // 404 只会在「码已验证通过但账号不存在」这种极端情况下出现；
      // 正常流程里未注册的邮箱根本收不到码
      if (msg.includes("不存在")) setFieldErr({ account: "该邮箱尚未注册" });
      else if (msg.includes("验证码")) setFieldErr({ code: msg });
      else setErr(msg);
      setSubmitting(false);
    }
  }

  const canSubmit =
    !submitting && !!code.trim() && pwCheck.ok && password === confirm;

  return (
    <form className="auth-form" onSubmit={submit} noValidate>
      {!channels.email && (
        <div className="auth-banner info">
          当前环境未配置邮件服务，暂时无法通过邮箱找回密码。
        </div>
      )}
      {err && <div className="auth-banner" role="alert">{err}</div>}

      <div className="auth-field">
        <label className="auth-label" htmlFor="reset-account">
          注册邮箱
        </label>
        <div className="auth-input-wrap">
          <input
            id="reset-account"
            className="auth-input"
            type="email"
            inputMode="email"
            autoComplete="username"
            placeholder="you@example.com"
            value={account}
            aria-invalid={!!fieldErr.account}
            onChange={(e) => {
              setAccount(e.target.value);
              setCodeMsg("");
              setCodeErr("");
              if (fieldErr.account) setFieldErr({ ...fieldErr, account: undefined });
            }}
          />
        </div>
        {smsBlocked && <div className="auth-msg warn">请填写邮箱，不支持手机号找回</div>}
        {fieldErr.account && <div className="auth-msg err">{fieldErr.account}</div>}
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="reset-code">
          验证码
          <span className="hint">邮箱</span>
        </label>
        <div className="auth-input-wrap">
          <input
            id="reset-code"
            className="auth-input"
            style={{ paddingRight: 118, letterSpacing: "0.16em" }}
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            placeholder="6 位数字"
            value={code}
            aria-invalid={!!fieldErr.code}
            onChange={(e) => {
              setCode(e.target.value.replace(/\D/g, "").slice(0, 6));
              if (fieldErr.code) setFieldErr({ ...fieldErr, code: undefined });
            }}
          />
          <button
            type="button"
            className="auth-inline-btn"
            onClick={sendCode}
            disabled={sending || countdown > 0}
          >
            {sending ? "发送中…" : countdown > 0 ? `${countdown}s 后重发` : "获取验证码"}
          </button>
        </div>
        {codeErr && <div className="auth-msg err">{codeErr}</div>}
        {!codeErr && codeMsg && <div className="auth-msg ok">{codeMsg}</div>}
        {fieldErr.code && <div className="auth-msg err">{fieldErr.code}</div>}
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="reset-password">
          新密码
          <span className="hint">8-32 位，字母 / 数字 / 符号 至少两类</span>
        </label>
        <div className="auth-input-wrap">
          <input
            id="reset-password"
            className="auth-input"
            style={{ paddingRight: 56 }}
            type={showPw ? "text" : "password"}
            autoComplete="new-password"
            placeholder="设置新的登录密码"
            value={password}
            aria-invalid={!!fieldErr.password}
            onChange={(e) => {
              setPassword(e.target.value);
              if (fieldErr.password) setFieldErr({ ...fieldErr, password: undefined });
            }}
          />
          <button
            type="button"
            className="auth-eye"
            onClick={() => setShowPw((v) => !v)}
            aria-label={showPw ? "隐藏密码" : "显示密码"}
          >
            {showPw ? "隐藏" : "显示"}
          </button>
        </div>
        <div className="auth-strength" aria-live="polite">
          <span className={`dot ${pw.letters ? "on" : ""}`} title="字母" />
          <span className={`dot ${pw.digits ? "on" : ""}`} title="数字" />
          <span className={`dot ${pw.symbols ? "on" : ""}`} title="符号" />
          <span className="auth-strength-text">
            {password
              ? pw.classes >= 2
                ? pwCheck.ok
                  ? "可以提交"
                  : pwCheck.reason
                : "还差一类字符"
              : "字母 / 数字 / 符号，亮两个即可"}
          </span>
        </div>
        {fieldErr.password && <div className="auth-msg err">{fieldErr.password}</div>}
      </div>

      <div className="auth-field">
        <label className="auth-label" htmlFor="reset-confirm">确认新密码</label>
        <div className="auth-input-wrap">
          <input
            id="reset-confirm"
            className="auth-input"
            type={showPw ? "text" : "password"}
            autoComplete="new-password"
            placeholder="再输入一次"
            value={confirm}
            aria-invalid={!!fieldErr.confirm}
            onChange={(e) => {
              setConfirm(e.target.value);
              if (fieldErr.confirm) setFieldErr({ ...fieldErr, confirm: undefined });
            }}
          />
        </div>
        {confirm && confirm !== password && (
          <div className="auth-msg err">两次输入的密码不一致</div>
        )}
        {fieldErr.confirm && <div className="auth-msg err">{fieldErr.confirm}</div>}
      </div>

      <button className="auth-submit" type="submit" disabled={!canSubmit}>
        {submitting && <span className="auth-spinner" />}
        {submitting ? "正在重置…" : "重置密码"}
      </button>
      <div className="auth-alt">
        想起密码了？
        <button type="button" onClick={onBack}>返回登录</button>
      </div>
    </form>
  );
}
