import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { candidateUrl } from "../logic.mjs";
import { inspectPage } from "../page.mjs";

const load = path => readFileSync(new URL(path, import.meta.url), "utf8");

test("没有常驻读页、诊断、直接调用服务或站点特化逻辑", () => {
  const manifest = JSON.parse(load("../manifest.json"));
  assert.equal(manifest.version, "0.5.1");
  assert.equal(manifest.commands, undefined);
  for (const file of ["worker.js","desktop.js","reader.mjs","access.mjs","page.mjs","logic.mjs"]) {
    assert.doesNotMatch(load("../" + file), /sidePanel|windows\.create|tabs\.create|\/pipeline\/|\/advice\/|poizon|feishu|diagnostic|JobPosting/i);
  }
});

test("保留公开岗位网址、片段与查询，过滤凭据和敏感参数", () => {
  for (const suffix of ["/test(v2)?x=1&y=2#intro", "/?job_code=421&t=45", "/#/position?id=3", "/?jobName=Dev&jobId=22"]) {
    const url = "https://jobs.example" + suffix;
    assert.equal(candidateUrl(url), url);
  }
  for (const url of ["https://user:pwd@jobs.example", "file:///tmp", "javascript:foo()", "",
    "https://jobs.example/?access_token=a", "https://jobs.example/a#route?token=pass",
    "https://jobs.example/#auth=fake", "https://jobs.example/?%74oken=secret",
    "https://jobs.example/?userId=23", "https://jobs.example/#?realName=42",
    "https://jobs.example/?mobilePhone=123", "https://jobs.example/?jump=page%3FuserId%3Dabc",
    "https://jobs.example/?jump=page%253Ftoken%253Dabc", "https://jobs.example/session/secret"]) {
    assert.equal(candidateUrl(url), "");
  }
});

// 极小 DOM 桩。模拟控件值和正文读取即抛错，避免结构测试误依赖填过的数据。
function tag(name, attrs = {}, ...children) {
  const el = {
    nodeType:1, tagName:name, attrs, childNodes:[], isConnected:true,
    matches(selector) {
      return selector.split(",").some(part => {
        if (part === name) return true;
        if (part === "input:not([type])") return name === "input" && !attrs.type;
        if (part.startsWith("[contenteditable]")) return attrs.contenteditable != null;
        const match = part.match(/^(\w*)\[([\w-]+)(?:(=|\*=)"?([\w-]+)"?(?: i)?)?\]$/);
        if (!match) return false;
        const [, tagName, key, operator, target] = match;
        return (!tagName || tagName === name) && key in attrs && (!operator ||
          (operator === "=" ? attrs[key] === target : attrs[key].includes(target)));
      });
    },
    closest(s) { return this.matches(s) ? this : this.parentElement?.closest(s); },
    getAttribute(key) { return attrs[key] || null; },
    getClientRects() { return attrs.box === false ? [] : [{}]; },
    querySelector(s) {
      for (const child of this.childNodes) {
        if (child.nodeType !== 1) continue;
        if (child.matches(s)) return child;
        const found = child.querySelector(s);
        if (found) return found;
      }
    },
    get textContent() { throw Error("禁止读取整个块"); },
    get innerText() { throw Error("禁止读取显示值"); },
    get value() { throw Error("禁止读取表单值"); }
  };
  let prev;
  for (const item of children) {
    const child = typeof item === "string" ? {nodeType:3, nodeValue:item} : item;
    child.parentElement = el;
    child.previousElementSibling = prev;
    if (child.nodeType === 1) {
      if (prev) prev.nextElementSibling = child;
      prev = child;
    }
    el.childNodes.push(child);
  }
  return el;
}

function page(t, body, href = "https://jobs.example/new") {
  const save = { location:globalThis.location, document:globalThis.document, getComputedStyle:globalThis.getComputedStyle };
  t.after(() => Object.assign(globalThis, save));
  globalThis.getComputedStyle = el => ({visibility:"visible", display:el.attrs.display || "block"});
  globalThis.document = {
    title:"公开页面", body,
    querySelector:() => null,
    querySelectorAll(s) {
      const out = [];
      function walk(el) {
        if (el.nodeType !== 1) return;
        if (el.matches(s)) out.push(el);
        el.childNodes.forEach(walk);
      }
      walk(this.body);
      return out;
    }
  };
  globalThis.location = {href};
}

function row(label, depth, input) {
  let el = input;
  for (let i=1; i<depth; i++) el = tag("div", {}, el);
  return tag("div", {}, tag("label", {}, label), el);
}

