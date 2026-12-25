/**
 * 全站 HTTP 封装：所有请求都带 AbortController，默认 10 秒超时。
 * 超时后 UI 必须显示「仍在后台处理」而不是无限转圈。
 */
import { apiBase } from "./apiBase";
import { canStream } from "./compat";

export class HttpError extends Error {
  status: number;
  timeout: boolean;
  code?: string;
  constructor(message: string, status = 0, timeout = false, code?: string) {
    super(message);
    this.name = "HttpError";
    this.status = status;
    this.timeout = timeout;
    this.code = code;
  }
}

/**
 * 401 → 跳登录页。
 *
 * 三个约束，缺一个就会出问题：
 * 1) **已经在 /login 就不跳**。登录接口密码错时也返回 401，不判断会自己跳自己，
 *    页面直接变成刷新循环，用户看不到「账号或密码错误」。
 * 2) **并发只跳一次**。首屏常常同时打 5-6 个接口，全部 401 时会有 5-6 个
 *    `location.replace` 抢着执行，`next` 参数可能被后到的覆盖成别的路径。
 * 3) **用 replace 不用 assign**。否则用户按后退会回到刚才那个已失效的页面，
 *    又被弹回登录页，像卡住了。
 */
let redirectingToLogin = false;

/**
 * 这些路径**不因为 401 跳登录**，因为它们本来就该匿名可访问。
 *
 * `/o/*` 是手机端扫码确认页：扫码的人那台手机必然没有会话，而根布局里的
 * `UserMenu` 会替每一页请求 `/api/auth/me`。少了这条豁免，确认页刚渲染就被
 * 自己那次 401 弹去登录页——表现为「扫码后手机上只看到登录页」，而且看不出
 * 是谁触发的跳转。
 */
const NO_REDIRECT_PREFIXES = ["/login", "/o/"];

/**
 * 当前路径是否属于「本来就该匿名可访问」的页面。
 *
 * 除了 401 不跳转，还有一个用处：根布局里的 `UserMenu` / `GuestBanner`
 * 会替每一页请求 `/api/auth/me` 与论文列表。在这些页面上这意味着必然两次
 * 401——功能上无害，但控制台会留一串红字，排查真正的问题时很碍事。
 */
export function isAnonymousPath(pathname: string | null | undefined): boolean {
  if (!pathname) return false;
  return NO_REDIRECT_PREFIXES.some((p) => pathname.startsWith(p));
}

function redirectToLogin(): void {
  if (typeof window === "undefined" || redirectingToLogin) return;
  const here = window.location.pathname + window.location.search;
  if (isAnonymousPath(window.location.pathname)) return;
  redirectingToLogin = true;
  window.location.replace(`/login?next=${encodeURIComponent(here)}`);
}

export async function apiFetch(
  pathOrUrl: string,
  init: RequestInit = {},
  timeoutMs = 10000,
): Promise<Response> {
  const url = /^https?:\/\//i.test(pathOrUrl) ? pathOrUrl : `${apiBase()}${pathOrUrl}`;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), Math.max(1000, timeoutMs));
  // 若调用方自己传了 signal，任一触发即中止
  const forward = () => ctrl.abort();
  init.signal?.addEventListener("abort", forward, { once: true });
  try {
    const res = await fetch(url, {
      ...init,
      signal: ctrl.signal,
      cache: init.cache ?? "no-store",
      // 会话 token 只在 httpOnly cookie 里，必须显式带上。
      // 同源请求默认就会带（same-origin），这里写成 include 是为了兜底
      // 「前端与后端不同域名」的部署；同源时它不会带来任何副作用。
      credentials: init.credentials ?? "include",
    });
    // 会话失效统一收口在这里，而不是让每个页面各写一遍
    if (res.status === 401) redirectToLogin();
    return res;
  } catch (e) {
    if (ctrl.signal.aborted) {
      throw new HttpError("请求超时，仍在后台处理，可稍后回来查看", 0, true);
    }
    throw e;
  } finally {
    clearTimeout(timer);
    init.signal?.removeEventListener("abort", forward);
  }
}

