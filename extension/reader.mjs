import { activeTab, isWorkbench, localAddress, readPage } from "./access.mjs";

const lifetime = 5 * 60 * 1000;
const initial = new Set(["listing", "application", "anchor"]);
const controls = new Set(["input", "textarea", "editor"]);

async function foreground(port, expected) {
  const win = await chrome.windows.getLastFocused({ windowTypes: ["normal"] });
  // 核对时先比窗口与标签。暂时离开不会给新页面注入脚本，也不会续期原任务。
  if (expected && (win?.id !== expected.windowId || win.state === "minimized"))
    return { error: "away" };
  if (win?.type !== "normal" || win.incognito || win.state === "minimized")
    return { error: "unavailable" };
  const tab = await activeTab(win.id);
  if (expected && tab.id !== expected.tabId) return { error: "away" };
  if (tab.id === undefined || tab.incognito) return { error: "unavailable" };
  if (!tab.url) return { error: "denied" };
  if (isWorkbench(tab.url, port) || isWorkbench(tab.url)) return { error: "workbench" };
  if (!/^https?:\/\//i.test(tab.url)) return { error: "unavailable" };
  return { windowId: win.id, tabId: tab.id, url: tab.url };
}

function sameTab(a, b) {
  return a.windowId === b.windowId && a.tabId === b.tabId && a.url === b.url;
}

// 只转交协议内的字段。地址仅用于本机核对，应用层不会把它交给模型。
function structure(result, mode, port) {
  if (mode === "anchor") return [];
  return result.nodes.slice(0, 320).map(({ id, kind, path, text, url, max }) => {
    const node = { id, kind, path, text };
    if (kind === "link") {
      const address = localAddress(url, port);
      if (address) node.url = address;
    }
    if (controls.has(kind) && Number.isInteger(max) && max > 0 && max < 100000) node.max = max;
    return node;
  });
}

// 每次连接只保留最近一次主动请求的标签、文档标识和控件序号。不监听网页变化。
export function createReader(port) {
  let current;
  let expiry;
  function reset() {
    clearTimeout(expiry);
    current = undefined;
  }
  return async ({ id, kind, index, page }) => {
    const fail = error => ({ id, kind, error });
    if (typeof id !== "string" || !/^[0-9a-f]{32}$/.test(id)) return fail("unavailable");
    const begin = initial.has(kind);
    if (begin) {
      reset();
      current = { id, mode: kind, until: Date.now() + lifetime };
      expiry = setTimeout(reset, lifetime);
      expiry.unref?.();
    } else if (!current?.target || current.id !== page ||
        !(kind === "check" && index === 0 || kind === "value" &&
          current.mode === "application" && current.fields.has(index))) {
      return fail("changed");
    }
    const selected = current;
    const live = () => current === selected && Date.now() < selected.until;
    const expected = kind === "check" ? selected.target : null;
    function stop(error) {
      if (error === "away" && expected && live()) return fail("away");
      if (current === selected) reset();
      return fail(error === "away" ? "changed" : error);
    }
    try {
      if (!live()) return stop("changed");
      const target = await foreground(port, expected);
      if (target.error) return stop(target.error);
      if (!live() || (!begin && !sameTab(target, selected.target))) return stop("changed");
      const { result, blocked } = await readPage(target, selected.mode, begin ? 0 : index,
        port, selected.identity);
      if (blocked) return stop("workbench");
      if (!result) return stop("denied");
      if (!live() || result.changed || result.url !== target.url || !Number.isFinite(result.documentStart) ||
          typeof result.snapshot !== "string" || (!begin &&
            (selected.identity.documentStart !== result.documentStart || selected.identity.snapshot !== result.snapshot)))
        return stop("changed");
      const after = await foreground(port, expected);
      if (after.error) return stop(after.error);
      if (!live() || !sameTab(target, after)) return stop("changed");

      if (begin) {
        const host = new URL(target.url).host;
        if (!host || host.length > 320) return stop("unavailable");
        const nodes = structure(result, kind, port);
        const packet = { id, kind, host, url: localAddress(target.url, port), nodes,
          truncated: !!result.truncated || result.nodes.length > 320 };
        if (new TextEncoder().encode(JSON.stringify(packet)).length >= 96 * 1024) return stop("large");
        Object.assign(selected, {
          target, identity: { documentStart: result.documentStart, snapshot: result.snapshot },
          fields: new Set(nodes.filter(node => controls.has(node.kind)).map(node => node.id))
        });
        return packet;
      }
      if (kind === "check") return { id, kind, ok: true };
      if (result.error === "large" || result.value?.length > 3500) return fail("large");
      if (result.error || typeof result.value !== "string" || !result.value.trim()) return fail("missing");
      return { id, kind, value: result.value };
    } catch {
      return stop("unavailable");
    }
  };
}
