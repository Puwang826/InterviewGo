// 扩展只负责连接和按指令读页。连接图标不会取得当前标签，不触发收藏或填表。
const sites = { origins: ["https://*/*", "http://*/*"] };
const sessionKey = "interviewgo";
const initial = new Set(["listing", "application", "anchor"]);

function status(text, title) {
  void chrome.action.setBadgeText({ text });
  void chrome.action.setTitle({ title });
}

function requestMessage(data) {
  try {
    const request = JSON.parse(data);
    const id = value => typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
    if (!id(request?.id)) return;
    if (initial.has(request.kind)) return Object.keys(request).length === 2 ? request : undefined;
    if (Object.keys(request).length !== 4 || !id(request.page)) return;
    if (request.kind === "check" && request.index === 0) return request;
    if (request.kind === "value" && Number.isInteger(request.index) &&
        request.index >= 1 && request.index <= 320) return request;
  } catch { /* 忽略旧版指令及无效数据。 */ }
}

export function installDesktop(port, createReader) {
  const base = "ws://127.0.0.1:" + port + "/api/v1/bridge/";
  let generation = 0;
  let current;
  const ready = () => current?.ready === true;

  function stop() {
    generation++;
    const previous = current;
    current = undefined;
    if (previous) {
      clearInterval(previous.ping);
      clearTimeout(previous.timeout);
      previous.socket.close();
    }
  }

  function disconnect(reason) {
    stop();
    void chrome.storage.session.remove(sessionKey);
    status("!", reason);
  }

  async function respond(link, request) {
    if (link.busy || current !== link || !link.ready) return;
    link.busy = true;
    try {
      if (!await chrome.permissions.contains(sites) || current !== link) return;
      const response = await link.read(request);
      if (current === link && link.socket.readyState === WebSocket.OPEN &&
          await chrome.permissions.contains(sites) && current === link) {
        link.socket.send(JSON.stringify(response));
      }
    } catch {
      if (current === link && link.socket.readyState === WebSocket.OPEN) {
        link.socket.send(JSON.stringify({ id: request.id, kind: request.kind, error: "unavailable" }));
      }
    } finally {
      link.busy = false;
    }
  }

  function listen(token) {
    stop();
    const socket = new WebSocket(base + "desktop");
    const link = current = { socket, ready: false, read: createReader(port) };
    link.timeout = setTimeout(() => {
      if (current === link) disconnect("连接超时，检查本机桌宠后重新点击图标。");
    }, 9000);
    socket.onopen = () => { if (current === link) socket.send(token); };
    socket.onclose = () => {
      if (current === link) disconnect("连接已结束。点击图标重新连接桌宠。");
    };
    socket.onmessage = ({ data }) => {
      if (link !== current) return;
      if (!link.ready) {
        if (data !== "ready") return;
        clearTimeout(link.timeout);
        link.ready = true;
        link.ping = setInterval(() => {
          if (current === link && socket.readyState === WebSocket.OPEN) socket.send("ping");
        }, 20000);
        status("", "已连接 InterviewGo。请在桌宠选择操作。");
        return;
      }
      const request = requestMessage(data);
      if (request) void respond(link, request);
    };
  }

  function pair() {
    const socket = new WebSocket(base + "connect");
    const pending = current = { socket, ready: false };
    status("…", "正在连接本机桌宠");
    pending.timeout = setTimeout(() => {
      if (current === pending) disconnect("确认已超时，请点击图标重新连接桌宠。");
    }, 65000);
    socket.onclose = () => {
      if (current === pending && !pending.accepted) {
        disconnect("未连接。请先启动桌宠、完成工作台配置，再点击图标并在桌宠确认。");
      }
    };
    socket.onmessage = async ({ data }) => {
      if (pending !== current || pending.accepted) return;
      try {
        const message = JSON.parse(data);
        if (typeof message?.code === "string" && /^\d{4}$/.test(message.code) && !pending.code) {
          pending.code = message.code;
          status(message.code, "请在桌宠核对 " + message.code + " 并确认连接，60 秒内有效。");
        } else if (pending.code && typeof message?.token === "string" &&
                   /^[A-Za-z0-9_-]{40,64}$/.test(message.token)) {
          pending.accepted = true;
          if (!await chrome.permissions.contains(sites) || pending !== current) return;
          await chrome.storage.session.set({
            [sessionKey]: { port, token: message.token, desktopOnly: true }
          });
          if (pending === current) listen(message.token);
        } else if (message?.waiting !== true || !pending.code) {
          disconnect("无法确认本机桌宠，请检查版本。");
        }
      } catch {
        if (current === pending) disconnect("连接失败，请检查本机桌宠。");
      }
    };
  }

  async function connect(requestAccess = false) {
    // 点击图标仅用于本人发起授权和连接。权限申请必须在第一个 await 前触发。
    stop();
    const attempt = generation;
    try {
      const allowed = requestAccess ? await chrome.permissions.request(sites) :
        await chrome.permissions.contains(sites);
      if (attempt !== generation) return;
      if (!allowed) return disconnect("未授权网页访问。需要时可重新点击图标。");
      pair();
    } catch {
      if (attempt === generation) disconnect("未能连接，请检查浏览器权限。");
    }
  }

  chrome.permissions.onRemoved.addListener(({ origins }) => {
    if (origins?.length) disconnect("授权已更改。点击图标重新连接桌宠。");
  });
  async function restore() {
    const attempt = generation;
    try {
      const saved = (await chrome.storage.session.get(sessionKey))[sessionKey];
      if (attempt !== generation || !saved) return;
      if (saved.desktopOnly !== true || saved.port !== port ||
          typeof saved.token !== "string" || !/^[A-Za-z0-9_-]{40,64}$/.test(saved.token)) {
        await chrome.storage.session.remove(sessionKey);
        return;
      }
      const granted = await chrome.permissions.contains(sites);
      if (attempt !== generation) return;
      if (granted) listen(saved.token);
      else disconnect("未授权网页访问。请点击图标重新连接。");
    } catch {
      if (attempt === generation) disconnect("未能恢复连接，请点击图标。");
    }
  }
  void restore();
  return { connect, ready };
}
