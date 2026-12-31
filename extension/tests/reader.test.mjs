import assert from "node:assert/strict";
import { test } from "node:test";
import { inspectPage } from "../page.mjs";
import { createReader } from "../reader.mjs";

const url = "https://jobs.example/detail";
const listing = { id: "a".repeat(32), kind: "listing" };
const application = { id: "b".repeat(32), kind: "application" };
const check = { id: "c".repeat(32), kind: "check", page: application.id, index: 0 };
const value = { ...check, id:"d".repeat(32), kind:"value", index:2 };
const nodes = [
  { id:1, path:"1", kind:"title", text:"申请表" },
  { id:2, path:"2.1", kind:"textarea", text:"", max:500 }
];

function setup(t) {
  const old = globalThis.chrome;
  t.after(() => { globalThis.chrome = old; });
  const state = {
    win: {type:"normal", state:"normal", id:7},
    tab: {id:10, windowId:7, url},
    data: { url, snapshot:"网页原始指纹", documentStart:10, nodes:structuredClone(nodes),
      truncated:false, value:"已授权的经历" },
    calls: [], read:createReader(18316)
  };
  globalThis.chrome = {
    windows: { async getLastFocused(options) {
      assert.deepEqual(options, {windowTypes:["normal"]});
      return state.win;
    } },
    tabs: { async query(options) {
      assert.deepEqual(options, {windowId:state.win.id, active:true});
      return [state.tab];
    } },
    scripting: { async executeScript({target, func, args}) {
      state.calls.push(args);
      assert.deepEqual(target, {tabId:state.tab.id, frameIds:[0]});
      assert.equal(func, inspectPage);
      const result = structuredClone(state.data);
      if (state.duringRead) await state.duringRead();
      return [{result}];
    } }
  };
  return state;
}

test("顶层结构只回传规定字段，核对不带原文，单栏取值才返回指定的经历", async t => {
  const s = setup(t);
  s.data.nodes[1].value = "不可夹带";
  s.data.nodes[1].url = url;
  assert.deepEqual(s.calls, []);
  const packet = await s.read(application);
  assert.deepEqual(packet, {...application, host:"jobs.example", url, nodes, truncated:false});
  assert.deepEqual(await s.read(check), {id:check.id, kind:"check", ok:true});
  assert.deepEqual(await s.read(value), {id:value.id, kind:"value", value:s.data.value});
  assert.deepEqual(s.calls.map(c => c.slice(0, 2)),
    [["application",0],["application",0],["application",2]]);
  assert.equal(s.calls[0][2], null);
  assert.deepEqual(s.calls[2][2], {snapshot:s.data.snapshot, documentStart:10});
});

test("进度记录不传网页正文，收藏与进度均没有单栏取值能力", async t => {
  const s = setup(t);
  for (const kind of ["listing", "anchor"]) {
    const packet = await s.read({...listing, kind});
    if (kind === "anchor") assert.deepEqual(packet.nodes, []);
    assert.equal((await s.read({...value, page:listing.id})).error, "changed");
    assert.equal((await s.read({...check, page:listing.id})).ok, true);
  }
  assert.equal(s.calls.every(args => args[1] === 0), true);
});

test("拒绝工作台、私密和最小化窗口，不回退到其他标签", async t => {
  const s = setup(t);
  s.tab.url = "http://localhost:18316/";
  assert.deepEqual(await s.read(listing), { ...listing, error:"workbench" });
  s.tab.url = "edge://settings";
  assert.equal((await s.read(listing)).error, "unavailable");
  s.tab.url = undefined;
  assert.equal((await s.read(listing)).error, "denied");
  s.tab.url = url;
  s.win.incognito = true;
  assert.equal((await s.read(listing)).error, "unavailable");
  s.win.incognito = false;
  s.win.state = "minimized";
  assert.equal((await s.read(listing)).error, "unavailable");
  assert.deepEqual(s.calls, []);
});

test("空页面允许手动补充，静态地址与链接不能夹带工作台或个人参数", async t => {
  const s = setup(t);
  s.data.url = s.tab.url = url + "?token=sample";
  s.data.nodes = [];
  assert.deepEqual(await s.read(listing), {...listing, host:"jobs.example", url:"", nodes:[], truncated:false});
  s.data.nodes = ["http://127.0.0.1:18316/",url+"?code=demo",url+"?id=1#details"].map((href,i) =>
    ({id:i+1,path:String(i+1),kind:"link",text:"详情",url:href}));
  const packet = await s.read(listing);
  assert.deepEqual(packet.nodes.map(item => item.url), [undefined, undefined, url+"?id=1#details"]);
  assert.doesNotMatch(JSON.stringify(packet), /token|code=|127\.0\.0\.1/);
});

