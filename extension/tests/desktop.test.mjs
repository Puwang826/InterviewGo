import assert from "node:assert/strict";
import { test } from "node:test";
import { setImmediate as settle } from "node:timers/promises";
import { installDesktop } from "../desktop.js";

const port = 18316;
const base = "ws://127.0.0.1:18316/api/v1/bridge/";
const token = "x".repeat(43);
const saved = { desktopOnly: true, port, token };
const metadata = { id: "0".repeat(32), kind: "listing" };
const grants = { origins: ["https://*/*", "http://*/*"] };

async function worker(t, { allowed = true, session, delay } = {}) {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const sockets = [], requests = [], reads = [], titles = [], badges = [];
  const storage = { interviewgo: session };
  let remove;
  class Socket {
    static OPEN = 1;
    readyState = 0;
    sent = [];
    constructor(url) { this.url = url; sockets.push(this); }
    open() { this.readyState = 1; this.onopen?.(); }
    receive(value) { return this.onmessage?.({ data: typeof value === "string" ? value : JSON.stringify(value) }); }
    send(data) { this.sent.push(data); }
    close() {
      if (this.readyState === 3) return;
      this.readyState = 3;
      this.onclose?.();
    }
  }
  globalThis.WebSocket = Socket;
  globalThis.chrome = {
    action: {
      setBadgeText: async ({ text }) => badges.push(text),
      setTitle: async ({ title }) => titles.push(title)
    },
    permissions: {
      request: async sites => { requests.push(sites); return allowed; },
      contains: async sites => allowed && JSON.stringify(sites) === JSON.stringify(grants),
      onRemoved: { addListener(fn) { remove = fn; } }
    },
    storage: { session: {
      get: async () => structuredClone(storage),
      set: async value => Object.assign(storage, value),
      remove: async key => delete storage[key]
    } }
  };
  const bridge = installDesktop(port, selected => {
    assert.equal(selected, port);
    return async request => {
      reads.push(request);
      if (delay) await delay;
      return { id: request.id, kind: request.kind, ok: true };
    };
  });
  await settle();
  return { bridge, sockets, reads, requests, titles, badges, storage,
    remove() { allowed = false; remove(grants); } };
}

test("只有本人点击才申请普通网页权限，拒绝后无连接或读页", async t => {
  const { bridge, sockets, reads, requests } = await worker(t, { allowed: false });
  assert.deepEqual(requests, []);
  await bridge.connect(true);
  assert.deepEqual(requests, [grants]);
  assert.deepEqual([sockets, reads], [[], []]);
});

test("图标显示四位数字，确认前不存凭据，确认后只建立读页通道", async t => {
  const { bridge, sockets, reads, storage, badges, titles } = await worker(t);
  await bridge.connect(true);
  const [pending] = sockets;
  assert.equal(pending.url, base + "connect");
  pending.open();
  await pending.receive({ code: "0082" });
  await pending.receive({ waiting: true });
  assert.equal(badges.at(-1), "0082");
  assert.ok(titles.at(-1).includes("0082"));
  assert.equal(storage.interviewgo, undefined);
  assert.deepEqual(pending.sent, []);
  await pending.receive({ token });
  const reader = sockets[1];
  assert.equal(reader.url, base + "desktop");
  assert.equal(pending.readyState, 3);
  assert.deepEqual(storage.interviewgo, saved);
  assert.equal(bridge.ready(), false);
  reader.open();
  await reader.receive(metadata);
  assert.deepEqual(reader.sent, [token]);
  await reader.receive("ready");
  assert.equal(bridge.ready(), true);
  assert.equal(badges.at(-1), "");
  assert.equal(JSON.stringify(titles).includes(token), false);
  assert.deepEqual(reads, []);
  reader.close();
  assert.equal(bridge.ready(), false);
  assert.equal(storage.interviewgo, undefined);
});

test("重连和过期均丢弃旧授权，旧会话不能恢复", async t => {
  const { bridge, sockets, storage } = await worker(t, { session: { port, token } });
  assert.equal(sockets.length, 0);
  await bridge.connect(true);
  await sockets[0].receive({ code: "1122" });
  await bridge.connect(true);
  await sockets[0].receive({ token });
  assert.equal(sockets.length, 2);
  await sockets[1].receive({ code: "0123" });
  t.mock.timers.tick(65001);
  await sockets[1].receive({ token });
  assert.equal(sockets.length, 2);
  assert.equal(storage.interviewgo, undefined);
  assert.ok(sockets.every(socket => socket.readyState === 3));
});

test("恢复同端口的桌宠会话，静默心跳，只接收结构、核对和主动单栏读取", async t => {
  const { bridge, sockets: [reader], requests, reads } = await worker(t, { session: saved });
  assert.deepEqual(requests, []);
  reader.open();
  await reader.receive("ready");
  assert.equal(bridge.ready(), true);
  for (const malformed of ["save", "help", "ready", "ping", "null", { kind: "jobs" },
    { ...metadata, extra: "not allowed" }, { ...metadata, kind: "submit" }, {...metadata, kind:"jobs"},
    { ...metadata, kind: "jd", page: metadata.id, index: 12 },
    { ...metadata, kind: "form", page: metadata.id, index: 0 },
    { ...metadata, kind: "value", page: metadata.id, index: 0 },
    { ...metadata, kind: "value", page: metadata.id, index: 321 },
    { ...metadata, kind: "check", page: metadata.id, index: 1 }]) {
    await reader.receive(malformed);
  }
  t.mock.timers.tick(40000);
  assert.deepEqual(reader.sent, [token, "ping", "ping"]);
  assert.deepEqual(reads, []);
  const valid = [metadata, {...metadata, kind:"application"}, {...metadata, kind:"anchor"},
    {id:"b".repeat(32), page:metadata.id, kind:"check", index:0},
    {id:"c".repeat(32), page:metadata.id, kind:"value", index:320}];
  for (const request of valid) {
    await reader.receive(request);
    await settle();
    assert.deepEqual(JSON.parse(reader.sent.at(-1)), { id:request.id, kind:request.kind, ok:true });
  }
  assert.deepEqual(reads, valid);
});

test("撤销网站权限会断开桌宠并丢弃尚未返回的结果", async t => {
  const delayed = Promise.withResolvers();
  const { bridge, sockets: [reader], reads, remove, storage } =
    await worker(t, { session: saved, delay: delayed.promise });
  reader.open();
  await reader.receive("ready");
  await reader.receive(metadata);
  await settle();
  assert.equal(reads.length, 1);
  remove();
  delayed.resolve();
  await settle();
  assert.equal(bridge.ready(), false);
  assert.equal(storage.interviewgo, undefined);
  assert.deepEqual(reader.sent, [token]);
});
