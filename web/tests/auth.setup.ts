/**
 * Playwright 登录夹具（setup project，只跑一次）。
 *
 * 为什么需要它：`web/tests` 的用例原本建立在「未登录也能用」的假设上，
 * 阶段 B 让所有业务接口都必须带会话之后，`.paper-row` 就再也没出现过——
 * 24 条用例集体变红。这里用一次真实登录把 cookie 存进 storageState，
 * 其它 project 直接复用，不必每个用例各登一遍。
 *
 * 数据来源：独立的 `data/e2e` 数据目录（见 playwright.config.ts 的 webServer），
 * 不碰演示库。账号用迁移脚本创建（本地没配 SMTP，走不了验证码那条路），
 * 论文用真实上传接口灌两篇——accordion 断言需要至少两行。
 */
import { test as setup, expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const WEB_DIR = path.resolve(__dirname, "..");
const REPO_DIR = path.resolve(WEB_DIR, "..");
const BACKEND_DIR = path.join(REPO_DIR, "backend");
const DATA_DIR = process.env.PW_DATA_DIR || path.join(REPO_DIR, "data", "e2e");
const STATE = process.env.PW_AUTH_STATE || path.join(__dirname, ".auth", "user.json");

const ACCOUNT = "e2e@test.local";
const PASSWORD = "abc12345";
const SEEDS = ["1409.3215.pdf", "1409.0473.pdf"];
// 与 scripts/uitest.ps1 的 -Python 保持一致：本机可能同时存在多个解释器，
// 只有装了 argon2 的那个能跑迁移脚本。
const PYTHON = process.env.PYTHON || "python";

setup("建立测试账号、登录态与基础数据", async ({ request }) => {
  // 1) 建账号。空库上 --take-over-legacy 是为了绕过「待归属 0 行就提前返回」
  //    那条捷径，否则账号根本不会被创建。重复执行是幂等的：账号存在就复用，
  //    密码不会被重置。
  execFileSync(
    PYTHON,
    [
      "scripts/migrate_add_users.py",
      "--owner", ACCOUNT,
      "--create",
      "--password", PASSWORD,
      "--take-over-legacy",
    ],
    { cwd: BACKEND_DIR, env: { ...process.env, DATA_DIR }, stdio: "pipe" },
  );

  // 2) 登录（走同源代理，cookie 会落在 127.0.0.1:3100）
  const login = await request.post("/api/auth/login", {
    data: { account: ACCOUNT, password: PASSWORD, remember: true },
  });
  if (!login.ok()) {
    throw new Error(
      `登录失败（${login.status()}）：${await login.text()}\n` +
      `如果本地已经手动起过后端，它可能指向演示库而不是 ${DATA_DIR}；` +
      `请先停掉，或设 CI=1 让 Playwright 自己拉起后端。`,
    );
  }

  // 3) 数据不足时补两篇（幂等：够用就不传）
  const list = await request.get("/api/papers");
  const body = await list.json();
  const have = body.papers?.length ?? 0;
  if (have < SEEDS.length) {
    for (const name of SEEDS.slice(0, SEEDS.length - have)) {
      const file = path.join(REPO_DIR, "data", "uploads", name);
      const r = await request.post("/api/papers/upload", {
        multipart: {
          file: { name, mimeType: "application/pdf", buffer: fs.readFileSync(file) },
          sync: "true",
        },
        timeout: 180_000,
      });
      expect(r.ok(), `上传 ${name} 失败：${r.status()} ${await r.text()}`).toBeTruthy();
    }
  }

  // 4) 存 cookie，供其它 project 复用
  fs.mkdirSync(path.dirname(STATE), { recursive: true });
  await request.storageState({ path: STATE });
});
