"use client";
/**
 * 账号设置：改昵称 / 身份 / 密码。
 *
 * 身份只影响界面措辞，不影响任何数据权限（提示词 4.5）——页面上也这么写，
 * 免得用户以为「改成教师能多看点东西」。
 */
import { useEffect, useRef, useState } from "react";
import { apiJson, errorMessage } from "../../lib/http";
import { ROLE_OPTIONS, validatePassword } from "../../lib/password";

type User = {
  id: string;
  account: string;
  display_name?: string | null;
  role?: string;
  role_label?: string;
  is_guest?: boolean | number;
  // 扫码建出来的账号存的是不可用哨兵，前端据此把「修改密码」换成「设置密码」
  has_password?: boolean;
  institution?: string;
  department?: string;
  research_field?: string;
  avatar?: string;
};

type Identity = {
  provider: string;
  label: string;
  nickname: string;
  avatar: string;
  created_at?: string;
  last_login_at?: string;
};

type Msg = { ok: boolean; text: string } | null;

export default function SettingsPage() {
  const [user, setUser] = useState<User | null>(null);
  const [name, setName] = useState("");
  const [role, setRole] = useState("other");
  const [inst, setInst] = useState("");
  const [dept, setDept] = useState("");
  const [field, setField] = useState("");
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileMsg, setProfileMsg] = useState<Msg>(null);

  const [oldPw, setOldPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [savingPw, setSavingPw] = useState(false);
  const [pwMsg, setPwMsg] = useState<Msg>(null);

  const [identities, setIdentities] = useState<Identity[]>([]);
  const [unbinding, setUnbinding] = useState("");
  const [idMsg, setIdMsg] = useState<Msg>(null);
  const meLoaded = useRef(false);

  useEffect(() => {
    // 只认第一份 /me 响应。React StrictMode（dev）会把 effect 跑两遍，
    // 两份请求都在飞；慢的那份回来时用户可能已经改了输入框，
    // 再 setInst/setDept 会把用户填的内容悄悄冲掉——表现为「保存的是旧资料」。
    // 必须用 ref 而不是闭包变量：两次 effect 各有独立闭包，互相看不见。
    if (meLoaded.current) return;
    meLoaded.current = true;
    apiJson<{ user: User }>("/api/auth/me")
      .then((d) => {
        setUser(d.user);
        setName(d.user.display_name || "");
        setRole(d.user.role || "other");
        setInst(d.user.institution || "");
        setDept(d.user.department || "");
        setField(d.user.research_field || "");
      })
      .catch(() => { /* 401 由 lib/http 统一跳登录 */ });
    loadIdentities();
  }, []);

  function loadIdentities() {
    apiJson<{ identities: Identity[] }>("/api/auth/identities")
      .then((d) => setIdentities(d.identities || []))
      .catch(() => { /* 未登录由 lib/http 统一处理；这里静默即可 */ });
  }

  const isGuest = Boolean(Number(user?.is_guest ?? 0));
  const hasPassword = user?.has_password !== false;
  // 没有密码又只剩一条绑定时不能解：解完这个账号再无登录方式（服务端也拒 409）
  const lastOnly = !hasPassword && identities.length <= 1;

  async function saveProfile(e: React.FormEvent) {
    e.preventDefault();
    if (savingProfile) return;
    setSavingProfile(true);
    setProfileMsg(null);
    try {
      const d = await apiJson<{ user: User }>("/api/auth/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          display_name: name.trim(),
          role,
          institution: inst.trim(),
          department: dept.trim(),
          research_field: field.trim(),
        }),
      });
      setUser(d.user);
      // 顶栏的昵称/徽标要跟着变，否则用户会以为没保存成功
      window.dispatchEvent(new Event("rc:profile-updated"));
      setProfileMsg({ ok: true, text: "已保存" });
    } catch (e) {
      setProfileMsg({ ok: false, text: errorMessage(e) });
    } finally {
      setSavingProfile(false);
    }
  }

  async function changePassword(e: React.FormEvent) {
    e.preventDefault();
    if (savingPw) return;
    setPwMsg(null);

    const v = validatePassword(newPw);
    if (!v.ok) {
      setPwMsg({ ok: false, text: v.reason });
      return;
    }
    if (newPw !== confirmPw) {
      setPwMsg({ ok: false, text: "两次输入的新密码不一致" });
      return;
    }

    setSavingPw(true);
    try {
      const d = await apiJson<{ ok: boolean; was_set: boolean }>("/api/auth/password", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_password: hasPassword ? oldPw : "", new_password: newPw }),
      });
      setOldPw(""); setNewPw(""); setConfirmPw("");
      if (d.was_set) {
        // 设完密码才轮到「解绑唯一的第三方账号」——按钮状态跟着变
        setUser((u) => (u ? { ...u, has_password: true } : u));
        setPwMsg({ ok: true, text: "已设置登录密码，之后可以用上方账号 + 这个密码登录" });
      } else {
        setPwMsg({ ok: true, text: "密码已修改，其它设备上的登录已退出" });
      }
    } catch (e) {
      setPwMsg({ ok: false, text: errorMessage(e) });
    } finally {
      setSavingPw(false);
    }
  }

  async function unbind(provider: string, label: string) {
    if (unbinding) return;
    if (!window.confirm(`解绑${label}后就不能再用它登录这个账号了（账号本身不会删除）。确定解绑？`)) {
      return;
    }
    setUnbinding(provider);
    setIdMsg(null);
    try {
      await apiJson(`/api/auth/identities/${provider}`, { method: "DELETE" });
      setIdentities((list) => list.filter((i) => i.provider !== provider));
      setIdMsg({ ok: true, text: `已解绑${label}` });
    } catch (e) {
      setIdMsg({ ok: false, text: errorMessage(e) });
    } finally {
      setUnbinding("");
    }
  }

  // 资料没回来就先不渲染表单。
  //
  // 之前是「先渲染空表单、/me 回来再填值」，看着快，但网络一慢就会出事：
  // 用户手快在回包前敲完学校，回包一到 `setInst("")` 把刚打的字抹掉，
  // 点保存提交的是空值——用户以为改了，其实被清空了。测试里这条是
  // 「PATCH 的 institution 为空」暴露出来的。
  if (!user) {
    return (
      <div style={{ maxWidth: 720 }}>
        <h1 style={{ fontSize: 22, margin: "4px 0 6px" }}>账号设置</h1>
        <p style={{ color: "var(--ink-3)", fontSize: 13 }}>加载中…</p>
      </div>
    );
  }

  return (
    <div style={{ maxWidth: 720 }}>
      <h1 style={{ fontSize: 22, margin: "4px 0 6px" }}>账号设置</h1>
      <p style={{ color: "var(--ink-3)", fontSize: 13, margin: "0 0 20px" }}>
        {user.account}
      </p>

      <form className="card" onSubmit={saveProfile}>
        <h2 style={{ fontSize: 15, margin: "0 0 16px" }}>基本资料</h2>

        <div style={{ marginBottom: 16 }}>
          <label htmlFor="set-name" className="form-label">昵称</label>
          <input
            id="set-name"
            value={name}
            maxLength={40}
            onChange={(e) => setName(e.target.value)}
            placeholder="怎么称呼你"
            className="form-input"
          />
        </div>

        <div style={{ marginBottom: 18 }}>
          <span className="form-label">
            身份
            <span className="form-hint">只影响界面措辞，不影响数据权限</span>
          </span>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {ROLE_OPTIONS.map((r) => (
              <button
                key={r.value}
                type="button"
                onClick={() => setRole(r.value)}
                className="role-pill"
                data-active={role === r.value}
              >
                {r.label}
              </button>
            ))}
          </div>
        </div>

        <div style={{ marginBottom: 16 }}>
          <label htmlFor="set-inst" className="form-label">学校 / 机构</label>
          <input
            id="set-inst"
            value={inst}
            maxLength={80}
            onChange={(e) => setInst(e.target.value)}
            placeholder="如：某某大学"
            className="form-input"
          />
        </div>

        <div style={{ marginBottom: 16 }}>
          <label htmlFor="set-dept" className="form-label">院系 / 专业</label>
          <input
            id="set-dept"
            value={dept}
            maxLength={80}
            onChange={(e) => setDept(e.target.value)}
            placeholder="如：计算机科学与技术"
            className="form-input"
          />
        </div>

        <div style={{ marginBottom: 18 }}>
          <label htmlFor="set-field" className="form-label">
            研究方向
            <span className="form-hint">选填</span>
          </label>
          <input
            id="set-field"
            value={field}
            maxLength={120}
            onChange={(e) => setField(e.target.value)}
            placeholder="如：多模态检索、蛋白质结构预测"
            className="form-input"
          />
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <button className="btn" type="submit" disabled={savingProfile}>
            {savingProfile ? "保存中…" : "保存资料"}
          </button>
          {profileMsg && (
            <span style={{ fontSize: 12.5, color: profileMsg.ok ? "var(--ok)" : "var(--err)" }}>
              {profileMsg.text}
            </span>
          )}
        </div>
      </form>

      {isGuest ? (
        <div className="card">
          <h2 style={{ fontSize: 15, margin: "0 0 8px" }}>密码</h2>
          <p style={{ fontSize: 13, color: "var(--ink-2)", margin: 0 }}>
            游客账号没有密码。注册正式账号后即可设置密码，并长期保留文库。
          </p>
        </div>
      ) : (
        <form className="card" onSubmit={changePassword}>
          <h2 style={{ fontSize: 15, margin: "0 0 16px" }}>
            {hasPassword ? "修改密码" : "设置登录密码"}
          </h2>

          {!hasPassword && (
            <p style={{ fontSize: 13, color: "var(--ink-2)", margin: "0 0 14px", lineHeight: 1.75 }}>
              这个账号是通过扫码创建的，还没有可用密码。设置一个之后，
              就能用上方账号 <code>{user?.account}</code> 加密码登录，
              也不怕第三方通道哪天不可用。
            </p>
          )}

          {hasPassword && (
            <div style={{ marginBottom: 14 }}>
              <label htmlFor="set-old" className="form-label">当前密码</label>
              <input
                id="set-old"
                type="password"
                autoComplete="current-password"
                value={oldPw}
                onChange={(e) => setOldPw(e.target.value)}
                className="form-input"
              />
            </div>
          )}

          <div style={{ marginBottom: 14 }}>
            <label htmlFor="set-new" className="form-label">
              新密码
              <span className="form-hint">8-32 位，字母 / 数字 / 符号 至少两类</span>
            </label>
            <input
              id="set-new"
              type="password"
              autoComplete="new-password"
              value={newPw}
              onChange={(e) => setNewPw(e.target.value)}
              className="form-input"
            />
          </div>

          <div style={{ marginBottom: 18 }}>
            <label htmlFor="set-confirm" className="form-label">确认新密码</label>
            <input
              id="set-confirm"
              type="password"
              autoComplete="new-password"
              value={confirmPw}
              onChange={(e) => setConfirmPw(e.target.value)}
              className="form-input"
            />
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <button className="btn" type="submit" disabled={savingPw}>
              {savingPw ? "提交中…" : hasPassword ? "修改密码" : "设置密码"}
            </button>
            {pwMsg && (
              <span style={{ fontSize: 12.5, color: pwMsg.ok ? "var(--ok)" : "var(--err)" }}>
                {pwMsg.text}
              </span>
            )}
          </div>
        </form>
      )}

      <div className="card">
        <h2 style={{ fontSize: 15, margin: "0 0 8px" }}>第三方账号</h2>
        <p style={{ fontSize: 12.5, color: "var(--ink-3)", margin: "0 0 12px" }}>
          扫码登录时绑定的微信 / QQ。解绑只断开这层映射，账号与文库都还在。
        </p>

        {identities.length === 0 ? (
          <p style={{ fontSize: 13, color: "var(--ink-2)", margin: 0 }}>
            还没有绑定任何第三方账号。下次扫码登录时会自动绑定。
          </p>
        ) : (
          <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
            {identities.map((it) => (
              <li
                key={it.provider}
                style={{
                  display: "flex", alignItems: "center", gap: 10,
                  padding: "10px 0", borderTop: "1px solid var(--line)",
                }}
              >
                {/* 厂商头像是外链，CSP 的 img-src 只放行本站数据；与其显示一个
                    裂图，不如按昵称首字画一个圆点，与顶栏头像的处理一致。 */}
                <span className="user-avatar" aria-hidden="true">
                  {(it.nickname || it.label).slice(0, 1)}
                </span>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 13.5 }}>
                    {it.label}
                    {it.nickname && (
                      <span style={{ color: "var(--ink-3)", marginLeft: 8 }}>{it.nickname}</span>
                    )}
                  </div>
                  {it.last_login_at && (
                    <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>
                      最近使用：{it.last_login_at.slice(0, 10)}
                    </div>
                  )}
                </div>
                <button
                  className="btn ghost"
                  type="button"
                  disabled={unbinding === it.provider || lastOnly}
                  title={lastOnly ? "这是唯一的登录方式，请先设置登录密码" : ""}
                  onClick={() => unbind(it.provider, it.label)}
                >
                  {unbinding === it.provider ? "解绑中…" : "解绑"}
                </button>
              </li>
            ))}
          </ul>
        )}

        {lastOnly && identities.length === 1 && (
          <p style={{ fontSize: 12.5, color: "var(--ink-3)", margin: "10px 0 0" }}>
            它现在是这个账号唯一的登录方式，先在上面设置密码才能解绑。
          </p>
        )}
        {idMsg && (
          <p style={{ fontSize: 12.5, margin: "10px 0 0", color: idMsg.ok ? "var(--ok)" : "var(--err)" }}>
            {idMsg.text}
          </p>
        )}
      </div>
    </div>
  );
}
