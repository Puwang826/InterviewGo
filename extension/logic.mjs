// 仅供本人在桌宠核对，模型只见链接文字和节点编号。
export function candidateUrl(href) {
  if (typeof href !== "string" || !href || href.length > 4096 || /[\s\x00-\x1f]/.test(href)) return "";
  try {
    const url = new URL(href);
    if (!/^https?:$/.test(url.protocol) || url.username || url.password) return "";
    let text = url.href;
    for (let i = 0; i <= 2; i++) {
      const parts = text.split(/[?&#;/]/);
      if (parts.some(part => part.includes("=") && secretKey(part.slice(0, part.indexOf("="))))) return "";
      if (!/%[\da-f]{2}/i.test(text)) break;
      if (i === 2) return "";
      text = decodeURIComponent(text);
    }
    if (/\b[\w.+-]+@[\w.-]+\.\w+|(?:^|\/)(?:tokens?|session|auth|ticket|password)\/[^/]+/i.test(text)) return "";
    return href;
  } catch {
    return "";
  }
}

function secretKey(key) {
  const normalized = key.replace(/([a-z])([A-Z])/g, "$1_$2");
  return /token|session|passw|credential|auth|ticket|secret|signatur|^code$|userid|user_?name|real_?name|mobile_?phone|(?:^|[_-])(key|email|phone|mobile|idcard|identity|user|account|sid)(?:[_-]|$)|^name$/i.test(normalized);
}
