import { useEffect, useRef, useState } from "react";
import { errorMessage, request } from "./api";
import type { Preview } from "./Comparison";
import { Icon, Notice } from "./ui";

interface Pair {
  index: number;
  jd: string;
  resume: string;
}

interface Props {
  jobId: string;
  company: string;
  title: string;
  source: string;
  token: string;
  pairs: Pair[];
  modelRevision: number;
  onBusyChange?: (busy: boolean) => void;
  back: () => void;
}

interface Draft {
  field: string;
  text: string;
  evidence: string;
}

interface Answer {
  drafts: Draft[];
  review: string[];
}

function Editable({ draft }: { draft: Draft }) {
  const [text, setText] = useState(draft.text);
  const [feedback, setFeedback] = useState("");
  const input = useRef<HTMLTextAreaElement>(null);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setFeedback("已复制，粘贴前请核对网站和栏目。");
    } catch {
      input.current?.focus();
      input.current?.select();
      setFeedback("请复制选中的文字。");
    }
  }

  return <section className="handoff-draft">
    <label>{draft.field}
      <textarea ref={input} rows={5} aria-label={draft.field + "草稿"} value={text}
        onChange={event => { setText(event.target.value); setFeedback(""); }} />
    </label>
    <p className="hint">简历依据 · {draft.evidence}</p>
    <button type="button" disabled={!text.trim()} onClick={copy}>复制草稿</button>
    {feedback && <p className="hint" role="status">{feedback}</p>}
  </section>;
}

export function ComparisonHandoff({
  token, jobId, title, company, source, pairs, modelRevision, onBusyChange, back,
}: Props) {
  const [selection, setSelection] = useState<number[]>([]);
  const [prompt, setPrompt] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [answer, setAnswer] = useState<Answer>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const lock = useRef(false);
  const header = useRef<HTMLHeadingElement>(null);
  const drafts = useRef<HTMLHeadingElement>(null);
  const selected = pairs.filter(pair => selection.includes(pair.index));

  useEffect(() => { (drafts.current ?? header.current)?.focus(); }, [preview, answer]);

  async function proceed() {
    if (lock.current || !selected.length || !prompt.trim() || answer) return;
    // 显式构造新请求，不转发原对照对象、私人材料全文、历史问题或模型的判断。
    const scope = {
      mode: "form", job_id: jobId, prompt: prompt.trim(),
      handoff: { token, selected: selected.map(({ index, jd, resume }) => ({ index, jd, resume })) },
    };
    lock.current = true;
    setBusy(true);
    onBusyChange?.(true);
    setError("");
    try {
      if (!preview) {
        const data = await request<Preview>("/advice/preview", "POST", scope);
        if (data.job_context.company !== company || data.job_context.title !== title ||
            data.model_revision !== modelRevision || data.jd !== selected.map(i => i.jd).join("\n\n") ||
            data.resume_text !== selected.map(i => i.resume).join("\n\n")) {
          setError("岗位、材料或模型已改变，请重新对照。本次没有调用模型。");
          return;
        }
        setPreview(data);
      } else {
        const result = await request<Answer>("/advice/run", "POST", {
          ...scope, token: preview.token, confirm: true, request_id: crypto.randomUUID(),
        });
        setAnswer(result);
      }
    } catch (cause) {
      setPreview(undefined);
      setError(errorMessage(cause, preview
        ? "没有收到草稿，可能已计费。未自动重发，请先核对平台用量。"
        : "无法预览交接内容。没有调用模型。"));
    } finally {
      lock.current = false;
      setBusy(false);
      onBusyChange?.(false);
    }
  }

  return <section aria-label="网申起草" className="compare-handoff" aria-busy={busy}>
    <h3 tabIndex={-1} ref={header}>{preview ? "交给网申助手的内容" : "从对照结果选择依据"}</h3>
    <strong>{company} · {title}</strong>
    <p className="hint">{source}</p>
    {error && <Notice error>{error}</Notice>}
    {!preview ? <fieldset disabled={busy} className="handoff-fields">
      {pairs.map((item, i) => <label key={item.index} className="handoff-pair">
        <input type="checkbox" checked={selection.includes(item.index)}
          aria-label={"采用第 " + (i + 1) + " 条匹配依据"} onChange={e => {
            setSelection(e.target.checked ? [...selection, item.index] : selection.filter(n => n !== item.index));
            setError("");
          }} />
        <span><b>岗位</b>{item.jd}<b>简历</b>{item.resume}</span>
      </label>)}
      <label>本次网申开放题
        <textarea value={prompt} maxLength={1000} rows={3} placeholder="例如，请简要说明你的个人优势。"
          onChange={event => { setPrompt(event.target.value); setError(""); }} />
      </label>
      <p className="hint">只需题目。薪资、到岗时间等意向请自己填写。</p>
      <button type="button" className="primary" disabled={!selected.length || !prompt.trim()} onClick={proceed}>
        {busy ? "正在核对…" : "预览交接内容"}
      </button>
    </fieldset> : <>
      <div className="handoff-summary">
        <strong>岗位摘录</strong><p>{preview.jd}</p>
        <strong>简历摘录</strong><p>{preview.resume_text}</p>
        <strong>本次网申开放题</strong><p>{prompt.trim()}</p>
      </div>
      {!answer ? <>
        <div className="compare-permission">
          <strong>{preview.model} · {preview.host}</strong>
          <p>只发送本岗位的公司、岗位名称、以上摘录和问题。额外调用一次，可能计费，金额取决于平台。
            含任务说明约 {preview.characters} 字，最多输出 {preview.max_tokens} tokens。失败不重发。</p>
        </div>
        <div className="compare-actions">
          <button type="button" disabled={busy} onClick={() => setPreview(undefined)}>修改选择</button>
          <button type="button" disabled={busy} className="primary" onClick={proceed}>
            {busy ? "正在起草…" : "同意并起草"}
          </button>
        </div>
      </> : <>
        <h3 tabIndex={-1} ref={drafts}>本次网申草稿</h3>
        <p className="hint">离开后草稿会清空，请先核对并复制。</p>
        {answer.review.map((note, i) => <p key={i}>{note}</p>)}
        {answer.drafts.map((draft, i) => <Editable key={i} draft={draft} />)}
      </>}
    </>}
    <button type="button" className="quiet" disabled={busy} onClick={back}>
      <Icon name="back" size={16} />返回对照结果
    </button>
  </section>;
}