export async function apiJson<T>(
  pathOrUrl: string,
  init: RequestInit = {},
  timeoutMs = 10000,
): Promise<T> {
  const r = await apiFetch(pathOrUrl, init, timeoutMs);
  let body: any = null;
  let parseFailed = false;
  try { body = await r.json(); } catch { parseFailed = true; }
  if (!r.ok) {
    const detail = typeof body === "string" ? body : body?.detail;
    throw new HttpError(
      typeof detail === "string" ? detail : `请求失败（HTTP ${r.status}）`,
      r.status, false, body?.error_code,
    );
  }
  // 200 但响应体不是 JSON（代理返回 HTML 错误页、网关截断的空响应等）：
  // 直接把 null 交出去，调用方一句 `j.detail` / `j.job_id` 就是
  // 「Cannot read properties of null」白屏——与之前 `files[0].name` 是同一类
  // 崩溃。在这里一次性收口，比在几十个调用点各写一遍判空更可靠。
  if (parseFailed || body === null || body === undefined) {
    throw new HttpError(
      `响应格式异常（HTTP ${r.status}，非 JSON 内容）`, r.status, false,
    );
  }
  return body as T;
}

/**
 * 订阅单个任务的 SSE 进度（优先通道）。
 *
 * 用 fetch + ReadableStream 而不是 EventSource：能带 AbortSignal、能自定义
 * 连接超时、Safari 下也无需插件；连接失败/被代理截断时回调 onFallback，
 * 由调用方降级为轮询（1s → 2s → 3s 退避）。
 *
 * 返回取消订阅函数；组件卸载时务必调用，避免长连接泄漏。
 */
export function subscribeJobEvents(
  jobId: string,
  handlers: {
    onProgress: (job: any) => void;
    onDone: (job: any) => void;
    onFallback: (reason: string) => void;
  },
  opts: { signal?: AbortSignal; connectTimeoutMs?: number } = {},
): () => void {
  // Safari 16.4 之前的流式 fetch 不稳定：探测不到能力就直接让调用方走轮询，
  // 不要先发一个注定读不动的请求再超时 8 秒。
  if (!canStream()) {
    handlers.onFallback("当前浏览器不支持流式响应，已切换为轮询");
    return () => {};
  }
  const ctrl = new AbortController();
  const unlink = () => ctrl.abort();
  opts.signal?.addEventListener("abort", unlink, { once: true });
  const connectTimer = setTimeout(
    () => ctrl.abort(), Math.max(3000, opts.connectTimeoutMs ?? 8000));
  let gotFrame = false;
  let settled = false;

  (async () => {
    try {
      const r = await fetch(`${apiBase()}/api/jobs/${jobId}/events`, {
        signal: ctrl.signal, cache: "no-store",
        credentials: "include",
        headers: { Accept: "text/event-stream" },
      });
      if (!r.ok || !r.body) throw new Error(`SSE HTTP ${r.status}`);
      clearTimeout(connectTimer);
      gotFrame = true;
      const reader = r.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let cut: number;
        while ((cut = buf.indexOf("\n\n")) >= 0) {
          const frame = buf.slice(0, cut);
          buf = buf.slice(cut + 2);
          const ev = /^event:\s*(\S+)/m.exec(frame)?.[1] || "progress";
          const data = /^data:\s*(.+)$/m.exec(frame)?.[1];
          if (!data) continue;
          let payload: any;
          try { payload = JSON.parse(data); } catch { continue; }
          if (ev === "error") throw new Error(payload?.detail || "SSE 服务端错误");
          handlers.onProgress(payload);
          if (ev === "done") { settled = true; handlers.onDone(payload); }
        }
      }
      if (!settled && !ctrl.signal.aborted) handlers.onFallback("SSE 连接提前结束");
    } catch (e) {
      if (ctrl.signal.aborted) return;  // 主动取消，不触发降级
      const reason = e instanceof Error ? e.message : String(e);
      handlers.onFallback(gotFrame ? reason : `SSE 不可用：${reason}`);
    } finally {
      clearTimeout(connectTimer);
      opts.signal?.removeEventListener("abort", unlink);
    }
  })();

  return () => ctrl.abort();
}

export function errorMessage(e: unknown): string {
  if (e instanceof HttpError) return e.message;
  return e instanceof Error ? e.message : String(e);
}

/** 后端错误码 → 用户能看懂的中文建议 */
export function errorAdvice(code?: string | null): string {
  switch (code) {
    case "PARSE_EMPTY": return "该 PDF 可能是纯图片扫描件，请检查 OCR 是否开启。";
    case "ENCRYPTED": return "该 PDF 已加密，请先解除密码保护再上传。";
    case "INVALID_PDF": return "文件不是有效的 PDF，请重新导出后再试。";
    case "TIMEOUT": return "解析耗时过长，任务仍在后台运行，可稍后刷新查看。";
    case "OOM": return "解析所需内存不足，请拆分 PDF 或联系管理员。";
    case "WORKER_LOST": return "工作进程曾中断，任务已自动重排一次。";
    case "DUPLICATE": return "库中已有相同论文，请确认覆盖、并存或跳过。";
    case "CANCELED": return "任务已取消。";
    default: return "";
  }
}
