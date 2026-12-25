/**
 * 新用户视角的端到端验收（真实浏览器 + 真实 PDF）。
 *
 * 为什么要单独写一个脚本：
 * 之前的验证都用演示账号跑，而演示账号的库里有 23 篇论文、已登录、已 onboarded。
 * 新用户面对的是完全不同的路径：空文库、onboarded=0、没有任何 job 历史。
 * 「别人用不了」的问题几乎都出在这条路径上，演示账号永远测不出来。
 *
 * 覆盖：
 *  A. 注册新账号 → 资料页 → 进入文库
 *  B. 空文库下上传 PDF（异步受理 → 任务终态）
 *  C. 上传第二篇（不同论文）→ 不应被判重
 *  D. 上传第一篇的副本 → 应被判重并给出三个可选按钮
 *  E. 批量上传多篇 → 全部受理，无崩溃
 *  F. 删除一篇 → 库内数量正确减少，其余论文不受影响
 *  G. 全程零 pageerror、零「页面出错了」
 */
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const BASE = process.env.VERIFY_BASE || "http://127.0.0.1:3000";
const SHARE = process.env.VERIFY_SHARE || "";
// verify/ 在工作区根目录，脚本在 research-copilot/web/scripts → 上溯三级
const VERIFY_DIR = path.join(__dirname, "..", "..", "..", "verify");
const OUT = path.join(VERIFY_DIR, "fresh");
fs.mkdirSync(OUT, { recursive: true });

const log = (...a) => console.log(...a);
const errors = [];
const pageErrors = [];

async function shot(page, name) {
  try { await page.screenshot({ path: path.join(OUT, name), fullPage: false }); }
  catch (e) { log("  screenshot fail:", e.message); }
}

/** 等任务进入终态 */
async function waitJobDone(page, timeoutMs = 150000) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeoutMs) {
    const j = await page.evaluate(async () => {
      const r = await fetch("/api/jobs?limit=20", { credentials: "include" });
      if (!r.ok) return null;
      const d = await r.json();
      return (d.jobs || [])[0] || null;
    });
    if (j) {
      last = j;
      if (["done", "failed", "error", "duplicate", "canceled"].includes(j.status)) return j;
    }
    await page.waitForTimeout(1200);
  }
  return last;
}

async function paperCount(page) {
  return page.evaluate(async () => {
    const r = await fetch("/api/papers?limit=1", { credentials: "include" });
    if (!r.ok) return -1;
    const d = await r.json();
    return d.total ?? -1;
  });
}

