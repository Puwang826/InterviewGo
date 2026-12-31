import { inspectPage } from "./page.mjs";
import { candidateUrl } from "./logic.mjs";

const unavailable = "未找到当前标签页，请切回招聘页后点击工具栏中的 InterviewGo 图标。";
const restricted = "此类页面不支持读取，请打开普通的招聘网页。";
const denied = "当前页未授权。请在招聘页点击浏览器工具栏中的 InterviewGo 图标。";
const failed = "浏览器未允许读取此页，请检查插件在当前网站的访问权限。";
const noResult = "页面脚本未返回有效内容，请等岗位详情加载完成再读取。";
const workbench = "当前是 InterviewGo 工作台。请先切到招聘网页，再选择操作。";

// 工作台的岗位清单也会显示公司和岗位，不能当作招聘页。按配对端口判断，
// 保留其他端口（包括本机的合成招聘网站）。URL 会先规范化 IP 地址和主机名。
export function isWorkbench(href, port = 8000) {
  try {
    const { hostname, protocol, port: explicit } = new URL(href);
    if (protocol !== "http:" && protocol !== "https:") return false;
    const effective = Number(explicit || (protocol === "https:" ? 443 : 80));
    return effective === Number(port) &&
      (/^127\./.test(hostname) && /^[\d.]+$/.test(hostname) ||
       /(^|\.)localhost\.?$/i.test(hostname) || /^\[::ffff:7f[0-9a-f]{2}:[0-9a-f]+\]$/i.test(hostname) ||
       hostname === "[::1]");
  } catch {
    return false;
  }
}

export function localAddress(href, port) {
  return isWorkbench(href, port) || isWorkbench(href) ? "" : candidateUrl(href);
}

function validId(value) {
  return Number.isInteger(value) && value >= 0;
}

// 只跟随指定窗口，不回退到其他窗口。
export async function activeTab(windowId) {
  if (!validId(windowId)) return {};
  try {
    const tabs = await chrome.tabs.query({ active: true, windowId });
    if (tabs.length === 1 && tabs[0].windowId === windowId && validId(tabs[0].id)) return tabs[0];
  } catch { /* 窗口关闭或已失效。 */ }
  return {};
}

export function accessHint(tab, port) {
  if (!validId(tab.id)) return unavailable;
  if (!tab.url) return denied;
  if (isWorkbench(tab.url, port)) return workbench;
  return /^https?:\/\//i.test(tab.url) ? "" : restricted;
}

export async function readPage(target, mode, index, port, previous = null) {
  if (!validId(target.tabId)) return { error: unavailable };
  if (isWorkbench(target.url, port) || isWorkbench(target.url)) return { error: workbench, blocked: true };
  if (target.url && !/^https?:\/\//i.test(target.url)) return { error: restricted };
  let frames;
  try {
    frames = await chrome.scripting.executeScript({
      target: { tabId: target.tabId, frameIds: [0] }, func: inspectPage,
      args: [mode, index, previous, target.url || ""]
    });
  } catch (error) {
    // 浏览器的原始报错可能包含带登录信息的网址，只返回预定义文案。
    if (/no tab|tab (?:was )?closed|frame .*removed|标签页已关闭/i.test(error?.message))
      return { error: unavailable };
    return { error: target.url ? failed : denied };
  }
  const result = frames?.[0]?.result;
  if (!result || !/^https?:\/\//i.test(result.url)) return { error: noResult };
  // 页面可能在查询活动标签和脚本返回之间发生跳转。不要沿用刚才的候选或回退到工作台地址。
  if (isWorkbench(result.url, port) || isWorkbench(result.url)) return { error: workbench, blocked: true };
  return { result };
}
