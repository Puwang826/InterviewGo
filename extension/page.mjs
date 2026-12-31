// executeScript 在当前标签的隔离环境内运行整个函数。只保留可见语义、顺序和层级。
// 不提取 HTML、脚本、选区、上传文件或站点标识符，不在网页上安装监听器。
export async function inspectPage(mode, index = 0, previous = null, expectedUrl = "") {
  const url = location.href;
  const documentStart = performance.timeOrigin;
  const changed = () => ({ url, changed: true });
  if ((expectedUrl && expectedUrl !== url) || (previous && previous.documentStart !== documentStart) ||
      !["listing", "application", "anchor"].includes(mode) ||
      (index !== 0 && (!previous || mode !== "application"))) return changed();

  const form = mode === "application";
  const controls = 'textarea,input,select,[contenteditable]:not([contenteditable=false]),[role=textbox]';
  const labels = 'label,[class*="label" i],[class*="caption" i]';
  const headings = 'h1,h2,h3,h4,h5,h6,legend,[role=heading],[class*="title" i],[class*="heading" i]';
  const omit = 'script,style,noscript,template,svg,canvas,iframe,object,embed,nav,footer,' +
    'option,output,[role=combobox],[role=listbox],[role=option],[role=navigation],' +
    '[role=menu],[role=status],[role=alert],[aria-live],[hidden],[aria-hidden=true],[inert],' +
    '[class*="avatar" i],[class*="account-menu" i],[class*="user-profile" i],[class*="username" i]';
  const visible = el => {
    const css = getComputedStyle(el);
    return css.visibility === "visible" && css.display !== "none" && css.opacity !== "0" &&
      css.contentVisibility !== "hidden";
  };
  const hasBox = el => el.getClientRects().length > 0 || getComputedStyle(el).display === "contents";
  const clean = raw => (raw || "").replace(/[\s\u0000-\u001f\u007f-\u009f\p{Cf}]+/gu, " ").trim();
  const privateText = /(?:https?:\/\/|www\.|@[\w.-]+\.[a-z]{2,}|(?:\d[ \-]*){8,}|\d{2,}\*{3,}\d+|(?:密码|验证码|手机号?|邮箱|微信|姓名|证件号|联系电话|地址|电话|账号)\s*[：:]\s*\S|(?:token|password|secret|apikey|authorization)\s*[=:]\s*\S|sk-[a-z0-9_-]{8,}|bearer\s+\S+)/i;
  const safeText = raw => {
    const text = clean(raw);
    return privateText.test(text) ? "" : text;
  };
  // 防止标签包含预填答案。只按结构找可见标签，保留未配对标签和未命名输入框。
  const textUnder = el => {
    if (el.nodeType === 3) return el.nodeValue;
    if (el.nodeType !== 1 || el.matches(controls) || el.matches(omit) || !visible(el)) return "";
    return Array.from(el.childNodes, textUnder).join(" ");
  };
  function references(el) {
    return (el.getAttribute("aria-labelledby") || "").split(/\s+/).slice(0, 4)
      .map(id => id && document.getElementById(id))
      .filter(ref => ref && !ref.closest(omit + "," + controls) && visible(ref) && hasBox(ref));
  }
  const nodes = [];
  const encoder = new TextEncoder();
  let bytes = 0, chars = 0, visited = 0, selected = null, truncated = false;
  function push(kind, path, text, extra = {}) {
    const node = { id: nodes.length + 1, kind, path, text, ...extra };
    const encoded = JSON.stringify(node);
    bytes += encoder.encode(encoded).length + 1;
    chars += encoded.length + 1;
    if (bytes > 80000 || chars > 45000 || nodes.length === 320) {
      truncated = true;
      return 0;
    }
    nodes.push(node);
    return node.id;
  }
  function control(el, path) {
    if (!form || !hasBox(el) || el.disabled || el.readOnly ||
        el.matches('select,[aria-disabled=true],[aria-readonly=true]') ||
        (el.matches("input") && !el.matches('input[type=text],input:not([type]),input[type=search]'))) return;
    const kind = el.matches("input") ? "input" : el.matches("textarea") ? "textarea" : "editor";
    const prompt = el.getAttribute("aria-label") ||
      references(el).filter(ref => !ref.querySelector(controls)).map(textUnder).join(" ").trim() ||
      el.getAttribute("placeholder") || el.getAttribute("aria-placeholder");
    const max = el.maxLength;
    const id = push(kind, path, safeText(prompt).slice(0, 280),
      Number.isInteger(max) && max > 0 && max < 100000 ? { max } : {});
    if (index && index === id) selected = el;
  }
  function walk(el, path, inherited = "", link = "") {
    if (truncated || el.matches(omit) || (form && el.matches('button,[role="button"]'))) return;
    if (++visited > 12000 || path.length > 76) { truncated = true; return; }
    if (!visible(el)) return;
    if (el.matches(controls)) return control(el, path);
    const kind = el.matches(labels) ? "label" : el.matches(headings) ? "heading" : inherited;
    if (el.matches("a[href]")) {
      const href = el.href;
      link = /^https?:\/\//i.test(href) && href.length <= 4096 ? href : "";
    }
    const hasText = hasBox(el);
    let n = 0;
    for (const child of el.childNodes) {
      if (truncated) return;
      if (child.nodeType === 1) {
        walk(child, path + "." + ++n, kind, link);
      } else if (hasText && child.nodeType === 3) {
        // 例如框架生成的独立 div 表头。表单内普通 span 往往回显个人信息，默认跳过。
        const prompt = form && !kind && el.matches("div,p,strong") && !el.querySelector(controls) &&
          (el.nextElementSibling?.matches(controls) || el.nextElementSibling?.querySelector(controls));
        if (form && !kind && !prompt) continue;
        const text = safeText(child.nodeValue);
        if (!text) continue;
        // 申请表只保留标题、标签、短问题及表单项附近的提示，避免带入任意个人资料段落。
        if (form && !kind && !(text.length <= 280 && /[?？:：]$/.test(text))) continue;
        if (form && text.length > 320) continue;
        let rest = text;
        while (rest && !truncated) {
          const end = rest.length > 1000 && /[\uD800-\uDBFF]/.test(rest[999]) ? 999 : 1000;
          const subpath = path + "." + ++n;
          if (subpath.length > 80) { truncated = true; return; }
          push(link ? "link" : kind || "text", subpath, rest.slice(0, end), link ? { url: link } : {});
          rest = rest.slice(end);
        }
      }
    }
  }
  const title = safeText(document.title);
  if (mode !== "anchor") {
    if (title) push("title", "1", title.slice(0, 1000));
    if (document.body) walk(document.body, "2");
  }
  // 同址换岗保护独立于模型输入。即使只记进度或页面正文曾截断，也比较可见定位线索。
  // 不通过这些标记认定公司或岗位，不把标识或指纹放入 nodes 或桌宠回包。
  const landmarks = 'h1,h2,[role=heading],[itemprop=title],[class*="job-title" i],[class*="job-name" i],' +
    '[class*="position-title" i],[class*="position-name" i],[class*="jobTitle" i],[class*="jobName" i],' +
    '[class*="positionTitle" i],[class*="positionName" i],[class*="job-id" i],[class*="position-id" i]';
  const keys = ["data-job-id","data-position-id","data-job-code","data-job-title","data-position-title"];
  const markers = [landmarks, ...keys.map(key => "[" + key + "]"), "a[href]"].join(",");
  const localIdentity = [];
  for (const el of document.querySelectorAll(markers)) {
    if (el.closest(omit + "," + controls) || !hasBox(el) || !visible(el)) continue;
    const line = el.matches(landmarks) && !el.querySelector("form," + controls)
      ? safeText(textUnder(el)).slice(0, 240) : "";
    const keyParts = keys.map(key => el.getAttribute(key)?.slice(0, 160) || "");
    let ref = "";
    if (el.matches("a[href]")) {
      try {
        const href = new URL(el.href);
        // 忽略追踪、登录信息和其他个人参数。只比较定位路径和常见的公开职位编号。
        const [route, query] = href.hash.slice(1).split("?");
        const params = [...href.searchParams, ...new URLSearchParams(query)].filter(([k,v]) =>
          /^(?:id|(?:job|position|opening|vacancy)[_-]?(?:id|code))$/i.test(k) && /^[\w.-]{1,160}$/.test(v));
        if (/^https?:$/.test(href.protocol) &&
            (line || el.querySelector(landmarks) || /job|position|detail|opening|vacancy/i.test(
              [href.pathname, route, ...params.map(([key]) => key)].join(" ")))) {
          ref = JSON.stringify([href.origin, href.pathname, route.includes("=") ? "" : route, params]);
        }
      } catch { /* 无效地址不参与页面核对。 */ }
    }
    if (line || ref || keyParts.some(Boolean)) {
      // 列表和申请表共用同一地址时，标题与链接可能始终同时可见，只有外层卡片切换选中状态。
      // 只比较岗位定位线索所在的卡片，不带入其他控件的值或把状态发给桌宠。
      const card = el.parentElement?.closest("[aria-selected],[aria-current],[aria-pressed],[data-selected]");
      const state = node => node && ["aria-selected","aria-current","aria-pressed","data-selected"]
        .map(attr => node.getAttribute(attr));
      localIdentity.push([line, keyParts, ref, state(el), state(card)]);
    }
  }
  const identity = JSON.stringify([document.title, document.querySelector('link[rel="canonical"]')?.href,
    localIdentity, nodes, truncated]);
  const snapshot = globalThis.crypto?.subtle
    ? JSON.stringify([...new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(identity)))])
    : identity;
  if (location.href !== url || (previous && previous.snapshot !== snapshot)) return changed();
  const scope = { url, documentStart, snapshot };
  if (!previous) return { ...scope, nodes, truncated };
  if (!index) return scope;
  if (!selected || !selected.isConnected || !visible(selected)) return { ...scope, error: "missing" };

  // value 只供本人点选的单个经历栏。这里做负向安全拦截，不据此推断字段业务类型。
  const unsafe = /密码|口令|验证码|验证信息|账户|账号|身份证|证件|手机|电话|联系|住址|住处|地址|姓名|性别|出生|籍贯|邮箱|微信|教育|学校|学历|意向|到岗|入职|每周|一周|天数|可实习|实习时长|薪[资酬]|调剂|接受|同意|附件|上传|[?？]|请(?:简述|描述|谈谈|说明)|为什么|自我|个人优势|应聘理由|申请理由|phone|mobile|e-?mail|password|passcode|captcha|token|secret|salary|address|account|birth|contact|verification|motivation|availability|attach|one-time|(?:^|\W)(?:otp|why|how|what|firstname|lastname|username|full[ _-]?name)(?:$|\W)/i;
  const hints = ["name", "id", "aria-label", "placeholder", "aria-placeholder", "autocomplete"]
    .map(name => selected.getAttribute(name));
  for (const label of selected.labels || []) hints.push(textUnder(label));
  for (const label of references(selected)) hints.push(textUnder(label));
  // 独立标签可在多层容器外侧。只检查相邻标签，不遍历整个表单或取其他控件的值。
  for (let block = selected; block && !block.matches("form,body"); block = block.parentElement) {
    const sibling = block.previousElementSibling;
    if (!sibling || !visible(sibling)) continue;
    if (sibling.matches(controls) || sibling.querySelector(controls)) break;
    hints.push(textUnder(sibling));
    if (sibling.matches(labels) || sibling.querySelector(labels)) break;
  }
  if (unsafe.test(hints.join(" ")) || selected.disabled || selected.readOnly ||
      /^(?:name|tel|given-name|family-name|additional-name|cc-\S+)$/i.test(selected.getAttribute("autocomplete")) ||
      !selected.matches('textarea,input[type=text],input:not([type])'))
    return { ...scope, error: "missing" };
  const value = selected.value.trim();
  if (value.length > 3500) return { ...scope, error: "large" };
  return value && !privateText.test(value) ? { ...scope, value } : { ...scope, error: "missing" };
}