test("独立五、六层标签和非原生编辑器保留位置，不把题干和用户已填内容配对", async t => {
  const editor = tag("div", {contenteditable:"plaintext-only"}, "不应读取已有答复");
  const area = tag("textarea");
  area.maxLength = 500;
  const first = row("实习期间的故事", 5, area);
  const second = row("What would you improve?", 6, tag("input"));
  page(t, tag("body", {}, tag("h1", {}, "岗位申请"), tag("form", {}, first, second, editor,
    tag("input", {type:"password"}), tag("textarea", {hidden:"true"}),
    tag("div", {}, "其他私密信息"), tag("span", {}, "回显资料"),
    tag("label", {}, "姓名：合成用户"), tag("input", {placeholder:"sample@invalid.example"}))));
  const packet = await inspectPage("application");
  assert.deepEqual(packet.nodes.map(n => [n.kind,n.text]), [
    ["title","公开页面"], ["heading","岗位申请"], ["label","实习期间的故事"],
    ["textarea",""], ["label","What would you improve?"], ["input",""], ["editor",""], ["input",""]
  ]);
  const [, , label1, control1, label2, control2] = packet.nodes;
  // label 的路径包含文字叶节点。两者共同父元素下，标签为第一个子元素，
  // 输入框位于其紧邻的第二个子元素内，分别向外 5、6 层到达共同父元素。
  for (const [label, control, depth] of [[label1,control1,5], [label2,control2,6]]) {
    const parent = label.path.split(".").slice(0, -2);
    assert.deepEqual(label.path.split("."), [...parent, "1", "1"]);
    assert.deepEqual(control.path.split("."), [...parent, "2", ...Array(depth - 1).fill("1")]);
  }
  assert.equal(control1.max, 500);
  assert.deepEqual(packet.nodes.map(n => n.id), [1,2,3,4,5,6,7,8]);
  assert.doesNotMatch(JSON.stringify(packet.nodes), /私密|回显|答复|合成用户|sample/);
});

test("跨容器 aria-labelledby 仅保留可见标签，不携带原始编号和隐藏引用", async t => {
  const description = tag("span", {}, "本人的贡献");
  const hidden = tag("span", {hidden:"true"}, "不可读取");
  page(t, tag("body", {}, description, hidden,
    tag("textarea", {"aria-labelledby":"private1 private2",placeholder:"请输入"})));
  document.getElementById = id => id === "private1" ? description : hidden;
  const result = await inspectPage("application");
  assert.equal(result.nodes.at(-1).text, "本人的贡献");
  assert.doesNotMatch(JSON.stringify(result.nodes), /private|不可读取/);
});

test("申请页只允许主动选择的单一经历取值，开放题、意向和身份等值不取", async t => {
  const field = tag("textarea");
  let reads = 0;
  Object.defineProperty(field, "value", {get() { reads++; return "合成经历"; }});
  page(t, tag("body", {}, tag("form", {},
    row("任务描述", 5, field),
    row("每周可出勤天数", 6, tag("input")),
    row("个人优势", 5, tag("textarea")),
    row("负责过哪些项目？", 5, tag("textarea")),
    row("电话", 6, tag("input")),
    row("普通提示", 5, tag("input", {autocomplete:"one-time-code"}))
  )));
  const data = await inspectPage("application");
  assert.equal(reads, 0);
  const controls = data.nodes.filter(n => ["input","textarea"].includes(n.kind));
  assert.equal(controls.length, 6);
  for (const {id} of controls.slice(1)) {
    assert.equal((await inspectPage("application",id,data)).error, "missing");
  }
  const check = await inspectPage("application",0,data);
  assert.equal(check.snapshot, data.snapshot);
  assert.equal(check.nodes, undefined);
  assert.equal(reads, 0);
  const value = await inspectPage("application",controls[0].id,data);
  assert.equal(value.value, "合成经历");
  assert.equal(reads, 1);
  document.title = "另一申请页";
  assert.equal((await inspectPage("application",controls[0].id,data)).changed, true);
  assert.equal(reads, 1);
});

