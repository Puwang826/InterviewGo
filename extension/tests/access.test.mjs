import assert from "node:assert/strict";
import { test } from "node:test";
import { accessHint, activeTab, isWorkbench, localAddress, readPage } from "../access.mjs";
import { inspectPage } from "../page.mjs";

function browser(t, chrome) {
  const old = globalThis.chrome;
  globalThis.chrome = chrome;
  t.after(() => { globalThis.chrome = old; });
}

test("工作台按规范化后的回环地址和配对端口识别，其他端口仍可用", () => {
  for (const host of ["localhost", "LOCALHOST.", "127.0.0.1", "127.1", "[::1]", "[::ffff:127.0.0.1]"]) {
    const url = "http://" + host + ":8000/?any#where";
    assert.equal(isWorkbench(url), true);
    assert.equal(isWorkbench(url, 18316), false);
    assert.match(accessHint({id: 1, url}), /工作台/);
    assert.equal(localAddress(url), "");
    assert.equal(localAddress(url, 18316), "");
  }
  for (const url of [
    "http://127.0.0.1:39873/detail", "https://localhost.example:8000/",
    "https://127.0.0.1.example:8000/", "https://jobs.example/localhost:8000",
    "http://localhost:8000@jobs.example/", "not a URL", undefined
  ]) assert.equal(isWorkbench(url), false);
  assert.equal(isWorkbench("http://127.0.0.1/", 80), true);
  assert.equal(isWorkbench("http://localhost:18316/", 18316), true);
  assert.equal(localAddress("http://localhost:18316/", 18316), "");
  assert.equal(localAddress("http://127.0.0.1:45678/", 18316), "http://127.0.0.1:45678/");
});

test("工作台所有动作注入前即停止，跳转到工作台的旧结果也不返回", async t => {
  const workbench = "http://127.0.0.1:18316/";
  let calls = 0;
  browser(t, { scripting: { async executeScript() {
    calls++;
    return [{ result: { url: workbench, nodes: [{ text: "本机清单中的首行" }] } }];
  } } });
  for (const mode of ["listing", "application", "anchor"]) {
    const reply = await readPage({tabId: 1, url: workbench}, mode, 0, 18316);
    assert.equal(reply.blocked, true);
    assert.match(reply.error, /工作台/);
  }
  assert.equal(calls, 0);
  const redirected = await readPage({tabId: 1, url: "https://jobs.example/"}, "listing", 0, 18316);
  assert.equal(calls, 1);
  assert.equal(redirected.blocked, true);
  assert.equal(redirected.result, undefined);
});

test("只查询指定窗口的唯一活动标签，失效时不选用其他窗口", async t => {
  const tab = { id: 9, windowId: 7 };
  const calls = [];
  let tabs = [tab];
  browser(t, { tabs: { async query(options) { calls.push(options); return tabs; } } });
  assert.deepEqual(await activeTab(-1), {});
  assert.deepEqual(await activeTab(undefined), {});
  assert.equal(calls.length, 0);
  assert.deepEqual(await activeTab(7), tab);
  assert.deepEqual(calls, [{active:true, windowId:7}]);
  assert.deepEqual(await activeTab(8), {});
  tabs = [tab, {id:22, windowId:7}];
  assert.deepEqual(await activeTab(7), {});
  tabs = [];
  assert.deepEqual(await activeTab(7), {});
});

test("区分受限页面、授权、脚本空结果和有效内容，提示中不带原始网址或错误", async t => {
  const url = "https://jobs.example/detail?token=demo-value";
  const calls = [];
  let data;
  browser(t, { scripting: { async executeScript(options) {
    calls.push(options);
    if (data === undefined) throw Error("Cannot access contents of " + url);
    return data;
  } } });
  const target = {tabId: 1};
  assert.match(accessHint({id:1}), /当前页未授权/);
  assert.match((await readPage({}, "listing", 0)).error, /标签页/);
  assert.match((await readPage({...target, url:"edge://settings/"}, "listing", 0)).error, /不支持/);
  assert.equal(calls.length, 0);
  const denied = await readPage(target, "listing", 0);
  assert.match(denied.error, /未授权.*工具栏/);
  const blocked = await readPage({...target, url}, "application", 0);
  assert.match(blocked.error, /访问权限/);
  assert.doesNotMatch(denied.error + blocked.error, /jobs\.example|demo-value|Cannot access/);
  data = [{frameId:0}];
  assert.match((await readPage(target, "anchor", 0)).error, /未返回/);
  const result = {url, nodes:[]};
  data = [{frameId:0, result}];
  assert.deepEqual(await readPage(target, "listing", 0), {result});
  assert.deepEqual(calls.map(call => call.args), [["listing",0,null,""],["application",0,null,url],
    ["anchor",0,null,""],["listing",0,null,""]]);
  for (const call of calls) {
    assert.deepEqual(call.target, { tabId:1, frameIds:[0] });
    assert.equal(call.func, inspectPage);
  }
});
