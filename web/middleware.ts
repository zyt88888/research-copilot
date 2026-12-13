/**
 * 路由守卫：没有会话 cookie 就重定向到 /login?next=。
 *
 * 这里**只判断 cookie 是否存在**，不验签、不查库、不判断过期：
 * - middleware 跑在 Edge runtime，拿不到数据库，也没必要为每个静态请求查一次；
 * - cookie 存在但已过期/被伪造时，页面能打开，但第一个接口请求会拿到 401，
 *   由 `lib/http.ts` 统一跳登录——真正的权限判定始终在后端（`deps.get_current_user`）。
 *
 * 所以这一层的价值只是「省一次白屏 + 一次 401 往返」，不是安全边界。
 * 把它当安全边界是常见误解：删掉 middleware，数据一样不会泄漏。
 */
import { NextResponse, type NextRequest } from "next/server";

// 与 backend/app/settings.py 的 SESSION_COOKIE 保持一致
const SESSION_COOKIE = "rc_session";

// `/o` 是手机端扫码确认页：扫码的人此刻**必然没有会话**（他那台手机还没登录），
// 拦掉等于把扫码流程掐死在第一个页面。票据本身有 id + 180 秒有效期 +
// 一次性消费，页面能打开不代表能确认成功。
// 前缀匹配用的是 `p` 或 `p/`，所以 "/o" 不会误放行 "/onboard"。
const PUBLIC_PREFIXES = ["/login", "/o"];

export function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl;

  if (PUBLIC_PREFIXES.some((p) => pathname === p || pathname.startsWith(`${p}/`))) {
    return NextResponse.next();
  }

  if (req.cookies.get(SESSION_COOKIE)?.value) {
    return NextResponse.next();
  }

  const url = req.nextUrl.clone();
  url.pathname = "/login";
  // 带上原始路径（含 query），登录后能回到用户本来想去的页面
  url.search = `?next=${encodeURIComponent(pathname + search)}`;
  return NextResponse.redirect(url);
}

export const config = {
  /**
   * 排除三类：
   * - `api`：接口自己返回 401，交给 `lib/http.ts` 处理。若这里拦掉，
   *   fetch 会拿到一个 307 到 /login 的 HTML，`r.json()` 直接炸，
   *   错误信息变成「Unexpected token '<'」这种完全看不懂的东西。
   * - `_next/*`、静态资源：拦了会让样式和脚本 404。
   * - 带扩展名的文件：同上（截图、字体、health.js）。
   */
  matcher: ["/((?!api|_next/static|_next/image|favicon.ico|.*\\.[a-zA-Z0-9]+$).*)"],
};