test("岗位列表保留通用标题、段落和链接，排除脚本、隐藏和表单内容", async t => {
  const link = tag("a", {href:"/job"}, "Job details");
  link.href = "https://jobs.example/job";
  const heading = tag("h1", {}, "Software Engineer");
  page(t, tag("body", {}, tag("script", {}, "不可见标记"), tag("aside", {},
    tag("div", {role:"button", box:false}, tag("div", {display:"contents",box:false},
      heading, tag("div", {class:"company-profile"}, "Synthetic Systems"),
      tag("div", {hidden:"true"}, "不可见信息"), link)),
    tag("p", {}, "Design a new service"), tag("p", {}, "联系 13912345678"),
    tag("textarea", {}, "已填资料"), tag("div", {role:"textbox"}, "富文本内容"))));
  const data = await inspectPage("listing");
  assert.deepEqual(data.nodes.map(n => n.text), ["公开页面","Software Engineer","Synthetic Systems","Job details","Design a new service"]);
  assert.equal(data.nodes[3].kind, "link");
  assert.equal(data.nodes[3].url, link.href);
  const anchor = await inspectPage("anchor");
  assert.deepEqual(anchor.nodes, []);
  heading.childNodes[0].nodeValue = "UX Designer";
  assert.equal((await inspectPage("anchor", 0, anchor)).changed, true);
  assert.equal((await inspectPage("listing", 0, data)).changed, true);
});

test("长文分段、结构截断可辨认，控制消息不超过 96 KiB", async t => {
  page(t, tag("body", {}, tag("p", {}, "岗".repeat(35000))));
  const reply = await inspectPage("listing");
  assert.equal(reply.truncated, true);
  assert.ok(reply.nodes.every(n => n.text.length <= 1000));
  assert.ok(Buffer.byteLength(JSON.stringify(reply.nodes)) < 80000);
  document.body = tag("body", {}, tag("p", {}, "a".repeat(50000)));
  const latin = await inspectPage("listing");
  assert.equal(latin.truncated, true);
  assert.ok(JSON.stringify(latin.nodes).length < 45000);
  document.body = tag("body", {}, ...Array.from({length:321}, () => tag("p", {}, "A")));
  const many = await inspectPage("listing");
  assert.equal(many.truncated, true);
  assert.equal(many.nodes.length, 320);
});

test("同 URL 同页名切岗时核对可见名称、编号与详情锚点，不读输入值或发送额外线索", async t => {
  const title = tag("span", {class:"position-name"}, "合成岗位甲");
  const keyed = tag("div", {"data-job-id":"PRIVATE_1"}, tag("textarea"));
  const link = tag("a", {href:"/position/detail"}, "详情");
  link.href = "https://jobs.example/position/detail?jobId=7&token=PRIVATE";
  const hidden = tag("div", {hidden:"true","data-position-id":"ignore"});
  const person = tag("input", {type:"text", "data-job-id":"field"});
  const backdrop = tag("body", {}, tag("h1", {}, "申请表"), title, keyed, link, hidden, person);
  page(t, backdrop);
  for (const mode of ["anchor", "application", "listing"]) {
    document.body = mode === "listing"
      ? tag("body", {}, ...Array.from({length:321}, () => tag("p", {}, "A")), backdrop)
      : backdrop;
    const scope = await inspectPage(mode);
    assert.equal(scope.truncated, mode === "listing");
    assert.doesNotMatch(JSON.stringify(scope.nodes), /PRIVATE|合成岗位|jobId/);
    const index = mode === "application" ? scope.nodes.find(n => n.kind === "textarea").id : 0;
    hidden.attrs["data-position-id"] += "x";
    person.attrs["data-job-id"] += "x";
    link.href += "x";
    assert.equal((await inspectPage(mode,0,scope)).snapshot, scope.snapshot);
    title.childNodes[0].nodeValue += "乙";
    assert.equal((await inspectPage(mode,index,scope)).changed, true);
    const next = await inspectPage(mode);
    keyed.attrs["data-job-id"] += "x";
    assert.equal((await inspectPage(mode,index,next)).changed, true);
    const last = await inspectPage(mode);
    link.href = link.href.replace(/jobId=\d+/, "jobId=" + (mode === "anchor" ? 8 : mode === "application" ? 9 : 10));
    assert.equal((await inspectPage(mode,index,last)).changed, true);
  }
});

test("两张同名卡片始终可见，只切换父级选中状态也要停止旧任务", async t => {
  const card = selected => tag("article", {"aria-selected":selected},
    tag("span", {class:"position-name"}, "同名岗位"));
  const first = card("true");
  const second = card("false");
  page(t, tag("body", {}, first, second, row("项目经历", 2, tag("textarea"))));
  for (const mode of ["listing", "application", "anchor"]) {
    const scope = await inspectPage(mode);
    assert.doesNotMatch(JSON.stringify(scope.nodes), /aria-selected/);
    const index = mode === "application" ? scope.nodes.find(n => n.kind === "textarea").id : 0;
    first.attrs["aria-selected"] = "false";
    second.attrs["aria-selected"] = "true";
    assert.equal((await inspectPage(mode, index, scope)).changed, true);
    first.attrs["aria-selected"] = "true";
    second.attrs["aria-selected"] = "false";
  }
});