test("非控件、过期凭据、被替换的任务和错误的核对序号不得发起读取", async t => {
  t.mock.timers.enable({ apis:["Date","setTimeout"], now:1000000 });
  const s = setup(t);
  assert.equal((await s.read(check)).error, "changed");
  await s.read(application);
  for (const index of [-1,0,"2",1,3]) assert.equal((await s.read({...value,index})).error, "changed");
  assert.equal((await s.read({...check,index:2})).error, "changed");
  await s.read(listing);
  assert.equal((await s.read(value)).error, "changed");
  t.mock.timers.tick(300001);
  assert.equal((await s.read({...check, page:listing.id})).error, "changed");
  assert.equal(s.calls.length, 2);
});

test("核对时暂离原标签、最小化或切至工作台均不读其它网页，原样切回可再核对", async t => {
  const s = setup(t);
  await s.read(application);
  const original = {...s.tab};
  const win = {...s.win};
  for (const leave of [
    () => { s.win.id = 22; s.tab.windowId = 22; },
    () => { s.win.state = "minimized"; },
    () => { s.tab.id++; },
    () => { s.tab.id++; s.tab.url = "https://other.example/apply"; },
    () => { s.tab.id++; s.tab.url = "http://127.0.0.1:18316/"; },
    () => { s.tab.id++; s.tab.url = undefined; }
  ]) {
    const before = s.calls.length;
    leave();
    assert.deepEqual(await s.read(check), {id:check.id, kind:"check", error:"away"});
    assert.equal(s.calls.length, before);
    s.tab = {...original};
    s.win = {...win};
    assert.deepEqual(await s.read(check), {id:check.id, kind:"check", ok:true});
    assert.equal(s.calls.length, before + 1);
    assert.deepEqual(s.calls.at(-1)[2], {snapshot:s.data.snapshot, documentStart:10});
  }
});

test("原页面核对执行中切走不放行，回来后仍要核对原始快照", async t => {
  const s = setup(t);
  await s.read(application);
  s.duringRead = () => { s.tab.id++; };
  assert.deepEqual(await s.read(check), {id:check.id, kind:"check", error:"away"});
  s.duringRead = null;
  s.tab.id--;
  const previous = s.data.snapshot;
  s.data.snapshot = "回到原标签时已切换岗位";
  assert.equal((await s.read(check)).error, "changed");
  s.data.snapshot = previous;
  assert.equal((await s.read(check)).error, "changed");
  assert.equal(s.calls.length, 3);
});

test("暂离不延长原五分钟期限，过期或新任务替代后旧标签不再可恢复", async t => {
  t.mock.timers.enable({apis:["Date","setTimeout"], now:1000000});
  const s = setup(t);
  await s.read(application);
  t.mock.timers.tick(299999);
  s.tab.id++;
  assert.equal((await s.read(check)).error, "away");
  s.tab.id--;
  t.mock.timers.tick(2);
  assert.equal((await s.read(check)).error, "changed");
  assert.equal(s.calls.length, 1);
  await s.read(application);
  s.tab.id++;
  assert.equal((await s.read(check)).error, "away");
  s.tab.id--;
  await s.read(listing);
  assert.equal((await s.read(check)).error, "changed");
  assert.equal((await s.read({...check, page:listing.id})).ok, true);
});

test("原标签改网址、文档或同网址换岗后恢复原内容也不能继续", async t => {
  const s = setup(t);
  for (const mutate of [
    s => { s.tab.url += "/other"; },
    s => { s.data.documentStart++; },
    s => { s.data.snapshot = "同地址新岗位"; }
  ]) {
    s.data.url = s.tab.url;
    await s.read(application);
    const previous = structuredClone({tab:s.tab, data:s.data});
    mutate(s);
    assert.deepEqual(await s.read(check), {id:check.id, kind:"check", error:"changed"});
    Object.assign(s,previous);
    assert.equal((await s.read(value)).error, "changed");
  }
});

test("暂离特例只处理核对请求，单栏取值不能绕过当前标签限制", async t => {
  const s = setup(t);
  await s.read(application);
  s.tab.id++;
  assert.equal((await s.read(check)).error, "away");
  assert.equal((await s.read(value)).error, "changed");
  s.tab.id--;
  assert.equal((await s.read(check)).error, "changed");
  assert.equal(s.calls.length, 1);
});

test("注入期间切换活动标签或新动作抢先完成，旧读取不返回", async t => {
  const s = setup(t);
  s.duringRead = () => { s.tab.id++; };
  assert.equal((await s.read(listing)).error, "changed");
  s.duringRead = async () => {
    s.duringRead = null;
    assert.ok((await s.read(application)).nodes);
  };
  assert.equal((await s.read(listing)).error, "changed");
  assert.equal((await s.read(check)).ok, true);
});

test("UTF-8 容量检查和字段长度超限都不静默截断", async t => {
  const s = setup(t);
  await s.read(application);
  s.data.value = "a".repeat(3501);
  assert.equal((await s.read(value)).error, "large");
  s.data.value = "";
  assert.equal((await s.read(value)).error, "missing");
  assert.equal((await s.read(check)).ok, true);
  s.data.nodes = Array(40).fill({...nodes[0], text:"岗".repeat(1000)});
  assert.equal((await s.read(listing)).error, "large");
});
