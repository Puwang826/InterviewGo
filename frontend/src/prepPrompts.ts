// 只把用户已经写成问题的标题放进输入框。普通条目名和简历导入不生成提问。
export function isPracticeQuestion(title: string) {
  const text = title.trim();
  return /[?？]$|怎么|怎样|如何|为什么|为何|哪些|什么|能否|是否|有没有|多少|吗$/u.test(text)
    || /^(how|what|why|when|where|which|can|could|should|would|do|does)\s/i.test(text);
}

// 仅用于本机提示，不参与发送范围。略过常见问法，避免只因同为面试或项目就提示。
const terms = (text: string) => text.normalize("NFKC").toLowerCase()
  .split(/面试官?|项目|经历|问题|如果|为什么|如何|应该|怎么|怎样|什么|哪些|讲清楚?|介绍|自己|你会|你是|你的|我的|可以|我们|没有|需要|处理|进行|的时候|具体|情况|这个|那个/)
  .flatMap(s => s.match(/[\p{Script=Han}]{2,}|[a-z][a-z0-9+#]{2,}/gu) ?? [])
  .filter(s=>!/^(how|what|why|when|where|which|can|could|should|would|does|the|your?|and|for|are|was|our|project|interview)$/.test(s));

export function relatedTo(text: string) {
  const words = terms(text);
  return (note: string) => {
    const parts = terms(note);
    const pairs = new Set<string>();
    for (const word of words) {
      if (/^[a-z]/.test(word)) {
        if (parts.includes(word)) return true;
        continue;
      }
      for (let i = 0; i + 1 < word.length; i++) {
        const pair = word.slice(i, i+2);
        if (parts.some(part => part.includes(pair))) pairs.add(pair);
        if (pairs.size > 1 || (pairs.size && words.length===1 && word.length===2)) return true;
      }
    }
    return false;
  };
}
