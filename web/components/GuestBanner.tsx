"use client";
/**
 * 游客提示条：登录后常驻在顶栏下方。
 *
 * 文案来自后端（`/api/auth/me` 的 `notice`），前端不硬编码保留时长——
 * 改 `GUEST_TTL_HOURS` 时不该还要去改一遍前端文案。
 *
 * 为什么不在登录时把 notice 存进 state 就完事：游客一刷新页面，登录响应
 * 早没了，提示条会凭空消失，用户还以为自己是正式账号。所以每次挂载都读 /me。
 *
 * 「注册保留数据」这条路径现在是真迁移：注册请求带着游客会话，后端
 * `purge.transfer_user` 把 papers/chunks/files 整体改名到新账号（见 api/auth.py）。
 * 所以这里敢写「会转过去」；如果哪天后端回退了，必须同时把这句话改掉——
 * 按钮写着「保留」却悄悄丢数据，比不提供这个按钮更糟。
 */
import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { apiJson, isAnonymousPath } from "../lib/http";

export default function GuestBanner() {
  const pathname = usePathname();
  const [notice, setNotice] = useState("");
  const [total, setTotal] = useState(0);

  useEffect(() => {
    if (isAnonymousPath(pathname)) return;
    let alive = true;
    apiJson<{ notice?: string }>("/api/auth/me")
      .then((d) => { if (alive) setNotice(d.notice || ""); })
      .catch(() => { /* 未登录/401 由 lib/http 统一处理，这里静默 */ });
    apiJson<{ total: number }>("/api/papers?limit=1")
      .then((d) => { if (alive) setTotal(d.total || 0); })
      .catch(() => { /* 拿不到数量就只说「会转过去」，不影响提示条本身 */ });
    return () => { alive = false; };
  }, [pathname]);

  if (!notice) return null;

  return (
    <div className="guest-banner" role="status">
      <span className="guest-banner-dot" aria-hidden="true" />
      <span>{notice}</span>
      <Link href="/login?mode=register&keep=1" className="guest-banner-cta">
        {total > 0 ? `注册并保留 ${total} 篇` : "注册正式账号"}
      </Link>
      <span className="guest-banner-note">
        {total > 0 ? "注册后这些文献会转到新账号" : "注册后可长期保存数据"}
      </span>
    </div>
  );
}
