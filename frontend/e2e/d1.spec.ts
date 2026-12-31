import { once } from "node:events";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { expect, test } from "@playwright/test";

const probe = "我已经投了星舟的后端开发。";
const direct = "刚投了星舟的后端开发。";
const ambiguous = "我投了星舟。";

// 让真正的本机后端发起请求。只模拟模型端，测试不依赖外部服务或真实凭据。
async function localModel() {
  const calls: string[] = [];
  const server = createServer(async (request, response) => {
    const index = calls.push("意外请求") - 1;
    try {
      if (request.method !== "POST" || request.url !== "/v1/chat/completions") {
        response.writeHead(404).end();
        return;
      }
      let raw = "";
      request.setEncoding("utf8");
      for await (const chunk of request) raw += chunk;
      const { model, messages, stream } = JSON.parse(raw);
      const text = messages[1].content;
      if (request.headers.authorization || model !== "local-chat" || stream !== false
        || messages.length !== 2 || messages[0].role !== "system" || messages[1].role !== "user"
        || ![probe, direct, ambiguous].includes(text)) {
        response.writeHead(400).end();
        return;
      }
      calls[index] = text;
      const content = JSON.stringify({
        company: "星舟", title: text === ambiguous ? null : "后端开发", submitted: true, applied_on: null,
      });
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end(JSON.stringify({ choices: [{ message: { role: "assistant", content } }] }));
    } catch {
      response.writeHead(400).end();
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("本机模拟接口未启动");
  return { server, calls, base_url: `http://127.0.0.1:${address.port}/v1` };
}

test("首次配置、记录和核对投递、找回资料，只有显式请求才调用模型", async ({ page }, testInfo) => {
  const { server, calls, base_url } = await localModel();
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const composer = page.getByLabel("一句话记投递");
  const jobs = page.getByRole("table", {name: "岗位清单"});
  const capture = async (name: string) => {
    await page.mouse.move(1, 1);
    await page.evaluate(() => {
      if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
      window.getSelection()?.removeAllRanges();
      window.scrollTo(0, 0);
    });
    await page.screenshot({
      path: testInfo.outputPath(name + ".png"), fullPage: true, animations: "disabled", caret: "hide",
    });
  };

  try {
    await test.step("预设切换不沿用密钥，测试只发模拟样例，不创建投递", async () => {
      await page.goto("/");
      await expect(button("保存并进入")).toBeVisible();
      await expect(composer).toHaveCount(0);
      await capture("setup");
      await page.setViewportSize({width:390,height:844});
      await expect(button("保存并进入")).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
      await capture("setup-mobile");
      await page.setViewportSize({width:1280,height:720});
      const key = page.getByLabel("DeepSeek 密钥", { exact: true });
      await expect(page.locator(".setup-form input:visible:not([type=radio]):not([type=checkbox])")).toHaveCount(1);
      await expect(page.getByLabel("接口地址")).toHaveCount(0);
      await expect(page.getByLabel("模型名称")).toHaveCount(0);
      await expect(page.getByRole("link",{name:"去获取密钥"})).toHaveAttribute("href","https://platform.deepseek.com/api_keys");
      await page.getByText("怎么找到密钥？").click();
      await expect(page.getByText(/创建 API key/)).toBeVisible();
      await expect(key).toHaveAttribute("type", "password");
      await key.fill("synthetic-only");
      await page.getByText("自定义", { exact: true }).click();
      await expect(page.getByRole("radio", { name: "自定义" })).toBeChecked();
      await expect(page.locator("#key")).toHaveValue("");
      await page.getByText("粘贴 JSON").click();
      const config = { base_url, model: "local-chat" };
      await page.getByLabel("配置 JSON").fill(JSON.stringify(config));
      await button("填入配置").click();
      await expect(page.getByLabel("接口地址")).toHaveValue(base_url);
      await expect(page.getByLabel("模型名称")).toHaveValue(config.model);
      expect(calls).toEqual([]);
      await page.getByText("高级设置",{exact:true}).click();
      await button("测试连接").click();
      await expect(page.getByRole("status")).toContainText("连接成功");
      expect(calls).toEqual([probe]);
      const settings = await page.request.get("/api/v1/settings");
      expect((await settings.json()).profile).toBeNull();
      await button("保存并进入").click();
      await expect(page.getByRole("heading", { name: "今天想做什么？" })).toBeVisible();
      await capture("empty");
      await button("投递").click();
      await expect(page.getByText(/还没有投递记录/)).toBeVisible();
      await button("回到首页").click();
      await button("更多").press("ArrowDown");
      await expect(button("模型设置")).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(button("更多")).toBeFocused();
      await expect(button("模型设置")).toBeHidden();
      await button("更多").click();
      await button("模型设置").click();
      await expect(page.getByLabel("接口地址")).toHaveCount(0);
      await page.getByText("高级设置", {exact:true}).click();
      await expect(page.getByLabel("接口地址")).toHaveValue(base_url);
      await button("返回工作台").click();
      await expect(composer).toBeVisible();
      expect(calls).toEqual([probe]);
    });

    await test.step("一句话直接记录，同公司手动添加另一岗位并改名", async () => {
      await composer.fill(direct);
      await button("发送").click();
      await expect(button("编辑 · 后端开发")).toBeVisible();
      await button("回到首页").click();
      await expect(composer).toHaveValue("");
      await button("投递").click();
      await expect(jobs.getByText("已投", { exact: true })).toHaveCount(1);
      await button("新增投递").click();
      await page.getByLabel("公司名称").fill("星舟");
      await page.getByLabel("岗位名称").fill("算法实习");
      await page.getByLabel("投递日期", {exact: true}).fill("2026-10-13");
      await button("保存投递").click();
      await button("编辑 · 算法实习").click();
      await page.getByLabel("岗位名称", {exact: true}).fill("算法工程师实习");
      await button("保存修改").click();
      await expect(button("编辑 · 算法工程师实习")).toBeVisible();
      const renamed = jobs.getByRole("row").filter({hasText: "算法工程师实习"});
      await expect(renamed).toContainText("星舟");
      await expect(renamed).toContainText("2026-10-13");
      expect(calls).toEqual([probe, direct]);
    });

    await test.step("只报公司时先核对，刷新和确认不重发、不重复计数", async () => {
      await button("回到首页").click();
      await composer.fill(ambiguous);
      await button("发送").click();
      await expect(page.getByRole("radio")).toHaveCount(2);
      await expect(button("确认已投")).toBeDisabled();
      await page.reload();
      await page.getByRole("radio", { name: /算法工程师实习/ }).check();
      await button("确认已投").click();
      await expect(page.getByRole("status")).toContainText("星舟 · 算法工程师实习");
      await expect(jobs.getByText("已投", { exact: true })).toHaveCount(2);
      expect(calls).toEqual([probe, direct, ambiguous]);
      await button("关闭提示").click();
      await capture("workspace");
      await page.setViewportSize({ width: 390, height: 844 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
      await capture("mobile");
    });

    await test.step("手机宽度下上传两类原件，刷新后逐字节核对下载内容", async () => {
      const files = [
        { kind: "resume", name: "简历.md", mimeType: "text/markdown", buffer: Buffer.from("# 合成简历") },
        { kind: "material", name: "复习笔记.txt", mimeType: "text/plain", buffer: Buffer.from("面试复习资料") },
      ];
      const link = (name: string) => page.getByRole("link", { name: "下载 · " + name });
      for (const { kind, ...file } of files) {
        await page.locator("#" + kind + "-file").setInputFiles(file);
        await expect(link(file.name)).toBeVisible();
      }
      await page.reload();
      await button("资料库").click();
      for (const file of files) {
        const pending = page.waitForEvent("download");
        await link(file.name).click();
        const download = await pending;
        expect(download.suggestedFilename()).toBe(file.name);
        expect(await readFile(await download.path())).toEqual(file.buffer);
      }
      await button("投递").click();
      await expect(jobs.getByText("已投", { exact: true })).toHaveCount(2);
      expect(calls).toEqual([probe, direct, ambiguous]);
    });
  } finally {
    server.close();
    server.closeAllConnections();
  }
});
