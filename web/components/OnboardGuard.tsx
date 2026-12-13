"use client";
/**
 * 资料完善守卫。
 *
 * 扫码登录的账号建出来时 `onboarded=false`。扫码回调本身会把人送到
 * `/onboard`，但只要用户从别处（书签、浏览器前进、直接敲地址）进站，
 * 就会绕开那一次重定向——所以需要在布局层再拦一道。
 *
 * 分工要清楚：
 * - **这一层只管体验**：把人送到资料页，不让他在问答页点出一个 428。
 * - **真正的强制在服务端**：`deps.require_onboarded` 对问答 / 上传 /
 *   代码执行返回 428。前端守卫拦不住脚本，服务端拦得住。
 *
 * 不拦的路径：登录页、扫码确认页、资料页本身。少了这三条豁免会出现
 * 「资料页要求你先填资料」的死循环。
 */
import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { loadMe } from "../lib/me";

const SKIP = ["/login", "/onboard", "/o/"];

export default function OnboardGuard() {
  const pathname = usePathname();

  useEffect(() => {
    if (!pathname) return;
    if (SKIP.some((p) => pathname === p || pathname.startsWith(p))) return;

    let alive = true;
    loadMe().then((d) => {
      if (!alive || !d?.user) return;
      if (d.user.onboarded === false) {
        // 读 window.location 而不是 useSearchParams：后者在根布局里会把
        // 整个页面拖进 Suspense 边界，Next 会在构建期直接报错。
        const here = pathname + window.location.search;
        const target = here.startsWith("/") ? here : "/";
        window.location.replace(`/onboard?next=${encodeURIComponent(target)}`);
      }
    });
    return () => {
      alive = false;
    };
  }, [pathname]);

  return null;
}
