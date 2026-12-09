"use client";
/**
 * 账号设置：改昵称 / 身份 / 密码。
 *
 * 身份只影响界面措辞，不影响任何数据权限（提示词 4.5）——页面上也这么写，
 * 免得用户以为「改成教师能多看点东西」。
 */
import { useEffect, useState } from "react";
import { apiJson, errorMessage } from "../../lib/http";
import { ROLE_OPTIONS, validatePassword } from "../../lib/password";

type User = {
  id: string;
  account: string;
  display_name?: string | null;
  role?: string;
  role_label?: string;
  is_guest?: boolean | number;
};

type Msg = { ok: boolean; text: string } | null;

export default function SettingsPage() {
  const [user, setUser] = useState<User | null>(null);
  const [name, setName] = useState("");
  const [role, setRole] = useState("other");
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileMsg, setProfileMsg] = useState<Msg>(null);

  const [oldPw, setOldPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [savingPw, setSavingPw] = useState(false);
  const [pwMsg, setPwMsg] = useState<Msg>(null);

  useEffect(() => {
    apiJson<{ user: User }>("/api/auth/me")
      .then((d) => {
        setUser(d.user);
        setName(d.user.display_name || "");
        setRole(d.user.role || "other");
      })
      .catch(() => { /* 401 由 lib/http 统一跳登录 */ });
  }, []);

  const isGuest = Boolean(Number(user?.is_guest ?? 0));

  async function saveProfile(e: React.FormEvent) {
    e.preventDefault();
    if (savingProfile) return;
    setSavingProfile(true);
    setProfileMsg(null);
    try {
      const d = await apiJson<{ user: User }>("/api/auth/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ display_name: name.trim(), role }),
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
      await apiJson("/api/auth/password", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_password: oldPw, new_password: newPw }),
      });
      setOldPw(""); setNewPw(""); setConfirmPw("");
      setPwMsg({ ok: true, text: "密码已修改，其它设备上的登录已退出" });
    } catch (e) {
      setPwMsg({ ok: false, text: errorMessage(e) });
    } finally {
      setSavingPw(false);
    }
  }

  return (
    <div style={{ maxWidth: 720 }}>
      <h1 style={{ fontSize: 22, margin: "4px 0 6px" }}>账号设置</h1>
      <p style={{ color: "var(--ink-3)", fontSize: 13, margin: "0 0 20px" }}>
        {user ? user.account : "加载中…"}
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
          <h2 style={{ fontSize: 15, margin: "0 0 16px" }}>修改密码</h2>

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
              {savingPw ? "提交中…" : "修改密码"}
            </button>
            {pwMsg && (
              <span style={{ fontSize: 12.5, color: pwMsg.ok ? "var(--ok)" : "var(--err)" }}>
                {pwMsg.text}
              </span>
            )}
          </div>
        </form>
      )}
    </div>
  );
}
