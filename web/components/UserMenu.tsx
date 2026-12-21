"use client";
/**
 * 顶栏用户区：头像（昵称首字）+ 昵称 + 身份徽标 + 下拉菜单。
 *
 * 两个决定值得说明：
 *
 * 1) 未登录时返回 null，不渲染占位。顶栏在登录页被 `:has()` 隐藏，
 *    其它页面有 middleware 兜着，所以这里基本见不到「空头像」的瞬间。
 *
 * 2) 退出用 `location.replace("/login")` 而不是 `router.push`。
 *    各页面有自己的模块级缓存（`app/page.tsx` 的 `coverCache`、`coverPending`），
 *    路由跳转不会清掉它们——上一个账号的封面 URL 会带到下一个账号的页面上。
 *    整页跳转会重建整个 JS 运行时，这是最省事也最不会漏的做法。
 */
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { apiJson, isAnonymousPath } from "../lib/http";
import { invalidateMe, loadMe } from "../lib/me";

type User = {
  id: string;
  account: string;
  display_name?: string | null;
  role?: string;
  role_label?: string;
  is_guest?: boolean | number;
};

export default function UserMenu() {
  const pathname = usePathname();
  const [user, setUser] = useState<User | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // 登录页 / 手机扫码确认页本来就没有会话，请求必然 401。
    // 不发这一下，公开页的控制台就不会留一串看不懂的红字。
    if (isAnonymousPath(pathname)) return;
    let alive = true;
    const load = () => {
      // 与资料完善守卫共用同一个请求：两者是并行挂载的，各发一次就是
      // 每个页面两次 /me。改完资料时先让它失效再取，否则顶栏还是旧昵称。
      loadMe()
        .then((d) => { if (alive && d?.user) setUser(d.user as User); })
        .catch(() => { /* 401 已由 lib/http 统一跳登录 */ });
    };
    load();
    // 设置页改完昵称/身份后发这个事件，顶栏立刻跟着变；
    // 否则要刷新整页才看到新昵称，用户会以为没保存上。
    const onUpdated = () => {
      invalidateMe();
      load();
    };
    window.addEventListener("rc:profile-updated", onUpdated);
    return () => {
      alive = false;
      window.removeEventListener("rc:profile-updated", onUpdated);
    };
  }, [pathname]);

  // 点外部 / Esc 关闭
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  async function logout() {
    if (busy) return;
    setBusy(true);
    try {
      await apiJson("/api/auth/logout", { method: "POST" });
    } catch {
      // 会话本来就已经失效时也会抛，此时照样要清干净本地状态
    }
    try {
      sessionStorage.clear();
      // 阶段 C 之前 track 页用 localStorage 存过身份标识，退出时一并清掉
      localStorage.removeItem("rp_tracking_user");
    } catch { /* 隐私模式下 storage 可能不可写 */ }
    window.location.replace("/login");
  }

  if (!user) return null;

  const name = (user.display_name || user.account || "").trim();
  const initial = name ? Array.from(name)[0].toUpperCase() : "?";
  const isGuest = Boolean(Number(user.is_guest ?? 0));

  return (
    <div className="user-menu" ref={box}>
      <button
        type="button"
        className="user-trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="user-avatar" data-guest={isGuest}>{initial}</span>
        <span className="user-name">{name}</span>
        {isGuest ? (
          <span className="user-role guest">游客</span>
        ) : user.role_label ? (
          <span className="user-role">{user.role_label}</span>
        ) : null}
        <span className="user-caret" aria-hidden="true">▾</span>
      </button>

      {open && (
        <div className="user-pop" role="menu">
          <div className="user-pop-head">
            <div className="user-pop-name">{name}</div>
            <div className="user-pop-account">{user.account}</div>
          </div>
          <Link href="/settings" role="menuitem" onClick={() => setOpen(false)}>
            👤 个人主页
          </Link>
          <button type="button" role="menuitem" onClick={logout} disabled={busy}>
            {busy ? "正在退出…" : "退出登录"}
          </button>
        </div>
      )}
    </div>
  );
}
