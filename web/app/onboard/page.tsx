"use client";
/**
 * 资料完善页 —— 扫码登录后的落地页。
 *
 * 为什么必须有这一步：微信/QQ 的授权只回答「这个微信是谁」，回答不了
 * 「他在哪个学校、什么身份、研究什么」。而这些恰恰是科研工具要用的：
 * 界面措辞（老师 / 同学）、默认分类语境、以后按机构统计都靠它。所以
 * 扫码账号建成时是 `onboarded=false`，问答与上传会被后端拦 428，
 * 直到这里填完。
 *
 * 三条实现细节：
 *
 * 1) **必填只卡三样**：称呼、学校/机构、院系/专业。身份不参与判定——
 *    它的默认值和「用户主动选了其他」无法区分，拿它当门槛会把选了
 *    「其他」的正常人挡在门外。
 * 2) **提交成功后整页跳转**，不用客户端路由。会话 cookie 是在扫码那一步
 *    种下的，整页重载才能让首屏所有并发请求都带上它。
 * 3) **`next` 要校验**。它来自查询串，`//evil.com` 是协议相对 URL，
 *    直接 replace 就是开放重定向。
 */
import { useEffect, useMemo, useState } from "react";
import { apiJson, errorMessage } from "../../lib/http";
import { ROLE_OPTIONS } from "../../lib/password";
import "./onboard.css";

type Me = {
  user: {
    account: string;
    display_name: string;
    role: string;
    institution: string;
    department: string;
    research_field: string;
    onboarded: boolean;
    is_guest: boolean;
  };
};

const PROVIDER_LABEL: Record<string, string> = {
  wechat: "微信",
  qq: "QQ",
  demo: "演示通道",
};

/** 从账号名反推登录来源：`wechat_ab12@wechat.local` → 微信。 */
function loginSource(account: string): string {
  const m = /^(wechat|qq|demo)_[0-9a-f]+@(wechat|qq|demo)\.local$/.exec(account);
  if (m) return PROVIDER_LABEL[m[1]] ?? m[1];
  if (account.endsWith("@guest.local")) return "游客";
  return "账号密码";
}

