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
 * 为什么不做「一键注册保留数据」：那需要把 guest 名下的 papers/chunks 整体
 * 迁移到新账号，属于提示词 4.6 明确标注的加分项。这里只做提示与入口，
 * 并且写明「不会自动迁移」——按钮写着「保留」却悄悄丢数据，比不做更糟。
 */
import { useEffect, useState } from "react";
import Link from "next/link";
import { apiJson } from "../lib/http";

export default function GuestBanner() {
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let alive = true;
    apiJson<{ notice?: string }>("/api/auth/me")
      .then((d) => { if (alive) setNotice(d.notice || ""); })
      .catch(() => { /* 未登录/401 由 lib/http 统一处理，这里静默 */ });
    return () => { alive = false; };
  }, []);

  if (!notice) return null;

  return (
    <div className="guest-banner" role="status">
      <span className="guest-banner-dot" aria-hidden="true" />
      <span>{notice}</span>
      <Link href="/login?mode=register" className="guest-banner-cta">
        注册正式账号
      </Link>
      <span className="guest-banner-note">当前文库不会自动迁移</span>
    </div>
  );
}
