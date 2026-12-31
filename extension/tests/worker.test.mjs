import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

test("扩展使用模块后台，不声明侧栏、弹窗、自动页面脚本或标签页权限", () => {
  const manifest = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url), "utf8"));
  assert.deepEqual(manifest.background, { service_worker: "worker.js", type: "module" });
  assert.deepEqual(manifest.permissions.sort(), ["scripting", "storage"]);
  assert.deepEqual(manifest.host_permissions, ["http://127.0.0.1/*"]);
  assert.deepEqual(manifest.optional_host_permissions, ["https://*/*", "http://*/*"]);
  assert.equal(manifest.action.default_popup, undefined);
  assert.equal(manifest.side_panel, undefined);
  assert.equal(manifest.content_scripts, undefined);
  assert.equal(manifest.externally_connectable, undefined);
  assert.equal(manifest.commands, undefined);
});

test("点击图标在用户手势内申请授权，不开任何窗口、不读取招聘页", async () => {
  const logs = [];
  let click;
  globalThis.chrome = {
    storage: { session: { get: async () => ({}), remove: async () => {} } },
    permissions: {
      request: async options => { logs.push(options); return false; },
      onRemoved: { addListener() {} }
    },
    action: {
      onClicked: { addListener(fn) { click = fn; } },
      setBadgeText() {}, setTitle() {}
    }
  };
  globalThis.WebSocket = class {
    constructor() { logs.push("socket"); }
  };
  await import("../worker.js");
  assert.deepEqual(logs, []);
  const pending = click({ tabId: 13, windowId: 99 });
  assert.deepEqual(logs, [{ origins: ["https://*/*","http://*/*"] }]);
  await pending;
  assert.equal(logs.length, 1);
});