export default function OnboardPage() {
  const [next, setNext] = useState("/");
  const [account, setAccount] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState("student");
  const [institution, setInstitution] = useState("");
  const [department, setDepartment] = useState("");
  const [field, setField] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const [fieldErr, setFieldErr] = useState<{
    name?: string;
    institution?: string;
    department?: string;
  }>({});

  useEffect(() => {
    const raw = new URLSearchParams(window.location.search).get("next") || "/";
    // 只认站内路径：`//evil.com` 会让浏览器跳到外站
    setNext(raw.startsWith("/") && !raw.startsWith("//") ? raw : "/");

    let alive = true;
    apiJson<Me>("/api/auth/me")
      .then((d) => {
        if (!alive) return;
        const u = d.user;
        // 已经填过的人不该再看到这张表：直接放行，避免「按后退键又被拦」
        if (u.onboarded) {
          window.location.replace(
            raw.startsWith("/") && !raw.startsWith("//") ? raw : "/",
          );
          return;
        }
        setAccount(u.account || "");
        setName(u.display_name || "");
        if (u.role) setRole(u.role);
        setInstitution(u.institution || "");
        setDepartment(u.department || "");
        setField(u.research_field || "");
        setLoading(false);
      })
      .catch((e) => {
        // 401 会由 lib/http 统一跳登录页，这里只兜「其它失败」
        if (!alive) return;
        setErr(errorMessage(e));
        setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  const source = useMemo(() => (account ? loginSource(account) : ""), [account]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (saving) return;
    const fe: typeof fieldErr = {};
    if (!name.trim()) fe.name = "请填写怎么称呼你";
    if (!institution.trim()) fe.institution = "请填写学校或机构";
    if (!department.trim()) fe.department = "请填写院系或专业";
    setFieldErr(fe);
    setErr("");
    if (Object.keys(fe).length) return;

    setSaving(true);
    try {
      await apiJson("/api/auth/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          display_name: name.trim(),
          role,
          institution: institution.trim(),
          department: department.trim(),
          research_field: field.trim(),
        }),
      });
      window.location.replace(next);
    } catch (e) {
      setErr(errorMessage(e));
      setSaving(false);
    }
  }

  return (
    <div className="onboard-shell">
      <div className="onboard-card">
        <div className="onboard-head">
          <div className="onboard-mark">🔬</div>
          <h1>还差一步</h1>
          <p>
            {source ? `已通过${source}确认身份。` : "已登录。"}
            补充下面这些信息，我们就知道该怎么称呼你、按什么语境给你组织文献。
          </p>
        </div>

        {loading ? (
          <div className="onboard-loading">正在读取账号信息…</div>
        ) : (
          <form className="onboard-form" onSubmit={submit} noValidate>
            {err && (
              <div className="auth-banner" role="alert">
                {err}
              </div>
            )}

            <div className="onboard-field">
              <label htmlFor="ob-name">
                怎么称呼你 <b>*</b>
              </label>
              <input
                id="ob-name"
                type="text"
                maxLength={40}
                placeholder="例如：李老师 / 小王"
                value={name}
                aria-invalid={!!fieldErr.name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (fieldErr.name) setFieldErr({ ...fieldErr, name: undefined });
                }}
              />
              {fieldErr.name && <div className="onboard-msg err">{fieldErr.name}</div>}
            </div>

            <div className="onboard-field">
              <span className="onboard-label">
                身份 <b>*</b>
              </span>
              <div className="onboard-roles" role="radiogroup" aria-label="身份">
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
              <div className="onboard-hint">
                只影响界面措辞，不改变任何数据权限。
              </div>
            </div>

            <div className="onboard-row">
              <div className="onboard-field">
                <label htmlFor="ob-inst">
                  学校 / 机构 <b>*</b>
                </label>
                <input
                  id="ob-inst"
                  type="text"
                  maxLength={80}
                  placeholder="例如：某某大学"
                  value={institution}
                  aria-invalid={!!fieldErr.institution}
                  onChange={(e) => {
                    setInstitution(e.target.value);
                    if (fieldErr.institution)
                      setFieldErr({ ...fieldErr, institution: undefined });
                  }}
                />
                {fieldErr.institution && (
                  <div className="onboard-msg err">{fieldErr.institution}</div>
                )}
              </div>

              <div className="onboard-field">
                <label htmlFor="ob-dept">
                  院系 / 专业 <b>*</b>
                </label>
                <input
                  id="ob-dept"
                  type="text"
                  maxLength={80}
                  placeholder="例如：计算机学院"
                  value={department}
                  aria-invalid={!!fieldErr.department}
                  onChange={(e) => {
                    setDepartment(e.target.value);
                    if (fieldErr.department)
                      setFieldErr({ ...fieldErr, department: undefined });
                  }}
                />
                {fieldErr.department && (
                  <div className="onboard-msg err">{fieldErr.department}</div>
                )}
              </div>
            </div>

            <div className="onboard-field">
              <label htmlFor="ob-field">
                研究方向 <span className="onboard-opt">可选</span>
              </label>
              <input
                id="ob-field"
                type="text"
                maxLength={120}
                placeholder="例如：自然语言处理 / 钙钛矿太阳能电池"
                value={field}
                onChange={(e) => setField(e.target.value)}
              />
              <div className="onboard-hint">
                填了之后，分类与推荐会优先按这个方向排序。
              </div>
            </div>

            <button className="onboard-submit" type="submit" disabled={saving}>
              {saving ? "正在保存…" : "保存并进入"}
            </button>
            <div className="onboard-hint" style={{ textAlign: "center" }}>
              这些信息只有你自己能看到，不会出现在任何公开页面。
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
