import { useEffect, useRef, useState } from "react";
import { errorMessage, type FileItem, type Profile, request } from "./api";
import { modelAvailable } from "./ImportConsent";
import { ComparisonHandoff } from "./ComparisonHandoff";
import { ComparisonNote } from "./ComparisonNote";
import { jobResumeName, resumeOptions } from "./JobResumeChoice";
import { Picker } from "./Picker";
import { Icon, Notice } from "./ui";
import "./Comparison.css";

interface Props {
  jobId: string;
  company: string;
  title: string;
  jd: string;
  resumes: FileItem[];
  profile: Profile;
  onClose: () => void;
  onBusyChange?: (busy: boolean) => void;
}

interface Materials {
  mode: "compare";
  job_id: string;
  resume_id: string | null;
  resume_text?: string;
  jd: string;
  prompt?: string;
}

export interface Preview {
  token: string;
  job_context: { company: string; title: string };
  jd: string;
  resume_text: string;
  model: string;
  model_revision: number;
  host: string;
  characters: number;
  max_tokens: number;
}

const kinds = { match: "有依据", conflict: "明确冲突", missing: "本次未体现" };

interface Finding {
  kind: keyof typeof kinds;
  jd: string;
  resume: string | null;
  reason: string;
}

interface Report {
  items: Finding[];
  handoff_token?: string;
  usage: { duration_ms: number; input_tokens: number | null; output_tokens: number | null };
}

type Step = { materials: Materials; preview: Preview; name: string };

function canExtract(file: FileItem) {
  return /\.(pdf|docx|md|txt)$/i.test(file.name);
}

function Findings({ items, usage }: Report) {
  return <div className="compare-findings">
    {Object.entries(kinds).map(([key, label]) => {
      const rows = items.filter(item => item.kind === key);
      if (!rows.length) return null;
      return <section key={key}>
        <h4 className={"compare-kind " + key}>{label} · {rows.length}</h4>
        {rows.map((item, i) => <article key={i}>
          <dl>
            <dt>岗位</dt><dd>{item.jd}</dd>
            {item.resume && <><dt>简历</dt><dd>{item.resume}</dd></>}
          </dl>
          <p>{item.reason}</p>
        </article>)}
      </section>;
    })}
    <details><summary>本次用量</summary>
      <p>用时 {(usage.duration_ms / 1000).toFixed(1)} 秒
        {usage.input_tokens != null && usage.output_tokens != null &&
          <> · 输入 {usage.input_tokens} / 输出 {usage.output_tokens} tokens</>}</p>
    </details>
  </div>;
}

export function Comparison(props: Props) {
  return <ComparisonPanel key={props.jobId} {...props} />;
}

