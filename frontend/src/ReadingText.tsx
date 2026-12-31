import { memo, type ReactNode } from "react";
import "./ReadingText.css";

// 只排版常见记号。普通段落保持为连续的文本，链接、图片和 HTML 也只作为文字。
const inlineToken = /(?<![\\`])`([^`\r\n]+)`(?!`)|(?<![\\*])(\*{1,2})(?!\s)([^*\r\n]+?)(?<!\s)\2(?!\*)|(?<![\\\w])(_{1,2})(?!\s)([^_\r\n]+?)(?<!\s)\4(?!\w)/g;

function inline(text: string): ReactNode {
  const parts: ReactNode[] = [];
  let pos = 0;
  for (const token of text.matchAll(inlineToken)) {
    const [raw, code, stars, first, underscores, second] = token;
    const start = token.index!;
    if (start > pos) parts.push(text.slice(pos, start));
    if (code !== undefined) parts.push(<code key={start}>{code}</code>);
    else if ((stars ?? underscores).length === 2) parts.push(<strong key={start}>{first ?? second}</strong>);
    else parts.push(<em key={start}>{first ?? second}</em>);
    pos = start + raw.length;
  }
  if (!pos) return text;
  if (pos < text.length) parts.push(text.slice(pos));
  return parts;
}

const heading = /^ {0,3}(#{1,6})[ \t]+(.+)$/;
const bullet = /^ {0,3}(?:[-*+•]|(\d{1,3})[.)])[ \t]+(.+)$/;
const fence = /^ {0,3}(`{3,}|~{3,})(?:[ \t]*[\w.#:+-]+)?[ \t]*$/;
const endFence = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;

function prose(text:string, enumerate:boolean): ReactNode {
  if (!enumerate || !text.includes("①") || !text.includes("②")) return inline(text);
  // 只在句界识别从①开始的连续编号。“先看①和③”及行内代码都按原文读。
  const parts: ReactNode[] = [];
  let pos = 0;
  for (const line of text.matchAll(/[^\r\n]+/g)) {
    const [value] = line;
    const marks = [...value.matchAll(/(?:^|[：:；;。？！?!][）)】”’」』]*)[ \t]*([①-⑳])/g)];
    if (marks.length < 2 || value.includes("`")) continue;
    let expected = "①".charCodeAt(0);
    for (const [i, mark] of marks.entries()) {
      const symbol = mark[1];
      if (symbol.charCodeAt(0) !== expected++) break;
      if (!i && marks[1][1] !== "②") break;
      const start = line.index + mark.index + mark[0].length - 1;
      if (start > pos) parts.push(inline(text.slice(pos,start)));
      parts.push(<span key={start} className={start===line.index ? "reading-number" : "reading-number wrap"}>{symbol}</span>);
      pos = start + 1;
    }
  }
  if (!pos) return inline(text);
  parts.push(inline(text.slice(pos)));
  return parts;
}

function blocks(text: string, enumerate:boolean): ReactNode {
  if (!/^ {0,3}(?:#{1,6}\s|[-*+•]\s|\d{1,3}[.)]\s|`{3}|~{3})/m.test(text)) return prose(text,enumerate);
  const lines = text.split(/\r\n?|\n/);
  const result: ReactNode[] = [];
  let start = 0, i = 0;
  function paragraph() {
    if (i > start) result.push(<div key={start}>{prose(lines.slice(start,i).join("\n"),enumerate)}</div>);
  }
  while (i < lines.length) {
    const line = lines[i];
    const title = line.match(heading);
    const item = line.match(bullet);
    const mark = line.match(fence)?.[1];
    if (!title && !item && !mark) { i++; continue; }
    paragraph();
    const key = i;
    if (title) {
      result.push(<div className="reading-title" role="heading" aria-level={Math.min(6,2+title[1].length)} key={key}>
        {inline(title[2])}
      </div>);
      i++;
    } else if (item) {
      const numbered = !!item[1];
      const List = numbered ? "ol" : "ul";
      const items: ReactNode[] = [];
      let match: RegExpMatchArray | null = item;
      while (match && !!match[1] === numbered) {
        items.push(<li key={i} value={numbered ? Number(match[1]) : undefined}>{inline(match[2])}</li>);
        i++;
        match = i < lines.length ? lines[i].match(bullet) : null;
      }
      result.push(<List key={key}>{items}</List>);
    } else if (mark) {
      // 围栏内不再解释标题或强调。截短的摘录可没有结尾围栏。
      i++;
      while (i < lines.length) {
        const end = lines[i].match(endFence)?.[1];
        if (end && end.startsWith(mark)) break;
        i++;
      }
      const code = lines.slice(key+1,i).join("\n");
      result.push(<pre key={key}><code>{code}</code></pre>);
      if (i < lines.length) i++;
    }
    start = i;
  }
  paragraph();
  return result;
}

export const ReadingText = memo(function ReadingText({text, enumerate=false}: {text:string; enumerate?:boolean}) {
  return <div className="reading-text">{blocks(text,enumerate)}</div>;
});