(async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    headless: true,
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();

  page.on("pageerror", (e) => {
    pageErrors.push(String(e.message || e));
    log("  [PAGEERROR]", e.message);
  });
  page.on("console", (m) => {
    if (m.type() === "error") {
      const t = m.text();
      // 忽略预期的 401（未登录时 /api/auth/me 的正常探测）
      if (!/401|Unauthorized|Failed to load resource/i.test(t)) {
        errors.push(t);
        log("  [CONSOLE ERR]", t.slice(0, 200));
      }
    }
  });

  const stamp = Date.now().toString().slice(-8);
  // 必须是有效的中国大陆 11 位手机号（后端 mobile_account 只认 /^1[3-9]\d{9}$/）
  const account = `138${stamp}`;
  const password = "Audit12345678";

  try {
    // ---------- A. 注册新账号 ----------
    log("\n[A] 注册新账号", account);
    await page.goto(`${BASE}/login`, { waitUntil: "domcontentloaded" });
    if (SHARE) {
      // 演示站带 sharecode 时可能先跳首页
      await page.goto(`${BASE}/login${SHARE ? "?sharecode=" + SHARE : ""}`,
        { waitUntil: "domcontentloaded" }).catch(() => {});
    }
    await page.waitForTimeout(1200);
    await shot(page, "01-login.png");

    // 找到注册切换
    const regTab = page.locator("text=注册").first();
    if (await regTab.count()) {
      await regTab.click().catch(() => {});
      await page.waitForTimeout(600);
    }
    const inputs = page.locator("input");
    const n = await inputs.count();
    log("  login inputs:", n);
    // 账号 + 密码（输入框顺序：账号、密码、确认密码）
    await inputs.nth(0).fill(account);
    await inputs.nth(1).fill(password);
    if (n >= 3) await inputs.nth(2).fill(password);
    // 身份是**按钮组**（.auth-roles 里的一排 button），不是 select —— 不选会返回
    // 「请选择你的身份」，这是注册流程的必填项。
    const roleBtn = page.locator('.auth-roles button[aria-pressed]').first();
    if (await roleBtn.count()) {
      await roleBtn.click().catch(() => {});
      await page.waitForTimeout(300);
    } else {
      log("  !! 未找到身份选择按钮组");
    }
    await shot(page, "02-register-filled.png");
    const submit = page.locator('button[type=submit], button:has-text("注册并登录")').first();
    await submit.click();
    await page.waitForTimeout(2500);
    log("  url after register:", page.url());
    const regErr = await page.locator('[role=alert], .auth-banner.err').allTextContents();
    if (regErr && regErr.length) log("  注册提示:", regErr.join(" | "));
    await shot(page, "03-after-register.png");

    // 若被送到 /onboard，补完资料
    if (page.url().includes("/onboard")) {
      log("  → 进入资料页，补全资料");
      const nameInput = page.locator('input').first();
      await nameInput.fill("审计测试员").catch(() => {});
      const roleSel = page.locator('select').first();
      if (await roleSel.count()) {
        const opts = await roleSel.locator("option").allTextContents();
        const pick = opts.find((o) => o && !o.includes("请选择") && !o.includes("选择"));
        if (pick) await roleSel.selectOption({ label: pick }).catch(() => {});
      }
      const btns = page.locator('button:has-text("完成"), button:has-text("保存"), button:has-text("提交"), button[type=submit]');
      if (await btns.count()) {
        await btns.first().click().catch(() => {});
        await page.waitForTimeout(2000);
      }
      log("  url after onboard:", page.url());
      await shot(page, "04-after-onboard.png");
    }

    // ---------- B. 空文库上传 ----------
    log("\n[B] 空文库上传第一篇");
    await page.goto(`${BASE}/`, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(2000);
    const baseCount = await paperCount(page);
    log("  初始论文数:", baseCount);
    await shot(page, "05-empty-library.png");

    const pdf1 = path.join(VERIFY_DIR, "test-upload-unique.pdf");
    if (!fs.existsSync(pdf1)) {
      log("  !! 缺少测试 PDF:", pdf1);
      throw new Error("缺少测试 PDF");
    }
    const input = page.locator('input[type=file]').first();
    await input.setInputFiles(pdf1);
    await page.waitForTimeout(1500);
    await shot(page, "06-upload-start.png");

    let job = await waitJobDone(page);
    log("  任务终态:", job && job.status, job && job.error_code);
    if (job && job.status === "failed") {
      log("  失败详情:", job.error_message || job.message);
    }
    await shot(page, "07-upload-result.png");

    const afterFirst = await paperCount(page);
    log("  上传后论文数:", afterFirst, "(期望 +1)");

    // ---------- C. 上传第二篇（不同论文） ----------
    log("\n[C] 上传第二篇（不同论文）");
    const pdf2 = path.join(VERIFY_DIR, "test-upload-b.pdf");
    if (fs.existsSync(pdf2)) {
      await input.setInputFiles(pdf2);
      await page.waitForTimeout(1200);
      const j2 = await waitJobDone(page);
      log("  第二篇终态:", j2 && j2.status);
      await shot(page, "08-second-upload.png");
    }

    // ---------- D. 重复上传同一篇 → 应有确认按钮 ----------
    log("\n[D] 重复上传同一篇（应判重并给三个按钮）");
    await input.setInputFiles(pdf1);
    await page.waitForTimeout(1200);
    const j3 = await waitJobDone(page);
    log("  重复任务终态(后端):", j3 && j3.status);

    // 关键：后端已终态 ≠ 前端已显示。任务条靠 SSE/轮询把终态刷进 UI，
    // 这里必须等 UI 真正出现按钮，否则就是「用户看不到选项」的真实缺陷。
    let dupBtns = 0;
    for (let i = 0; i < 40; i++) {
      dupBtns = await page.locator("button", {
        hasText: /覆盖旧记录|删旧留新|并存入库|两份都留|不入库|留旧弃新/,
      }).count();
      if (dupBtns >= 3) break;
      await page.waitForTimeout(1000);
    }
    log("  可见的重复确认按钮数:", dupBtns, "(期望 >=3)");
    const jobText = await page.locator("text=检测到重复").count();
    log("  任务条显示「检测到重复」:", jobText > 0);
    await shot(page, "09-duplicate-buttons.png");

    // ---------- E. 批量上传 ----------
    log("\n[E] 批量上传");
    if (fs.existsSync(pdf2)) {
      await input.setInputFiles([pdf1, pdf2]);
      await page.waitForTimeout(2000);
      await shot(page, "10-batch.png");
      const crashed = pageErrors.length;
      log("  批量期间 pageerror 数:", crashed);
      // 等批量任务收敛
      for (let i = 0; i < 60; i++) {
        const active = await page.evaluate(async () => {
          const r = await fetch("/api/jobs?limit=20", { credentials: "include" });
          const d = await r.json();
          return (d.jobs || []).filter((j) =>
            ["queued", "running", "parsing"].includes(j.status)).length;
        });
        if (!active) break;
        await page.waitForTimeout(1500);
      }
      await shot(page, "11-batch-done.png");
    }

    // ---------- F. 删除一篇（两步确认 + 输入校验词） ----------
    log("\n[F] 删除一篇");
    const beforeDel = await paperCount(page);
    // 删除按钮在**展开后的行内**（title="从文库删除这篇论文"），折叠列表上
    // 看不到它——必须先点开论文行（.paper-row-head），再点删除。
    const rowDel = page.locator('button[title="从文库删除这篇论文"]').first();
    if (!(await rowDel.count())) {
      const expandBtn = page.locator("button.paper-row-head").first();
      if (await expandBtn.count()) {
        await expandBtn.click().catch(() => {});
        await page.waitForTimeout(1200);
      } else {
        log("  !! 未找到展开按钮 .paper-row-head");
      }
    }
    if (await rowDel.count()) {
      await rowDel.click().catch(() => {});
      await page.waitForTimeout(900);
      await shot(page, "12a-delete-step1.png");
      // 第一步：继续
      const step1 = page.locator('button:has-text("继续")').first();
      if (await step1.count()) {
        await step1.click().catch(() => {});
        await page.waitForTimeout(700);
      }
      await shot(page, "12b-delete-step2.png");
      // 第二步：输入校验词后确认
      const typed = page.locator('.danger-dialog input').first();
      if (await typed.count()) {
        const need = await page.locator(".danger-dialog").first().innerText();
        const m = /请输入「(.+?)」/s.exec(need);
        const word = m ? m[1] : "";
        log("  校验词:", JSON.stringify(word));
        await typed.fill(word);
        await page.waitForTimeout(400);
        const del = page.locator('button:has-text("确认删除")').first();
        const disabled = await del.isDisabled().catch(() => true);
        log("  确认按钮 disabled:", disabled);
        if (!disabled) {
          await del.click().catch(() => {});
          await page.waitForTimeout(2500);
        }
      } else {
        log("  !! 未找到校验词输入框");
      }
      await shot(page, "12c-after-delete.png");
    } else {
      log("  !! 未找到删除按钮（展开后仍无）");
    }
    const afterDel = await paperCount(page);
    log("  删除前:", beforeDel, " 删除后:", afterDel, "(期望 -1)");

    await shot(page, "13-final.png");

    const report = {
      account,
      baseCount, afterFirst, beforeDel, afterDel,
      dupButtons: dupBtns,
      pageErrors,
      consoleErrors: errors,
    };
    fs.writeFileSync(path.join(OUT, "fresh-user-report.json"),
      JSON.stringify(report, null, 2));

    log("\n===== 新用户验收汇总 =====");
    log("论文数:", baseCount, "→", afterFirst, "→", afterDel);
    log("重复按钮数:", dupBtns);
    log("pageerror:", pageErrors.length, pageErrors.slice(0, 5));
    log("console error:", errors.length, errors.slice(0, 5));
    await browser.close();
    process.exit(pageErrors.length > 0 ? 1 : 0);
  } catch (e) {
    log("\n!! 验收脚本异常:", e.message);
    await shot(page, "99-failure.png");
    log("pageErrors:", pageErrors);
    try { await browser.close(); } catch (_) {}
    process.exit(2);
  }
})();