function ComparisonPanel({ jobId, company, title, jd, resumes, profile, onClose, onBusyChange }: Props) {
  const files = resumes.filter(file => file.kind === "resume");
  const [description, setDescription] = useState(jd);
  const [resume, setResume] = useState(() => {
    if (!files.length) return "paste";
    const readable = files.filter(canExtract);
    if (readable.length === 1) return readable[0].id;
    return files.length === 1 ? files[0].id : "";
  });
  const [excerpt, setExcerpt] = useState<string | undefined>();
  const [question, setQuestion] = useState("");
  const [pending, setPending] = useState<"preview" | "run">();
  const [error, setError] = useState("");
  const [step, setStep] = useState<Step>();
  const [last, setLast] = useState<(Step & Report)>();
  const [handoff, setHandoff] = useState(false);
  const locked = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const file = files.find(item => item.id === resume);
  const needsText = !!file && !canExtract(file);
  const manual = resume === "paste" || needsText || excerpt !== undefined;
  const hasResume = manual ? !!excerpt?.trim() : !!file;
  const enabled = !!description.trim() && hasResume && !pending;

  useEffect(() => {
    if (!pending) heading.current?.focus();
  }, [step, last, pending]);

  function lock(state?: "preview" | "run") {
    locked.current = !!state;
    setPending(state);
    onBusyChange?.(!!state);
  }

  async function prepare() {
    if (!enabled || locked.current) return;
    const materials: Materials = {
      mode: "compare", job_id: jobId, jd: description.trim(),
      resume_id: file?.id ?? null,
      ...(manual ? { resume_text: excerpt?.trim() } : {}),
      ...(question.trim() ? { prompt: question.trim() } : {}),
    };
    lock("preview");
    setError("");
    try {
      const preview = await request<Preview>("/advice/preview", "POST", materials);
      if (preview.job_context.company !== company || preview.job_context.title !== title ||
        preview.model_revision !== profile.revision) {
        setError("岗位或模型设置已更改，请刷新工作台后再核对。没有调用模型。");
        return;
      }
      const name = file ? jobResumeName(files, file.id) + (manual ? " · 本次摘录" : "") : "本次粘贴的简历";
      setStep({ materials, preview, name });
    } catch (cause) {
      setError(errorMessage(cause, "未能在本机预览，请检查应用连接。没有调用模型。"));
    } finally {
      lock();
    }
  }

  async function compare() {
    if (!step || locked.current) return;
    lock("run");
    setError("");
    try {
      const report = await request<Report>("/advice/run", "POST", {
        ...step.materials, token: step.preview.token, confirm: true, request_id: crypto.randomUUID(),
      });
      setLast({ ...step, ...report });
      setQuestion("");
    } catch (cause) {
      setError(errorMessage(cause, "没有收到结果，可能已计费。没有自动重发，请先核对平台用量。"));
    } finally {
      // 无论是否收到结果都要重新预览和确认。保留上次已完成的对照，避免把失败当成新结论。
      setStep(undefined);
      lock();
    }
  }

  function revise(text?: string) {
    if (text !== undefined) setExcerpt(text);
    setStep(undefined);
    setLast(undefined);
    setError("");
  }

  return <section className="comparison" aria-busy={!!pending}>
    <div>
      <h3 ref={heading} tabIndex={-1}>{step ? "确认发送范围" : last ? "对照结果" : "单岗简历对照"}</h3>
      <p className="hint">{company} · {title}</p>
    </div>
    {!!error && <Notice error>{error}</Notice>}
    {step ? <>
      <div className="compare-scope">
        <strong>{step.name}</strong>
        <p>只发送以下文字，可先移除联系方式。</p>
        <details>
          <summary>岗位描述 · {step.materials.jd.length} 字</summary>
          <div>{step.materials.jd}</div>
        </details>
        <details open>
          <summary>简历文字 · {step.preview.resume_text.length} 字</summary>
          <div>{step.preview.resume_text}</div>
        </details>
        {step.materials.prompt && <p>本次追问 · {step.materials.prompt}</p>}
        <button type="button" disabled={!!pending} onClick={() => revise(step.preview.resume_text)}>
          <Icon name="edit" size={15} />调整简历文字
        </button>
      </div>
      <div className="compare-permission">
        <strong>{step.preview.model} · {step.preview.host}</strong>
        <p>调用一次，可能计费。</p>
        <details>
          <summary>调用详情</summary>
          <p>含任务说明约 {step.preview.characters} 字，最多输出 {step.preview.max_tokens} tokens。
            失败不会自动重发。金额以服务商为准。</p>
        </details>
        {!modelAvailable(profile) && <p>要继续对照，请先在模型设置中补充密钥。</p>}
      </div>
      <div className="compare-actions">
        <button type="button" disabled={!!pending} onClick={() => setStep(undefined)}>取消发送</button>
        <button type="button" className="primary" disabled={!!pending || !modelAvailable(profile)}
          onClick={compare}>{pending ? "正在对照…" : "同意并对照"}</button>
      </div>
    </> : <>
      {last ? <>
        <strong>{last.name}</strong>
        {last.materials.prompt && <p>上次提问 · {last.materials.prompt}</p>}
        <Findings items={last.items} usage={last.usage} />
        {!handoff && !!last.items.length && <ComparisonNote key={last.preview.token}
          requirements={Array.from(new Set(last.items.map(item=>item.jd)))} />}
        {last.handoff_token && (handoff ? <ComparisonHandoff
          token={last.handoff_token} source={last.name} jobId={jobId} company={company} title={title}
          modelRevision={last.preview.model_revision} onBusyChange={onBusyChange}
          pairs={last.items.flatMap((item, index) => item.kind === "match" && item.resume
            ? [{ index, jd: item.jd, resume: item.resume }] : [])}
          back={() => setHandoff(false)} /> :
          <button type="button" className="compare-handoff-open" disabled={!!pending}
            onClick={() => { setError(""); setHandoff(true); }}>
            用匹配依据起草网申 <Icon name="arrow" size={16} />
          </button>)}
        {!handoff && <>
        <label>继续就这版简历和岗位提问
          <textarea value={question} maxLength={1000} rows={2} disabled={!!pending}
            placeholder="例如，哪些项目能体现工具调用经验？" onChange={event => setQuestion(event.target.value)} />
        </label>
        <div className="compare-actions">
          <button type="button" disabled={!!pending} onClick={() => { setQuestion(""); revise(); }}>更换材料</button>
          <button type="button" className="primary" disabled={!enabled || !question.trim()} onClick={prepare}>
            {pending ? "正在读取…" : "预览追问"}
          </button>
        </div>
        </>}
      </> : <>
        <fieldset disabled={!!pending} className="compare-fields" onChange={() => setError("")}>
          <label>岗位描述原文
            <textarea value={description} maxLength={16000} rows={5}
              spellCheck={false} placeholder="粘贴招聘页上的职责和要求"
              onChange={event => setDescription(event.target.value)} />
          </label>
          <label>本次简历
            <Picker label="本次简历" value={resume} disabled={!!pending} searchable={!!files.length}
              placeholder="搜索简历或版本" onChange={id => {
                setResume(id); setExcerpt(undefined); setError("");
              }} options={[
                ...(files.length ? [{value:"", label:"请选择一个版本"}] : []),
                ...resumeOptions(files),
                {value:"paste", label:"粘贴一版简历"},
              ]}/>
          </label>
          {file && !needsText && <label className="compare-toggle">
            <input type="checkbox" checked={manual}
              onChange={event => setExcerpt(event.target.checked ? "" : undefined)} />
            改用手动摘录
          </label>}
          {manual && <label>{needsText ? "请粘贴这版简历的文字" : "简历文字"}
            <textarea value={excerpt ?? ""} maxLength={16000} rows={6}
              spellCheck={false} onChange={event => setExcerpt(event.target.value)}
              placeholder="粘贴本次要比较的简历文字，可以移除联系方式。"/>
          </label>}
        </fieldset>
        <div className="compare-actions">
          <button type="button" className="primary" disabled={!enabled} onClick={prepare}>
            {pending ? "正在读取…" : "预览本次内容"}
          </button>
        </div>
      </>}
      {!handoff && <button type="button" className="quiet" disabled={!!pending} onClick={onClose}>
        <Icon name="back" size={16}/>返回岗位
      </button>}
    </>}
  </section>;
}
