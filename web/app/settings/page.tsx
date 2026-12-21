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
  // 无密码账号存的是不可用哨兵，前端据此把「修改密码」换成「设置密码」
  has_password?: boolean;
  institution?: string;
  department?: string;
  research_field?: string;
  avatar?: string;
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

  type AiConfig = {
    llm_enabled: boolean; llm_api_key: boolean; llm_api_key_mask: string;
    llm_base_url: string; llm_model: string;
    embedding_provider: string; embedding_effective: string;
    embedding_api_key: boolean; embedding_base_url: string; embedding_model: string;
  };
  const [ai, setAi] = useState<AiConfig | null>(null);
  const [aiKey, setAiKey] = useState("");
  const [aiKeyConfirm, setAiKeyConfirm] = useState("");
  const [aiBase, setAiBase] = useState("");
  const [aiModel, setAiModel] = useState("");
  const [aiEmbProvider, setAiEmbProvider] = useState("hash");
  const [aiMsg, setAiMsg] = useState<Msg>(null);
  const [savingAi, setSavingAi] = useState(false);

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
    apiJson<AiConfig>("/api/config/ai")
      .then((d) => {
        setAi(d);
        setAiBase(d.llm_base_url || "");
        setAiModel(d.llm_model || "");
        setAiEmbProvider(d.embedding_provider || "hash");
      })
      .catch(() => { /* 配置读取失败不阻断资料页 */ });
  }, []);

  const isGuest = Boolean(Number(user?.is_guest ?? 0));
  const hasPassword = user?.has_password !== false;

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

  async function saveAi(e: React.FormEvent) {
    e.preventDefault();
    if (savingAi) return;
    setSavingAi(true); setAiMsg(null);
    try {
      const payload: Record<string, string> = {
        llm_base_url: aiBase.trim(), llm_model: aiModel.trim(),
        embedding_provider: aiEmbProvider,
      };
      if (aiKey.trim()) payload.llm_api_key = aiKey.trim();
      if (aiKeyConfirm.trim()) payload.llm_api_key_confirm = aiKeyConfirm.trim();
      const d = await apiJson<AiConfig>("/api/config/ai", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      setAi(d); setAiKey(""); setAiKeyConfirm("");
      setAiMsg({ ok: true, text: d.llm_enabled ? "已启用在线模型" : "已保存；未填写密钥时保持离线模式" });
    } catch (err) {
      setAiMsg({ ok: false, text: errorMessage(err) });
    } finally { setSavingAi(false); }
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
        <h1 style={{ fontSize: 22, margin: "4px 0 6px" }}>个人主页</h1>
        <p style={{ color: "var(--ink-3)", fontSize: 13 }}>加载中…</p>
      </div>
    );
  }

  return (
    <div style={{ maxWidth: 720 }}>
      <h1 style={{ fontSize: 22, margin: "4px 0 6px" }}>个人主页</h1>
      <p style={{ color: "var(--ink-3)", fontSize: 13, margin: "0 0 20px" }}>
        {user.account} · 昵称、身份等信息可随时在这里修改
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
              这个账号还没有可用密码。设置一个之后，
              就能用上方账号 <code>{user?.account}</code> 加密码登录。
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

      <form className="card" onSubmit={saveAi} style={{ marginTop: 18 }}>
        <h2 style={{ fontSize: 15, margin: "0 0 10px" }}>AI 能力（可选）</h2>
        <p style={{ color: "var(--ink-3)", fontSize: 12.5, lineHeight: 1.7, margin: "0 0 14px" }}>
          不填密钥也能使用全部功能：Agent 走本地检索 + 抽取式归纳，翻译走离线 NMT，
          检索用零依赖哈希向量。填入任意 OpenAI 兼容网关的密钥后，Agent 规划、问答、
          翻译与语义检索会自动切换为在线模式。密钥只保存在服务端，不会回显。
        </p>
        {ai && (
          <div className="row" style={{ gap: 8, flexWrap: "wrap", marginBottom: 14, fontSize: 12 }}>
            <span className="chip">大模型：{ai.llm_enabled ? "已启用" : "离线"}</span>
            <span className="chip">当前模型：{ai.llm_model || "—"}</span>
            <span className="chip">向量：{ai.embedding_effective}</span>
            {ai.llm_api_key && <span className="chip">密钥：{ai.llm_api_key_mask}</span>}
          </div>
        )}
        <div style={{ marginBottom: 14 }}>
          <label htmlFor="ai-key" className="form-label">API Key <span className="form-hint">留空表示沿用已保存密钥</span></label>
          <input id="ai-key" type="password" autoComplete="off" value={aiKey}
            onChange={(e) => setAiKey(e.target.value)} className="form-input"
            placeholder="sk-…（仅保存在服务端）" />
        </div>
        {ai?.llm_api_key && (
          <div style={{ marginBottom: 14 }}>
            <label htmlFor="ai-key-confirm" className="form-label">当前密钥 <span className="form-hint">已配置过密钥，修改模型或更换密钥需先出示当前密钥</span></label>
            <input id="ai-key-confirm" type="password" autoComplete="off" value={aiKeyConfirm}
              onChange={(e) => setAiKeyConfirm(e.target.value)} className="form-input"
              placeholder="当前生效的 API Key" />
          </div>
        )}
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 14 }}>
          <div>
            <label htmlFor="ai-base" className="form-label">Base URL</label>
            <input id="ai-base" value={aiBase} onChange={(e) => setAiBase(e.target.value)}
              className="form-input" placeholder="https://api.deepseek.com/v1" />
          </div>
          <div>
            <label htmlFor="ai-model" className="form-label">模型名</label>
            <input id="ai-model" value={aiModel} onChange={(e) => setAiModel(e.target.value)}
              className="form-input" placeholder="deepseek-chat" />
          </div>
        </div>
        <div style={{ marginBottom: 14 }}>
          <label htmlFor="ai-emb" className="form-label">Embedding</label>
          <select id="ai-emb" value={aiEmbProvider} onChange={(e) => setAiEmbProvider(e.target.value)}
            className="form-input">
            <option value="hash">哈希向量（零依赖，默认）</option>
            <option value="auto">自动：有密钥则走 API</option>
            <option value="api">API 语义向量</option>
            <option value="local">本地语义模型（需自行安装依赖）</option>
          </select>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <button className="btn" type="submit" disabled={savingAi}>{savingAi ? "保存中…" : "保存 AI 配置"}</button>
          {aiMsg && <span style={{ fontSize: 12.5, color: aiMsg.ok ? "var(--ok)" : "var(--err)" }}>{aiMsg.text}</span>}
        </div>
      </form>

    </div>
  );
}
