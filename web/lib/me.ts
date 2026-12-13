/**
 * 当前用户信息的共享读取。
 *
 * 为什么要一个缓存：顶栏（UserMenu）和资料完善守卫（OnboardGuard）都要在
 * 挂载时问一次 `/api/auth/me`，各写一份就是每个页面两次同样的请求；而
 * 这两个组件是并行挂载的，去重靠的不是「先后判断」而是共享同一个 Promise。
 *
 * 只在**同一轮挂载内**有效：`invalidateMe()` 由「改完资料 / 换账号」触发，
 * 其它情况下让它跟着整页刷新自然失效更省心——这类数据没有实时性要求，
 * 缓存过夜反而会让人看到旧昵称。
 */
import { apiJson } from "./http";

export type MeUser = {
  id: string;
  account: string;
  display_name?: string | null;
  role?: string;
  role_label?: string;
  is_guest?: boolean | number;
  onboarded?: boolean;
  institution?: string;
  department?: string;
  research_field?: string;
  avatar?: string;
};

export type MeResponse = { user: MeUser; notice?: string };

let inflight: Promise<MeResponse | null> | null = null;

export function loadMe(): Promise<MeResponse | null> {
  if (!inflight) {
    inflight = apiJson<MeResponse>("/api/auth/me").catch(() => {
      // 401 已经由 lib/http 统一跳登录页；这里吞掉是为了让调用方拿到
      // null 而不是一个未捕获的 rejection（各页面只关心「有没有用户」）。
      inflight = null;
      return null;
    });
  }
  return inflight;
}

export function invalidateMe(): void {
  inflight = null;
}
