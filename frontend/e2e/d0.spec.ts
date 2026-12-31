import { expect, test } from "@playwright/test";

test("选岗等待、刷新、确认与双标签并发更正", async ({ context, page }, testInfo) => {
  await page.goto("/d0");
  await page.getByRole("button", { name: "发起核对" }).click();
  await expect(page.getByRole("status")).toHaveText("等待选择");
  const taskId = await page.locator("footer code").innerText();
  await page.reload();
  await expect(page.locator("footer code")).toHaveText(taskId);
  await page.getByRole("radio", { name: "算法实习" }).check();
  await page.screenshot({ path: testInfo.outputPath("waiting.png"), fullPage: true });
  await page.getByRole("button", { name: "确认已投" }).click();
  await expect(page.getByRole("status")).toHaveText("已完成");
  await expect(page.locator(".records b")).toHaveText("1");
  await page.reload();
  await expect(page.locator(".records b")).toHaveText("1");

  const other = await context.newPage();
  await other.goto("/d0");
  for (const tab of [page, other]) {
    await tab.getByRole("button", { name: "改名 · 后端开发" }).click();
  }
  await page.getByRole("textbox", { name: "新岗位名称" }).fill("平台研发");
  await page.getByRole("button", { name: "保存" }).click();
  await expect(page.getByRole("button", { name: "改名 · 平台研发" })).toBeVisible();
  await other.getByRole("textbox", { name: "新岗位名称" }).fill("应用开发");
  await other.getByRole("button", { name: "保存" }).click();
  await expect(other.getByRole("alert")).toContainText("岗位已更新");
  await other.getByRole("button", { name: "读取最新状态" }).click();
  await expect(other.getByRole("button", { name: "改名 · 平台研发" })).toBeVisible();
  await other.setViewportSize({ width: 390, height: 844 });
  await other.getByRole("button", { name: "取消" }).click();
  await expect(other.getByRole("status")).toHaveText("已完成");
  await expect(other.locator(".records b")).toHaveText("1");
  expect(await other.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await other.screenshot({ path: testInfo.outputPath("mobile.png"), fullPage: true });
});
