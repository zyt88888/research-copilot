/**
 * 全站 HTTP 封装：所有请求都带 AbortController，默认 10 秒超时。
 * 超时后 UI 必须显示「仍在后台处理」而不是无限转圈。
 */
import { apiBase } from "./apiBase";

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
    return await fetch(url, {
      ...init,
      signal: ctrl.signal,
      cache: init.cache ?? "no-store",
    });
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
  try { body = await r.json(); } catch { /* 非 JSON 响应按状态码处理 */ }
  if (!r.ok) {
    const detail = typeof body === "string" ? body : body?.detail;
    throw new HttpError(
      typeof detail === "string" ? detail : `请求失败（HTTP ${r.status}）`,
      r.status, false, body?.error_code,
    );
  }
  return body as T;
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
