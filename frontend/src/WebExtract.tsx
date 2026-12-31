import { useState } from "react";
import { errorMessage, parseAddress, request, type Profile } from "./api";
import { Notice } from "./ui";

interface Props {
  profile: Profile;
  pending: (value: boolean) => void;
}

// 临时阅读和可保存的网页摘录使用两份独立的输入。保存收藏时不向父组件提供原文。
export function WebExtract({ profile, pending }: Props) {
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [quotes, setQuotes] = useState<string[]>([]);
  const [working, setWorking] = useState(false);
  const size = text.trim().length;
  const valid = size >= 2 && size <= 12000 && !text.includes("\0");

  function reset(value: string) {
    setText(value);
    setError("");
    setQuotes([]);
  }

  async function summarize() {
    if (!valid || working) return;
    pending(true);
    setWorking(true);
    reset(text);
    try {
      const response = await request<{ quotes: string[] }>("/library/extract", "POST", {
        request_id: crypto.randomUUID(), model_revision: profile.revision, confirm: true, text,
      });
      setQuotes(response.quotes);
    } catch (cause) {
      setError(errorMessage(cause, "未收到可核对的摘录，可能已计费。未自动重试，请核对用量。"));
    } finally {
      pending(false);
      setWorking(false);
    }
  }

  return <details>
    <summary>只读这次粘贴的内容，提取要点</summary>
    <p>临时原文和要点不会随收藏保存。</p>
    <label className="field">临时阅读原文
      <textarea rows={5} value={text} placeholder="粘贴想读的段落" onChange={event => reset(event.target.value)}
        autoComplete="off" spellCheck={false} />
    </label>
    <p className="hint">仅发送此框内容（约 {size} 字）给 {parseAddress(profile.base_url)?.host} 的 {profile.model}。
      调用一次，预计数十秒，最多输出 768 tokens，可能计费，费用以平台为准。</p>
    {size > 12000 && <p>超过 1.2 万字，请自己选取想读的段落。</p>}
    <button disabled={!valid || working} onClick={summarize}>{working ? "正在提取…" : "同意并提取要点"}</button>
    {!!text && <button className="quiet" disabled={working} onClick={() => reset("")}>清空临时内容</button>}
    {error && <Notice error>{error}</Notice>}
    {!!quotes.length && <section className="panel-block">
      <h3>原文要点 · 仅限所贴片段</h3>
      {quotes.map(quote => <p className="raw-description" key={quote}>{quote}</p>)}
    </section>}
  </details>;
}
