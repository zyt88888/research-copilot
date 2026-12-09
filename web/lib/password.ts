/**
 * 密码规则：与 `backend/app/auth.py` 的 ALLOWED / CLASSES / _WEAK 保持同一份。
 *
 * 为什么前端要复制一遍而不是只靠后端报错：密码强度提示必须在**每次按键**
 * 就有反馈（三个小圆点亮几个），等提交再报错体验很差。但判定标准绝不能
 * 各写各的——两边不一致会出现「前端说合格、后端说不行」这种最难解释的 bug。
 *
 * 后端那份是唯一权威：前端这里的校验只用于即时提示与按钮禁用，
 * 提交时后端仍会完整校验一次（`validate_password`），前端提示不构成放行依据。
 */

export const PASSWORD_MIN = 8;
export const PASSWORD_MAX = 32;

/** 只允许字母、数字和 ! . , ? 四种符号 */
export const PASSWORD_ALLOWED = /^[A-Za-z0-9!.,?]{8,32}$/;

const CLASS_TESTS = [/[A-Za-z]/, /\d/, /[!.,?]/] as const;

/**
 * 与后端 `_WEAK` 逐条对应。
 * 注意 `abc12345` **不在**表里：提示词 4.4 说它弱，但 4.11 的验收样例要求它
 * 必须通过，按验收走（冲突说明见 README 6.11）。别「顺手」加回来。
 */
const WEAK = new Set([
  "12345678", "123456789", "1234567890", "11111111", "88888888",
  "password", "password1", "password123", "passw0rd", "p@ssword",
  "qwertyui", "qwerty123", "qwerty12", "abcabcabc", "aaaaaaaa",
  "iloveyou", "admin123", "administrator", "letmein1", "welcome1",
  "1qaz2wsx", "zaq12wsx", "asdfghjk", "abcd1234", "a1234567",
]);

export type Strength = {
  letters: boolean;
  digits: boolean;
  symbols: boolean;
  /** 满足的字符类别数（0-3），UI 上的三个小圆点就按它亮 */
  classes: number;
  lengthOk: boolean;
  charsetOk: boolean;
};

export function strength(pw: string): Strength {
  const p = pw || "";
  const flags = CLASS_TESTS.map((re) => re.test(p));
  return {
    letters: flags[0],
    digits: flags[1],
    symbols: flags[2],
    classes: flags.filter(Boolean).length,
    lengthOk: p.length >= PASSWORD_MIN && p.length <= PASSWORD_MAX,
    charsetOk: PASSWORD_ALLOWED.test(p),
  };
}

/**
 * 可提交吗。与后端 validate_password 的三条判定完全一致，
 * 但把原因拆得更细，方便贴到密码框下面。
 */
export function validatePassword(pw: string): { ok: boolean; reason: string } {
  const p = pw || "";
  if (!p) return { ok: false, reason: "请设置密码" };
  if (p.length < PASSWORD_MIN) {
    return { ok: false, reason: `还差 ${PASSWORD_MIN - p.length} 位（至少 ${PASSWORD_MIN} 位）` };
  }
  if (p.length > PASSWORD_MAX) {
    return { ok: false, reason: `最多 ${PASSWORD_MAX} 位` };
  }
  if (!PASSWORD_ALLOWED.test(p)) {
    // 区分「有非法字符」和「字符集本身没错但类别不够」，前者更常见
    if (/[^A-Za-z0-9!.,?]/.test(p)) {
      return { ok: false, reason: "只能使用字母、数字和 ! . , ? 四种符号" };
    }
    return { ok: false, reason: "密码只能包含字母、数字和 ! . , ? 四种符号，长度 8-32 位" };
  }
  const s = strength(p);
  if (s.classes < 2) {
    return { ok: false, reason: "还差一类字符：字母 / 数字 / 符号 至少凑两类" };
  }
  if (WEAK.has(p.toLowerCase())) {
    return { ok: false, reason: "密码过于简单，请换一个" };
  }
  return { ok: true, reason: "" };
}

/** 账号类型：邮箱 / 手机号 / 还没填够。注册时按这个决定通道标签。 */
export function detectAccountType(account: string): "email" | "phone" | "unknown" {
  const a = (account || "").trim();
  if (/^1[3-9]\d{9}$/.test(a)) return "phone";
  if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(a)) return "email";
  return "unknown";
}

/** 中文身份标签，与后端 ROLE_LABELS 一致。 */
export const ROLE_OPTIONS = [
  { value: "teacher", label: "教师" },
  { value: "student", label: "学生" },
  { value: "researcher", label: "科研工作者" },
  { value: "engineer", label: "工程师" },
  { value: "other", label: "其他" },
] as const;
