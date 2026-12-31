import { useEffect, useState } from "react";
import { api, RequestError, type Job, type Snapshot } from "./api";
import "./styles.css";

const icons = {
  refresh: "M20 10a8 8 0 1 0-1.8 7M20 4v6h-6",
  arrow: "M5 12h14m-6-6 6 6-6 6",
  edit: "m15 5 4 4M4 20l4.5-1 12-12-3.5-3.5-12 12z",
  chat: "M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H9l-6 4zM8 9h8m-8 4h5",
  check: "m5 12 5 5 9-10",
  open: "M14 4h6v6M20 4 9 15M9 5H4v15h15v-5",
  case: "M8 7V4h8v3M3 7h18v13H3zM3 12q9 4 18 0M12 13v3",
};

function Icon({ name }: { name: keyof typeof icons }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={icons[name]} />
    </svg>
  );
}

interface PanelProps {
  data: Snapshot;
  disabled: boolean;
  save: (action: () => Promise<Snapshot>) => Promise<boolean>;
}

function displayTitle(job: Job, jobs: Job[]) {
  const ambiguous = jobs.some(other => other.id !== job.id && other.title === job.title);
  return ambiguous ? `${job.title}（${job.id}）` : job.title;
}

function TaskPanel({ data: { task, jobs }, disabled, save }: PanelProps) {
  const [selected, select] = useState<Job>();
  const recorded = jobs.find(job => job.id === task?.job_id);
  const chosen = recorded ?? jobs.find(job => job.id === selected?.id && job.revision === selected?.revision);
  const labels = { waiting: "等待选择", completed: "已完成", conflict: "需要重新核对" };

  return (
    <section className="panel task">
      <div className="panel-heading">
        <h2><Icon name="chat" />对话任务</h2>
        <span className={task?.status} role="status">{task ? labels[task.status] : "未发起"}</span>
      </div>
      <div className="prompt">
        <span>模拟输入</span>
        <strong>星舟已经投了</strong>
      </div>
      {task?.status === "waiting" ? (
        <form onSubmit={event => {
          event.preventDefault();
          if (chosen && !disabled) void save(() => api.resume(task.id, chosen.id));
        }}>
          <fieldset disabled={disabled}>
            <legend>{recorded ? "上次选岗后提交中断，请再次确认。" : "你投的是星舟的哪个岗位？"}</legend>
            {jobs.map(job => (
              <label className="choice" key={job.id}>
                <input type="radio" name="job" value={job.id}
                  disabled={!!recorded}
                  checked={job.id === chosen?.id} onChange={() => select(job)} />
                <span>{displayTitle(job, jobs)}</span>
                {job.submitted && <small>已投</small>}
              </label>
            ))}
          </fieldset>
          {chosen?.submitted && <p>该岗位已记录，再次确认不会重复计数。</p>}
          <button className="primary" disabled={disabled || !chosen}>
            确认已投<Icon name="check" />
          </button>
        </form>
      ) : (
        <>
          {!task && <p>星舟有两个岗位。发起核对后，助手会等你选定岗位，再记录投递。</p>}
          {task?.status === "completed" && (
            <p>已核对{recorded && <strong>「{displayTitle(recorded, jobs)}」</strong>}的投递记录。重复确认同一岗位只计一次。</p>
          )}
          {task?.status === "conflict" && <p>核对期间岗位记录已变化。请按最新记录重新选择。</p>}
          <button className="primary" disabled={disabled} onClick={() => void save(api.start)}>
            {task ? "重新发起核对" : "发起核对"}<Icon name="arrow" />
          </button>
        </>
      )}
    </section>
  );
}

