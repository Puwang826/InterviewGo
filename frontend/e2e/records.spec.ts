import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

test.use({ baseURL: "http://127.0.0.1:18310", viewport: { width: 1366, height: 900 } });

type ExportRow = {
  values: [string, string, string, string | null, string | null];
  titleLink: string | null;
  urlLink: string | null;
};

test("岗位链接独立于名称，投递清单支持查找、逐行修改和导出最新记录", async ({ page }, testInfo) => {
  test.setTimeout(90000);
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const field = (name: string) => page.getByLabel(name, { exact: true });
  const table = page.getByRole("table", { name: "岗位清单" });
  const rows = table.locator("tbody tr");
  const search = page.getByRole("searchbox", { name: "搜索公司或岗位" });
  const order = page.getByLabel("排序方式");
  const python = resolve("../backend/.venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const sheet = execFileSync(python, [resolve("../backend/tools/records_sample.py")], { windowsHide: true });
  const exportButton = button("导出 Excel");
  const dialog = page.getByRole("dialog", { name: "导出投递记录" });
  const allJobs = dialog.getByRole("radio", { name: "全部已保存岗位", exact: true });
  const filteredJobs = dialog.getByRole("radio", { name: "当前筛选结果", exact: true });
  const downloadRecords = async (): Promise<{ buffer: Buffer; records: ExportRow[] }> => {
    const pending = page.waitForEvent("download");
    await button("确认下载").click();
    const download = await pending;
    expect(download.suggestedFilename()).toMatch(/\.xlsx$/i);
    await expect(dialog).toBeHidden();
    const buffer = await readFile(await download.path());
    const workbook = JSON.parse(execFileSync(python, [resolve("../backend/tools/inspect_export.py")], {
      windowsHide: true, encoding: "utf8", input: buffer,
    }));
    expect(workbook.sheets).toEqual(["投递记录"]);
    expect(workbook.headers).toEqual(["公司名称", "岗位名称", "投递状态", "投递日期", "岗位链接"]);
    return { buffer, records: workbook.records };
  };
  const capture = async (name: string, centerEditor = false) => {
    await page.mouse.move(1, 1);
    await page.evaluate(() => {
      if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
      window.scrollTo(0, 0);
    });
    if (centerEditor) await field("投递进度").evaluate(el => el.scrollIntoView({ block: "center" }));
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBe(0);
    await page.screenshot({ path: testInfo.outputPath(name + ".png"), animations: "disabled", caret: "hide" });
  };

  await page.goto("/");
  await page.getByText("自定义", { exact: true }).click();
  await page.getByLabel("接口地址").fill("http://127.0.0.1:11434/v1");
  await page.getByLabel("模型名称").fill("local-chat");
  await button("保存并进入").click();
  await button("投递表").click();
  await page.locator("#excel-file").setInputFiles({
    name: "实习投递.xlsx",
    mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    buffer: sheet,
  });
  await button("仅本机核对").click();
  const preview = page.getByRole("table", { name: "Excel 导入预览" });
  await expect(preview.locator('a[href="https://jobs.example/agent"]')).toBeVisible();
  await expect(preview.locator('a[href="https://jobs.example/cloud"]')).toBeVisible();
  await expect(preview).not.toContainText("https://");
  await page.getByLabel("全选可保存项").check();
  await button("保存所选").click();
  await expect(page.getByText(/本次保存 10 行，新增已投 7 份/)).toBeVisible();
  await button("返回工作台").click();
  await expect(rows).toHaveCount(10);
  await page.reload();
  await expect(rows).toHaveCount(10);
  for (const [role, path] of [
    ["Agent 开发实习生", "agent"], ["平台研发实习生", "cloud"],
    ["推荐算法实习生", "ranking"], ["AI 应用工程师", "ai"],
  ]) {
    const row = rows.filter({ has: page.getByText(role, { exact: true }) });
    await expect(row.getByRole("link")).toHaveAttribute("href", "https://jobs.example/" + path);
  }
  await expect(table).not.toContainText("https://");
  await expect(table).not.toContainText("查看招聘页");
  await expect(rows.filter({ hasText: "智能体开发实习生（模型评测）" })).toHaveCount(1);
  await expect(rows.filter({ hasText: "青梧实验室" }).getByRole("link")).toHaveCount(0);

  await button("筛选已投").click();
  await expect(rows).toHaveCount(7);
  await test.step("筛选后仍默认导出全部，桌面及手机均展示两种范围", async () => {
    await exportButton.click();
    await expect(allJobs).toBeChecked();
    await expect(filteredJobs).toBeEnabled();
    await expect(dialog).toContainText("10 个岗位");
    await expect(dialog).toContainText("7 个岗位");
    await capture("export");
    await page.setViewportSize({ width: 390, height: 844 });
    await capture("export-mobile");
    await dialog.getByRole("button", { name: "取消", exact: true }).click();
    await page.setViewportSize({ width: 1366, height: 900 });
  });
  await search.fill("岩屿");
  await expect(rows).toHaveCount(2);
  await search.fill("平台");
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("星帆云");
  await search.clear();
  await button("筛选待投").click();
  await expect(rows).toHaveCount(2);
  await button("筛选进度未知").click();
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("笔川科技");
  await button("筛选全部").click();
  await order.selectOption("oldest");
  await expect(rows.first()).toContainText("青梧实验室");
  await expect(rows.nth(4)).toContainText("Agent 开发实习生");
  await order.selectOption("newest");
  await expect(rows.first()).toContainText("Agent 开发实习生");
  await expect(rows.nth(4)).toContainText("青梧实验室");
  await expect(rows).toHaveCount(10);
  await capture("records");
  await exportButton.click();
  await expect(filteredJobs).toBeDisabled();
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  await page.setViewportSize({ width: 620, height: 820 });
  await capture("records-compact");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(rows.first().getByRole("link")).toBeVisible();
  await capture("records-mobile");

  await search.fill("岩屿 后端");
  await expect(rows).toHaveCount(1);
  await search.fill("没有这个岗位");
  await expect(rows).toHaveCount(0);
  await exportButton.click();
  await expect(allJobs).toBeChecked();
  await expect(filteredJobs).toBeDisabled();
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  await button("查看全部岗位").click();
  await expect(rows).toHaveCount(10);
  const oldTitle = "Agent 开发实习生";
  const newTitle = "Agent 平台开发实习生";
  const oldLink = "https://jobs.example/agent";
  const newLink = "https://jobs.example/agent-platform";
  const summary = page.locator(".job-overview");
  const status = field("投递进度");
  const date = field("投递日期");
  const link = field("岗位链接");
  const edited = rows.filter({ has: page.getByText(newTitle, { exact: true }) });

  await test.step("手机上取消更改，原状态、日期和链接保持不变", async () => {
    await button("编辑 · " + oldTitle).click();
    await expect(status).toHaveValue("submitted");
    await expect(date).toHaveValue("2026-12-18");
    await expect(link).toHaveValue(oldLink);
    await date.fill("2026-12-19");
    await capture("record-edit-mobile", true);
    await button("清空日期").click();
    await expect(date).toHaveValue("");
    await date.fill("2026-12-19");
    await button("清空链接").click();
    await expect(link).toHaveValue("");
    await status.selectOption("unknown");
    await expect(date).toBeDisabled();
    await expect(page.getByText(/清空投递日期/)).toBeVisible();
    await status.selectOption("submitted");
    await expect(date).toHaveValue("2026-12-19");
    await button("取消").click();
    await expect(rows.first()).toContainText("2026-12-18");
    await expect(rows.first().getByRole("link")).toHaveAttribute("href", oldLink);
  });

  await test.step("修改同一条已投记录的公司、岗位、日期和链接，刷新后保留", async () => {
    await page.setViewportSize({ width: 1366, height: 900 });
    await button("编辑 · " + oldTitle).click();
    await expect(field("公司名称")).toHaveValue("岩屿智能");
    await expect(date).toHaveValue("2026-12-18");
    await field("公司名称").fill("云湾智能");
    await field("岗位名称").fill(newTitle);
    await date.fill("2026-12-14");
    await link.fill(newLink);
    await expect(exportButton).toBeDisabled();
    await capture("record-edit");
    await button("保存修改").click();
    await expect(button("编辑 · " + newTitle)).toBeVisible();
    await expect(rows.nth(3)).toContainText(newTitle);
    await expect(summary).toContainText("已投递 7 个岗位，涉及 7 家公司");
    await page.reload();
    await expect(rows).toHaveCount(10);
    await expect(edited).toContainText("云湾智能");
    await expect(edited).toContainText("2026-12-14");
    await expect(edited.getByRole("link")).toHaveAttribute("href", newLink);
    await expect(button("编辑 · " + oldTitle)).toHaveCount(0);
  });

  await test.step("在已投筛选下改为待投，清空日期和链接，之后可以重新标为已投", async () => {
    await button("筛选已投").click();
    await button("编辑 · " + newTitle).click();
    await status.selectOption("planned");
    await expect(date).toBeDisabled();
    await link.clear();
    await button("保存修改").click();
    await expect(summary).toContainText("已投递 6 个岗位，涉及 6 家公司");
    await expect(rows).toHaveCount(6);
    await expect(edited).toHaveCount(0);
    await button("筛选待投").click();
    await expect(rows).toHaveCount(3);
    await expect(edited.getByRole("link")).toHaveCount(0);
    await expect(edited).not.toContainText("2026-12-14");
    // 「平台」也命中一个已投和一个进度未知的岗位，只有改过的岗位同时符合两个条件。
    await search.fill("平台");
    await expect(rows).toHaveCount(1);
    await exportButton.click();
    await filteredJobs.check();
    expect((await downloadRecords()).records).toEqual([{
      values: ["云湾智能", newTitle, "待投", null, null], titleLink: null, urlLink: null,
    }]);
    await page.reload();
    await button("编辑 · " + newTitle).click();
    await expect(status).toHaveValue("planned");
    await expect(link).toHaveValue("");
    await status.selectOption("submitted");
    await expect(date).toHaveValue("");
    await date.fill("2026-12-20");
    await link.fill(newLink);
    await button("保存修改").click();
    await expect(summary).toContainText("已投递 7 个岗位，涉及 7 家公司");
    await expect(rows).toHaveCount(10);
    await expect(rows.first()).toContainText(newTitle);
    await expect(rows.first()).toContainText("2026-12-20");
    await expect(rows.first().getByRole("link")).toHaveAttribute("href", newLink);
  });

  await test.step("链接冲突可以直接改，过期页面只能核对新版", async () => {
    await button("编辑 · " + newTitle).click();
    await link.fill("https://jobs.example/cloud");
    await button("保存修改").click();
    await expect(page.getByRole("alert")).toContainText("相同链接");
    await link.fill("https://jobs.example/my-draft");
    await expect(button("保存修改")).toBeEnabled();
    const other = await page.context().newPage();
    try {
      await other.goto("/#jobs");
      await other.getByRole("button", { name: "编辑 · " + newTitle, exact: true }).click();
      await other.getByLabel("投递日期", {exact: true}).fill("2026-12-21");
      await other.getByRole("button", { name: "保存修改" }).click();
      await expect(other.getByText("2026-12-21", {exact: true})).toBeVisible();
      await button("保存修改").click();
      await expect(page.getByRole("alert")).toContainText("2026-12-21");
      await expect(link).toHaveValue("https://jobs.example/my-draft");
      await expect(button("保存修改")).toHaveCount(0);
      await button("关闭并查看最新记录").click();
      await expect(edited).toContainText("2026-12-21");
      await expect(edited.getByRole("link")).toHaveAttribute("href", newLink);
    } finally {
      await other.close();
    }
  });

  await page.setViewportSize({ width: 1280, height: 820 });
  for (let i = 1; i <= 19; i++) {
    const response = await page.request.post("/api/v1/jobs", {
      headers: {"X-InterviewGo": "d1"},
      data: { operation_id: randomUUID(), company: "合成数据", title: "研发岗 " + i, applied_on: null },
    });
    expect(response.ok()).toBeTruthy();
  }
  await button("更多").click();
  await button("刷新工作台").click();
  await expect(rows).toHaveCount(25);
  await order.selectOption("recent");
  await expect(rows.first()).toContainText("研发岗 19");
  await button("下一页").click();
  await expect(rows).toHaveCount(4);
  await search.fill("研发岗");
  await expect(rows).toHaveCount(19);
  await search.clear();
  await expect(rows).toHaveCount(25);
  await button("下一页").click();
  await button("上一页").click();
  await expect(rows).toHaveCount(25);

  const full = await test.step("从筛选结果第二页下载全部，保留最新日期和两个原生超链接", async () => {
    await button("筛选已投").click();
    await button("下一页").click();
    await expect(rows).toHaveCount(1);
    await exportButton.click();
    await expect(allJobs).toBeChecked();
    const file = await downloadRecords();
    const all = file.records;
    expect(all).toHaveLength(29);
    expect(all.filter(row => row.values[2] === "待投")).toHaveLength(2);
    expect(all.filter(row => row.values[2] === "进度未知")).toHaveLength(1);
    expect(all).toContainEqual({
      values: ["云湾智能", newTitle, "已投", "2026-12-21", newLink],
      titleLink: newLink, urlLink: newLink,
    });
    expect(all.some(row => row.values[1] === oldTitle)).toBe(false);
    await expect(rows).toHaveCount(1);
    return file;
  });

  await test.step("下载失败后保留选择，重试时导出全部分页的筛选结果", async () => {
    await exportButton.click();
    await filteredJobs.check();
    await page.route("**/api/v1/exports/excel", route => route.fulfill({
      status: 500, json: { detail: "模拟导出失败" },
    }), { times: 1 });
    await button("确认下载").click();
    await expect(dialog.getByRole("alert")).toBeVisible();
    await expect(filteredJobs).toBeChecked();
    const { records: filtered } = await downloadRecords();
    expect(filtered).toHaveLength(26);
    expect(filtered).toEqual(full.records.filter(row => row.values[2] === "已投"));
  });

  await test.step("本工作区导出的文件改名再上传，不生成草稿或请求模型授权", async () => {
    await button("投递表").click();
    const upload = page.waitForResponse("**/api/v1/imports");
    await page.locator("#excel-file").setInputFiles({
      name: "改过文件名的备份.xlsx",
      mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      buffer: full.buffer,
    });
    expect(await (await upload).json()).toEqual({ exported_jobs: 29 });
    await expect(page.getByText(/这是本工作区导出的文件/)).toBeVisible();
    await expect(page.getByText(/未新增或覆盖记录/)).toBeVisible();
    await expect(preview).toHaveCount(0);
    await expect(button("仅本机核对")).toHaveCount(0);
    await button("返回工作台").click();
    await expect(button("筛选全部")).toContainText("29");
  });

  await test.step("确认下载时重新读取已保存数据，包括打开弹窗后才写入的岗位", async () => {
    await exportButton.click();
    await expect(dialog).toContainText("29 个岗位");
    const saved = await page.request.post("/api/v1/jobs", {
      headers: { "X-InterviewGo": "d1" },
      data: { operation_id: randomUUID(), company: "星海", title: "新增研发岗", applied_on: "2026-12-24" },
    });
    expect(saved.ok()).toBeTruthy();
    const { records } = await downloadRecords();
    expect(records).toHaveLength(30);
    expect(records[0].values).toEqual(["星海", "新增研发岗", "已投", "2026-12-24", null]);
    await expect(page.getByText(/已开始下载，包含 30 个岗位/)).toBeVisible();
  });
});
