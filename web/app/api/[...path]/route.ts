/**
 * 同源代理：把 `/api/*` 原样转发给后端。
 *
 * 为什么需要它（不是「顺手加个代理」，而是登录态能不能存住的前提）：
 *
 * 后端会话 token 只活在 httpOnly cookie 里，属性是 `SameSite=Lax`。浏览器
 * 判定「同站」看的是 registrable domain，不看端口——所以前端在
 * `localhost:3000`、后端在 `127.0.0.1:8000` 时，这是**跨站**请求，Lax 不发送
 * cookie。症状很迷惑：登录接口返回 200，接着 `/api/auth/me` 401，看起来像
 * 「后端没把会话存住」。
 *
 * 改成经本文件转发后，浏览器只看到 `localhost:3000` 这一个源：
 * - `fetch` 同源，cookie 自动带；
 * - `<img src>` / `<a href>`（图片、PDF、导出下载）同样自动带；
 * - `Set-Cookie` 原样透传，浏览器把 cookie 记在 `localhost` 上，不会记到
 *   后端那个 127.0.0.1 的源里去。
 *
 * 为什么不用 next.config.js 的 rewrites：实测它会把 `text/event-stream`
 * 整体缓冲，浏览器要等流结束才一次性拿到——`/api/jobs/{id}/events` 的进度条
 * 和 `/api/chat` 的逐字输出都会卡住（`app/api/agent/run/route.ts` 当初就是
 * 为了绕开这一点才单独写的，现已合并到本文件）。
 *
 * 代价（如实记录，不假装没有）：请求经 Node 中转一次，后端看到的
 * `request.client.host` 统一是 127.0.0.1，按 IP 的限流（验证码每小时 10 条）
 * 在开发环境会把所有本机用户算成同一个。生产应在 nginx 层设置
 * `X-Forwarded-For` 并让后端信任该头，见 README。
 */
import type { NextRequest } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

// 转发目标**每次请求时读**，不要在模块顶层算好常量：
// - 容器内由 compose 注入 `BACKEND_INTERNAL=http://backend:8000`；
// - 本机开发不注入，回环地址兜底；
// - 顶层求值会把 build 期的值固化进产物（尤其 NEXT_PUBLIC_* 会被内联），
//   改环境变量重启也不生效，排查起来极难。
function backendBase(): string {
  const raw = process.env.BACKEND_INTERNAL || "http://127.0.0.1:8000";
  return raw.replace(/\/+$/, "");
}

// 逐跳头：只对单次连接有意义，转发会引发协议错误
const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

function forwardHeaders(src: Headers): Headers {
  const out = new Headers(src);
  out.delete("host");
  for (const h of HOP_BY_HOP) out.delete(h);
  // body 以流的形式转发，长度由 undici 重新决定；带上原值反而可能不匹配
  out.delete("content-length");
  // 不让后端压缩：压缩后的响应到这里还要再解一层，SSE 更不能压
  out.delete("accept-encoding");
  return out;
}

function responseHeaders(src: Headers): Headers {
  const out = new Headers();
  src.forEach((value, key) => {
    const k = key.toLowerCase();
    if (HOP_BY_HOP.has(k)) return;
    // set-cookie 单独处理：forEach 会把多条合并成一条，登录 cookie 就废了
    if (k === "set-cookie") return;
    // 响应体已被 undici 解压，长度和编码都不再对应
    if (k === "content-encoding" || k === "content-length") return;
    out.set(k, value);
  });
  const cookies = (src as Headers & { getSetCookie?: () => string[] }).getSetCookie?.() ?? [];
  for (const c of cookies) out.append("set-cookie", c);
  return out;
}

async function proxy(req: NextRequest, path: string[]): Promise<Response> {
  const base = backendBase();
  const target = `${base}/api/${path.join("/")}${new URL(req.url).search}`;
  const method = req.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method,
      headers: forwardHeaders(req.headers),
      body: hasBody ? req.body : undefined,
      // 流式请求体必须声明 half duplex（Node 18+ 的 undici 要求）
      duplex: "half",
      redirect: "manual",
      cache: "no-store",
    } as RequestInit & { duplex: "half" });
  } catch (e) {
    const reason = e instanceof Error ? e.message : String(e);
    return Response.json(
      { detail: `后端不可达（${base}）：${reason}` },
      { status: 502 },
    );
  }

  const headers = responseHeaders(upstream.headers);
  const ctype = upstream.headers.get("content-type") || "";
  if (ctype.includes("text/event-stream")) {
    // 逐帧到达：不能让任何中间层缓存或缓冲
    headers.set("cache-control", "no-cache, no-transform");
    headers.set("x-accel-buffering", "no");
  }

  const empty = upstream.status === 204 || upstream.status === 304 || method === "HEAD";
  return new Response(empty ? null : upstream.body, {
    status: upstream.status,
    headers,
  });
}

type Ctx = { params: { path: string[] } };

export const GET = (req: NextRequest, ctx: Ctx) => proxy(req, ctx.params.path);
export const POST = (req: NextRequest, ctx: Ctx) => proxy(req, ctx.params.path);
export const PUT = (req: NextRequest, ctx: Ctx) => proxy(req, ctx.params.path);
export const PATCH = (req: NextRequest, ctx: Ctx) => proxy(req, ctx.params.path);
export const DELETE = (req: NextRequest, ctx: Ctx) => proxy(req, ctx.params.path);
