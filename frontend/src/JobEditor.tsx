import { useEffect, useRef, useState } from "react";
import { api, ApiError, errorMessage, type FileItem, type Job, type WorkspaceData } from "./api";
import { JobResumeChoice, jobResumeName } from "./JobResumeChoice";
import { Icon } from "./ui";

const progress = { submitted: "已投", planned: "待投", unknown: "进度未知", active: "待核对", draft: "申请草稿" };
const progressLabel = (job: Job) => progress[job.stage ?? job.status];

function editHint(job: Job, status: Job["status"]) {
  if (job.submitted && status !== "submitted") {
    return "保存后将清空投递日期、申请入口和开始时间，解除实际简历关联。简历原件仍在资料库。";
  }
  if (job.stage && status === "unknown") {
    return "保存后不再标为“" + progressLabel(job) + "”，并清空申请入口和开始时间。岗位链接仍可保留。";
  }
  if (job.stage && status === "planned") {
    return "保存后仍为" + progressLabel(job) + "。如还没投，可在岗位详情中回到待投。";
  }
  return status === "submitted" ? "日期不确定时可以留空。" : "只有已投岗位可以填写投递日期。";
}

function validLink(value: string) {
  if (!/^https?:\/\//i.test(value) || /[\s\\<>"]/.test(value)) return false;
  try {
    const url = new URL(value);
    return !!url.host && !url.username && !url.password && url.port !== "0";
  } catch {
    return false;
  }
}

interface Props {
  job: Job;
  files?: FileItem[];
  onClose: (snapshot?: WorkspaceData, message?: string) => void;
}

export function JobEditor({ job, files = [], onClose }: Props) {
  const [company, setCompany] = useState(job.company);
  const [title, setTitle] = useState(job.title);
  const [status, setStatus] = useState(job.status);
  const [date, setDate] = useState(job.applied_on ?? "");
  const [resume, setResume] = useState(job.resume_id ?? "");
  const [url, setUrl] = useState(job.url ?? "");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<{ text: string; refresh: boolean }>();
  const [latest, setLatest] = useState<WorkspaceData>();
  const form = useRef<HTMLFormElement>(null);
  const submitted = status === "submitted";
  const resumeChanged = submitted && resume !== (job.resume_id ?? "");
  const available = latest?.files ?? files;
  const fields = {
    company: company.trim(), title: title.trim(), status,
    applied_on: submitted && date ? date : null,
    url: url.trim() || null,
    ...(resumeChanged ? { resume_id: resume || null } : {}),
  };
  const dirty = resumeChanged || fields.company !== job.company || fields.title !== job.title ||
    fields.status !== job.status || fields.applied_on !== job.applied_on || fields.url !== job.url;
  const invalid = !fields.company ? "请填写公司名称。" : !fields.title ? "请填写岗位名称。" :
    resumeChanged && resume && !available.some(f => f.kind === "resume" && f.id === resume)
      ? "所选简历已不可用，请重新选择。" :
    fields.url && !validLink(fields.url) ? "请填写以 http:// 或 https:// 开头的有效岗位链接，或留空。" : "";
  const current = latest?.jobs.find(item => item.id === job.id);
  const stale = !!latest && current?.revision !== job.revision;
  const canSave = dirty && !invalid && !pending && !error?.refresh && !stale;

  useEffect(() => {
    form.current?.scrollIntoView({ block: "nearest" });
  }, []);

  useEffect(() => {
    if (!dirty) return;
    function warn(event: BeforeUnloadEvent) { event.preventDefault(); }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  async function save() {
    if (!canSave) return;
    setPending(true);
    try {
      const snapshot = await api.updateJob(job, fields);
      const saved = snapshot.jobs.find(item => item.id === job.id);
      onClose(snapshot, saved ? `已更新「${saved.company} · ${saved.title}」，当前进度为${progressLabel(saved)}。` : "已保存修改。");
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        // 同名或相同链接可以就地修正。版本冲突时只读对照，不重发保存请求。
        await refresh(cause.message);
        return;
      }
      const needRefresh = !(cause instanceof ApiError) || cause.status !== 422;
      setError({ text: errorMessage(cause, "暂时无法确认是否保存成功，请刷新记录核对。"), refresh: needRefresh });
      setPending(false);
    }
  }

  async function refresh(conflict?: string) {
    setPending(true);
    try {
      // 保留编辑框中的输入。看到其他窗口的修改后，必须回到最新记录上重新编辑。
      const snapshot = await api.workspace();
      setLatest(snapshot);
      const unchanged = snapshot.jobs.some(item => item.id === job.id && item.revision === job.revision);
      setError(unchanged && conflict ? { text: conflict, refresh: false } : undefined);
    } catch (cause) {
      setError({ text: errorMessage(cause, "暂时无法读取记录，本次输入已保留。"), refresh: true });
    } finally {
      setPending(false);
    }
  }

  return (
    <form className="job-editor" ref={form} aria-label={`编辑投递 · ${job.company} · ${job.title}`}
      onSubmit={event => { event.preventDefault(); void save(); }}>
      <fieldset disabled={pending} className="job-edit-fields"
        onChange={() => { if (error && !error.refresh) setError(undefined); }}>
        <label>公司名称
          <input value={company} maxLength={120} required onChange={event => setCompany(event.target.value)} />
        </label>
        <label>岗位名称
          <input value={title} maxLength={4300} required onChange={event => setTitle(event.target.value)} />
        </label>
        <label>投递进度
          <select aria-label="投递进度" value={status} onChange={event => setStatus(event.target.value as Job["status"])}>
            <option value="submitted">已投</option>
            <option value="planned">{job.stage ? progress[job.stage] : "待投"}</option>
            <option value="unknown">进度未知</option>
          </select>
        </label>
        <div className="job-edit-date">
          <label>投递日期
            <input type="date" disabled={!submitted} min="0001-01-01" max="9999-12-31"
              value={submitted ? date : ""} onChange={event => setDate(event.target.value)} />
          </label>
          {submitted && date && <button type="button" aria-label="清空日期" onClick={() => setDate("")}>清空</button>}
        </div>
        <div className="job-edit-link">
          <label>岗位链接
            <input type="url" spellCheck={false} maxLength={4096} placeholder="https://…（可留空）"
              value={url} onChange={event => setUrl(event.target.value)} />
          </label>
          {url && <button type="button" aria-label="清空链接" title="清空链接" onClick={() => {
            setUrl("");
            if (error && !error.refresh) setError(undefined);
          }}>
            <Icon name="close" size={16} />
          </button>}
        </div>
        {submitted && <JobResumeChoice files={available} value={resume} change={setResume} />}
      </fieldset>
      {stale && <div className="job-edit-conflict" role="alert">
        {current ? <>
          <strong>其他页面已修改这条记录。上方保留了你的输入，请与最新记录核对。</strong>
          <p>{current.company} · {current.title} · {progressLabel(current)} · {current.applied_on ?? "无投递日期"}</p>
          <p>{current.url ?? "无岗位链接"}</p>
          {current.submitted && <p>实际使用的简历 · {jobResumeName(available,current.resume_id)}</p>}
        </> : "当前清单里已经找不到这条记录，本次输入未保存。"}
      </div>}
      {error && <div className="job-edit-error" role="alert">
        <span>{error.text}</span>
        {error.refresh && <button type="button" disabled={pending} onClick={() => void refresh()}>刷新记录</button>}
      </div>}
      <div className="job-edit-actions">
        {invalid ? <p role="alert">{invalid}</p> :
          <p role="status">{!resumeChanged ? editHint(job, status) : resume
            ? "保存后，这次投递将关联「" + jobResumeName(available,resume) + "」。"
            : "保存后将解除本次简历关联，资料库原件保留。"}</p>}
        <button type="button" disabled={pending} onClick={() => onClose(latest)}>{stale ? "关闭并查看最新记录" : "取消"}</button>
        {!stale && <button className="primary" disabled={!canSave}>{pending ? "处理中…" : "保存修改"}</button>}
      </div>
    </form>
  );
}