function JobList({ data: { jobs }, disabled, save }: PanelProps) {
  const [draft, edit] = useState<{ job: Job; title: string }>();
  const count = jobs.filter(job => job.submitted).length;

  return (
    <section className="panel records">
      <div className="panel-heading">
        <h2><Icon name="case" />岗位记录</h2>
        <span>已投 <b>{count}</b> / {jobs.length}</span>
      </div>
      <ul>
        {jobs.map(job => (
          <li key={job.id}>
            <div className="record">
              <div className="title">
                <strong>{displayTitle(job, jobs)}</strong>
                <small>星舟 <span>·</span> 修订 {job.revision}</small>
              </div>
              <span className={job.submitted ? "submitted badge" : "badge"}>
                {job.submitted ? "已投" : "未记录"}
              </span>
              <button className="edit" disabled={disabled || !!draft} aria-label={`改名 · ${displayTitle(job, jobs)}`}
                onClick={() => edit({ job, title: job.title })}>
                <Icon name="edit" />改名
              </button>
            </div>
            {draft?.job.id === job.id && (
              <form className="rename" onSubmit={async event => {
                event.preventDefault();
                const title = draft.title.trim();
                if (disabled || job.revision !== draft.job.revision || !title || title === job.title) return;
                if (await save(() => api.rename(draft.job, title))) edit(undefined);
              }}>
                <input autoFocus aria-label="新岗位名称" maxLength={80} value={draft.title} disabled={disabled}
                  onChange={event => edit({ ...draft, title: event.target.value })}
                  onKeyDown={event => {
                    if (event.key === "Escape" && !event.nativeEvent.isComposing) edit(undefined);
                  }} />
                <button type="button" disabled={disabled} onClick={() => edit(undefined)}>取消</button>
                {job.revision !== draft.job.revision ? (
                  <button type="button" disabled={disabled} onClick={() => edit({ ...draft, job })}>
                    按新修订编辑
                  </button>
                ) : (
                  <button className="primary" disabled={disabled || !draft.title.trim() || draft.title.trim() === job.title}>
                    保存
                  </button>
                )}
              </form>
            )}
          </li>
        ))}
      </ul>
      <a href="/d0" target="_blank" rel="noopener noreferrer">在新标签页打开<Icon name="open" /></a>
    </section>
  );
}

export default function App() {
  const [data, setData] = useState<Snapshot>();
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<RequestError>();

  async function run(action: () => Promise<Snapshot>) {
    setBusy(true);
    try {
      setData(await action());
      setError(undefined);
      return true;
    } catch (cause) {
      const reading = action === api.read;
      const message = cause instanceof RequestError ? cause.message
        : reading ? "无法读取本机数据，请检查服务是否已启动。" : "未收到操作结果，暂时无法确认是否保存。";
      setError(new RequestError(message, reading || !(cause instanceof RequestError) || cause.needsRefresh));
      return false;
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => { void run(api.read); }, []);
  const disabled = busy || !!error?.needsRefresh;

  return (
    <>
      <header>
        <div className="container bar">
          <div className="brand"><img src="/mark.svg" alt="" width="34" height="34" />InterviewGo</div>
          <span className="environment">D0 验证台</span>
          <button disabled={busy} onClick={() => void run(api.read)}>
            <Icon name="refresh" />{busy ? "同步中" : "刷新"}
          </button>
        </div>
      </header>
      <main className="container">
        <h1>投递核对</h1>
        <p>使用星舟的两个模拟岗位验证本机保存与恢复。所有操作都不会向招聘网站提交申请。</p>
        {error && (
          <div className="error" role="alert">
            <span>{error.message}</span>
            {error.needsRefresh && (
              <button disabled={busy} onClick={() => void run(api.read)}>读取最新状态</button>
            )}
          </div>
        )}
        {data ? (
          <>
            <div className="workspace" aria-busy={busy}>
              <TaskPanel key={data.task?.id} data={data} disabled={disabled} save={run} />
              <JobList data={data} disabled={disabled} save={run} />
            </div>
            <div className="guide">
              <div>
                <h3>暂停后恢复</h3>
                <p>等待选岗时重启本机服务，再刷新页面，继续同一任务。</p>
              </div>
              <div>
                <h3>双标签页改名</h3>
                <p>在两个标签页修改同一岗位，先后保存，检查旧修订是否被拦截。</p>
              </div>
            </div>
            <footer>
              <span>SQLite {data.sqlite_version}</span>
              <span>模拟模型</span>
              {data.task && <span>任务 ID <code>{data.task.id}</code></span>}
            </footer>
          </>
        ) : busy && <p role="status">正在读取本机数据…</p>}
      </main>
    </>
  );
}
