import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { createServer } from "node:http";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

test.use({ baseURL: "http://127.0.0.1:18309" });

test("仅粘贴密钥进入工作台，授权识别、两种更正和关联重复行", async ({ page }, testInfo) => {
  test.setTimeout(65000);
  const calls: string[] = [];
  const correction = "岗位改成后端研发";
  const server = createServer(async (req, res) => {
    let body = "";
    req.setEncoding("utf8");
    for await (const chunk of req) body += chunk;
    const { messages } = JSON.parse(body);
    const text = messages[1].content;
    calls.push(text);
    if (req.headers.authorization || req.url !== "/v1/chat/completions") {
      res.writeHead(400).end();
      return;
    }
    const fields = text === correction ? { changes: { title: "后端研发" } } : {
      header_row: 2, mapping: { company: "A", title: "B", status: "C", applied_on: "D", url: "E" },
    };
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ choices: [{ message: { content: JSON.stringify(fields) } }] }));
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    const endpoint = server.address();
    if (!endpoint || typeof endpoint === "string") throw new Error("本机模拟服务未就绪");
    const button = (name: string) => page.getByRole("button", { name, exact: true });
    const label = (name: string) => page.getByLabel(name, { exact: true });
    const capture = async (name: string) => {
      await page.mouse.move(1, 1);
      await page.screenshot({path: testInfo.outputPath(name + ".png"), animations: "disabled"});
    };
    const source = resolve("../docs/development/assets/d2-sample.xlsx");
    const table = page.getByRole("table", {name:"Excel 导入预览"});
    await page.goto("/");
    await label("DeepSeek 密钥").fill("synthetic-demo");
    const remember = label("在这台电脑上记住密钥");
    if (await remember.count()) await remember.uncheck();
    await button("保存并进入").click();
    await button("更多").click();
    await button("模型设置").click();
    const settings = await (await page.request.get("/api/v1/settings")).json();
    const preset = settings.presets.find((p: {id: string}) => p.id === "deepseek");
    expect(settings.profile).toMatchObject({
      name: "DeepSeek", model: preset.model, base_url: preset.base_url, has_key: true, persistent: false,
    });
    await expect(button("更换密钥")).toBeVisible();
    await button("更换密钥").click();
    await expect(label("DeepSeek 密钥")).toHaveValue("");
    await expect(page.getByLabel("接口地址")).toHaveCount(0);
    await button("新增配置").click();
    await page.getByText("自定义", {exact: true}).click();
    await label("接口地址").fill("http://127.0.0.1:" + endpoint.port + "/v1");
    await label("模型名称").fill("local-chat");
    await button("保存配置").click();
    await button("切换使用").click();
    await label("一句话记投递").fill("刚投了星舟的后端开发。");
    await expect(page.locator(".composer")).toContainText("local-chat");
    await label("一句话记投递").clear();
    const manual = await page.request.post("/api/v1/jobs", {
      headers: {"X-InterviewGo":"d1"},
      data: {operation_id: randomUUID(), company:"星舟", title:"算法实习", applied_on:"2025-09-01"},
    });
    expect(manual.ok()).toBeTruthy();
    await button("投递").click();
    await button("投递表").click();
    await page.locator("#excel-file").setInputFiles(source);
    await label("工作表").click();
    await page.getByRole("option", { name: "秋招", exact: true }).click();
    await page.getByText("查看将发送的内容", {exact: true}).click();
    await expect(page.locator(".import-sample").first()).toContainText("公司名称");
    await expect(table).toHaveCount(0);
    expect(calls).toEqual([]);
    await capture("consent");
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    await page.setViewportSize({width:1280,height:720});
    await button("同意并识别").click();
    await expect(page.getByText(/已按模型识别的表头生成草稿/)).toBeVisible();
    expect(calls).toHaveLength(1);
    expect(JSON.parse(calls[0]).headers[0].row).toBe(2);
    expect(calls[0]).not.toMatch(/星舟|后端开发|秋招|jobs.example/);

    await button("编辑第 9 行").click();
    await label("公司名称").fill("青柚");
    await label("投递进度").selectOption("submitted");
    await button("更新草稿").click();
    await expect(table).toContainText("青柚");
    await button("编辑第 3 行").click();
    await button("一句话更正").click();
    await label("更正说明").fill(correction);
    await button("生成修改建议").click();
    await expect(button("应用到草稿")).toBeEnabled();
    await expect(table).not.toContainText("后端研发");
    await capture("correction");
    await button("应用到草稿").click();
    await expect(table).toContainText("后端研发");
    await button("核对第 4 行").click();
    await expect(page.getByRole("dialog")).toContainText("2025-09-01");
    await capture("compare");
    await page.setViewportSize({width:390,height:844});
    expect(await page.getByRole("dialog").evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
    await capture("compare-mobile");
    await page.setViewportSize({width:1280,height:720});
    await button("跳过此行").click();
    await button("恢复第 4 行").click();
    await button("撤销跳过").click();
    await button("核对第 4 行").click();
    await button("关联已有记录").click();
    for (const n of [3,4,9]) await label("选择第 " + n + " 行").check();
    await button("保存所选").click();
    await expect(page.getByText(/已关联 1 行，原记录保持不变/)).toBeVisible();
    const after = await (await page.request.get("/api/v1/workspace")).json();
    expect(after.jobs).toHaveLength(3);
    expect(after.jobs).toContainEqual(expect.objectContaining({title:"算法实习",applied_on:"2025-09-01"}));
    await page.reload();
    await button("投递").click();
    await button("继续核对").click();
    await expect(table).toContainText("后端研发");
    await expect(button("同意并识别")).toHaveCount(0);
    expect(calls).toEqual([calls[0], correction]);
  } finally {
    server.close();
    server.closeAllConnections();
  }
});
