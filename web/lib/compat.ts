/**
 * 浏览器兼容层：集中处理特性探测与降级，业务代码不直接调用新 API。
 *
 * 目标浏览器：Chrome / Edge 最新两个大版本、Firefox ESR+、Safari 16+、
 * iOS Safari 16+、Android Chrome。
 *
 * 为什么需要这一层：`structuredClone`、`Array.prototype.at`、`Object.hasOwn`
 * 在 Safari 15.3 / 老 Edge 上并不存在，直接调用会抛 TypeError 把整棵 React
 * 树打崩（白屏），而这类错误在桌面 Chrome 上永远测不出来。统一走这里之后，
 * 降级路径是确定的，也能被单测覆盖。
 */

/** 深拷贝：优先原生 structuredClone，退化到 JSON 往返，再退化到浅拷贝。 */
export function clone<T>(value: T): T {
  const g = globalThis as { structuredClone?: <U>(v: U) => U };
  if (typeof g.structuredClone === "function") {
    try {
      return g.structuredClone(value);
    } catch {
      // 含函数 / DOM 节点等不可克隆值时退回 JSON
    }
  }
  try {
    return JSON.parse(JSON.stringify(value)) as T;
  } catch {
    return value;
  }
}

/** 取数组末位元素：Array.prototype.at 在 Safari 15.3 及更早不存在。 */
export function last<T>(arr: readonly T[]): T | undefined {
  return arr.length ? arr[arr.length - 1] : undefined;
}

/** 取数组指定位置（支持负数索引），等价于 arr.at(i)。 */
export function at<T>(arr: readonly T[], index: number): T | undefined {
  const i = index < 0 ? arr.length + index : index;
  return i >= 0 && i < arr.length ? arr[i] : undefined;
}

/** 自身属性判断：Object.hasOwn 在 Safari 15.3 及更早不存在。 */
export function hasOwn(obj: object, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

// ---------------------------------------------------------------- 特性探测

export type Caps = {
  /** 支持 fetch + ReadableStream 读流式响应（SSE 的兜底通道） */
  stream: boolean;
  /** 支持 AbortController（10 秒超时依赖它） */
  abort: boolean;
  /** 支持 IntersectionObserver（封面懒加载依赖它） */
  io: boolean;
  /** 支持 CSS dvh 单位（移动端地址栏收放时不跳动） */
  dvh: boolean;
  /** 支持 backdrop-filter（含 -webkit- 前缀） */
  backdrop: boolean;
  /** 触屏设备：此时不应把拖拽当唯一上传入口 */
  touch: boolean;
};

let cached: Caps | null = null;

/** 探测当前浏览器能力；结果缓存，同一页面只算一次。 */
export function caps(): Caps {
  if (cached) return cached;
  const w = globalThis as unknown as {
    fetch?: unknown;
    ReadableStream?: unknown;
    AbortController?: unknown;
    IntersectionObserver?: unknown;
    CSS?: { supports?: (a: string, b: string) => boolean };
    matchMedia?: (q: string) => { matches: boolean };
  };
  const supports = (prop: string, value: string): boolean => {
    try {
      return !!w.CSS?.supports?.(prop, value);
    } catch {
      return false;
    }
  };
  cached = {
    stream: typeof w.fetch === "function" && typeof w.ReadableStream === "function",
    abort: typeof w.AbortController === "function",
    io: typeof w.IntersectionObserver === "function",
    dvh: supports("height", "100dvh"),
    backdrop:
      supports("backdrop-filter", "blur(1px)") ||
      supports("-webkit-backdrop-filter", "blur(1px)"),
    touch:
      typeof w.matchMedia === "function" &&
      w.matchMedia("(pointer: coarse)").matches,
  };
  return cached;
}

/** 测试用：清掉能力缓存，让下一次 caps() 重新探测。 */
export function resetCaps(): void {
  cached = null;
}

/**
 * 是否能用 fetch + ReadableStream 订阅 SSE。
 * Safari 需要 16.4+ 才稳定支持流式 fetch；不支持时调用方应退化为轮询。
 */
export function canStream(): boolean {
  return caps().stream && caps().abort;
}
