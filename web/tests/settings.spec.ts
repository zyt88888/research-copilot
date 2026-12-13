import { expect, test } from "@playwright/test";

/**
 * 账号设置页：资料项可改、第三方账号可见。
 *
 * 这两块之前是缺的：`institution/department/research_field` 接口能写、界面没入口，
 * 填错学校只能重注册；扫码绑定也没有任何地方能看见、更没法解绑。
 */
test("学术资料可在设置页修改并落库", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "账号设置" })).toBeVisible();

  const school = "端到端测试大学 " + Date.now().toString(36);
  const inst = page.getByLabel(/^学校/);
  await expect(inst).toBeVisible();
  await inst.fill(school);
  await page.getByLabel(/^院系/).fill("计算机科学与技术");
  await page.getByLabel(/^研究方向/).fill("信息检索");
  // 昵称必填（空串服务端 400）：e2e 账号建号时没填称呼，这里一并补上。
  // 每轮唯一，避免并行 project 互相覆盖造成误判。
  const nick = "测试用户" + Date.now().toString(36);
  await page.getByLabel(/^昵称/).fill(nick);

  // 断言**请求体**，不断言回执里的值：四个 project 并行跑同一份 e2e 账号，
  // 谁都可能在这个请求之后立刻再写一次，读回来的就是别人的值（实测撞到过
  // 「Received: 调试大学2500」）。而「表单这三项有没有真的拼进 payload」
  // 是本页唯一新增的逻辑，写成请求体断言既够用又不抖。
  // 落库本身由后端用例覆盖（PATCH /api/auth/profile）。
  const sent = page.waitForRequest(
    (r) => r.url().includes("/api/auth/profile") && r.method() === "PATCH",
  );
  await page.getByRole("button", { name: "保存资料" }).click();
  const body = JSON.parse((await sent).postData() || "{}");
  expect(body.display_name).toBe(nick);
  expect(body.institution).toBe(school);
  expect(body.department).toBe("计算机科学与技术");
  expect(body.research_field).toBe("信息检索");

  await expect(page.getByText("已保存")).toBeVisible();
});

test("设置页有第三方账号区块，未绑定时给出说明", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "第三方账号" })).toBeVisible();
  // 用账号密码登录的测试账号没绑过扫码身份，这里应当给出空态文案
  await expect(page.getByText(/还没有绑定任何第三方账号/)).toBeVisible();
});

test("已登录账号仍然显示「修改密码」而不是「设置密码」", async ({ page }) => {
  await page.goto("/settings");
  // 哨兵哈希只在扫码建号时才有；正常账号必须仍要求旧密码
  await expect(page.getByRole("heading", { name: "修改密码" })).toBeVisible();
  await expect(page.getByLabel("当前密码")).toBeVisible();
});
