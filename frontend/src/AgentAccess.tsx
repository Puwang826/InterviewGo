import { useEffect, useState } from "react";
import { api, errorMessage, request, type Job, type WorkspaceData } from "./api";
import { Drawer, localTime } from "./Drawer";
import { JobEditor } from "./JobEditor";
import { IntakeRecords } from "./IntakeRecords";
import { prep, type Hypothesis, type MemoryKind, type ReviewInsight } from "./prepApi";
import "./PersonalAssistant/access.css";


type Association = {number: number; job_id: string};
type ImportProps = {batchId: string; refresh: () => void; close: () => void};
type LinkedJob = {job: Job; rows: number[]};

function linkedJobs(rows: Association[], jobs: Job[]): LinkedJob[] {
  const byId = new Map(jobs.map(job => [job.id, job]));
  const linked = new Map<string, LinkedJob>();
  for (const row of rows) {
    const job = byId.get(row.job_id);
    if (!job) continue;
    const entry = linked.get(job.id) ?? {job, rows: []};
    entry.rows.push(row.number);
    linked.set(job.id, entry);
  }
  return Array.from(linked.values());
}

const statusText = {
  planned: "待投", unknown: "进度未知", submitted: "已投", active: "待核对", draft: "申请草稿",
};

export function ImportSummary(props: ImportProps) {
  return <BatchFacts key={props.batchId} {...props} />;
}

function BatchFacts({batchId, refresh, close}: ImportProps) {
  const [snapshot, setSnapshot] = useState<WorkspaceData>();
  const [rows, setRows] = useState<Association[]>([]);
  const [editing, setEditing] = useState<Job>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [attempt, retry] = useState(0);
  const [limit, show] = useState(8);
  useEffect(() => {
    let live = true;
    setError("");
    const path = "/agent-access/imports/" + encodeURIComponent(batchId);
    void Promise.all([request<{items: Association[]}>(path), api.workspace()])
      .then(([links, data]) => {
        if (live) { setRows(links.items); setSnapshot(data); }
      }).catch(cause => {
        if (live) setError(errorMessage(cause, "暂时无法读取这批岗位。"));
      });
    return () => { live = false; };
  }, [attempt, batchId]);

  const linked = linkedJobs(rows, snapshot?.jobs ?? []);
  const applied = linked.filter(({job}) => job.submitted).length;
  const uncertain = linked.filter(({job}) => job.stage === "active" || job.status === "unknown").length;
  const name = snapshot?.imports.find(batch => batch.id === batchId)?.name;
  return <section className="agent-batch" aria-label="核对导入理解">
    <div className="agent-line"><h3>这批记录，我理解得对吗？</h3>
      <button type="button" className="quiet" disabled={!!editing} onClick={close}>跳过</button>
    </div>
    {error ? <div role="alert">{error} <button type="button" onClick={() => retry(n => n + 1)}>重新读取</button></div>
      : !snapshot ? <p role="status">正在核对导入行…</p>
      : !linked.length ? <p>这批还没有可核对的岗位。公司线索和未保存的行不算投递。</p>
      : <>
        <p>{name && <strong>{name} · </strong>}关联 {linked.length} 个岗位，已投 {applied} 个，待核对或进度未知 {uncertain} 个。</p>
        <details>
          <summary>按原表行号核对或纠正</summary>
          <p>这里显示清单的当前记录。修改会同步到投递清单，原表保持不变。</p>
          {notice && <p role="status">{notice}</p>}
          <ul>{linked.slice(0, limit).map(({job, rows: numbers}) =>
            <li key={job.id}>
              <div className="agent-line">
                <div><small>第 {numbers.join("、")} 行 · {statusText[job.stage ?? job.status]}</small>
                  <div>{job.company} · {job.title}</div>
                  {job.applied_on && <small>{job.applied_on}</small>}
                </div>
                {!editing && <button type="button" onClick={() => { setNotice(""); setEditing(job); }}>纠正</button>}
              </div>
              {editing?.id === job.id && <JobEditor job={editing} files={snapshot.files} onClose={(next, message) => {
                setEditing(undefined);
                if (next) { setSnapshot(next); refresh(); }
                if (message) setNotice(message);
              }} />}
            </li>)}</ul>
          {linked.length > limit && <button type="button" onClick={() => show(n => n + 20)}>查看更多</button>}
        </details>
      </>}
    {snapshot && linked.length > 0 && <button type="button" disabled={!!editing} onClick={close}>核对完成</button>}
  </section>;
}

type Knowledge = {
  project_id: string;
  project_name: string;
  question_id: string;
  question: string;
  fragments: {id: string; turn_id: string; kind: MemoryKind; text: string}[];
  memories: {id: string; turn_id: string; text: string}[];
  hypothesis: Hypothesis | null;
};
type KnowledgeProps = {
  openQuestion: (projectId: string, questionId: string) => void;
  close: () => void;
  onControl?: () => void;
  onAssess?: () => void;
};
const labels: Record<MemoryKind, string> = {
  personal: "本人陈述的工作", team: "他人分工", idea: "本人的想法", preference: "本人偏好",
  difficulty: "当时的卡点", method: "有效做法", episode: "提过的事情",
};
const filters = ["全部", "分工", "偏好", "经验与想法", "待核实推测"] as const;
type Filter = typeof filters[number];

function category(kind: MemoryKind): Filter {
  if (kind === "personal" || kind === "team") return "分工";
  return kind === "preference" ? "偏好" : "经验与想法";
}

function ReviewKnowledge({close}: Pick<KnowledgeProps, "close">) {
  const [items, setItems] = useState<ReviewInsight[]>();
  const [error, setError] = useState("");
  const [attempt, reload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    setItems(undefined);
    void prep.reviews(controller.signal)
      .then(result => { if (!controller.signal.aborted) setItems(result); })
      .catch(cause => {
        if (!controller.signal.aborted) setError(errorMessage(cause, "暂时无法读取复盘经验。"));
      });
    return () => controller.abort();
  }, [attempt]);
  const rounds = new Map<string, ReviewInsight[]>();
  for (const item of items ?? []) {
    const group = rounds.get(item.round_id) ?? [];
    group.push(item);
    rounds.set(item.round_id, group);
  }
  return <>
    <div className="agent-actions"><a href="#interviews" onClick={close}>到面试页管理复盘经验</a></div>
    {error ? <p role="alert">{error}</p> : !items ? <p role="status">正在读取…</p>
      : !rounds.size ? <p>还没有可用的复盘经验。</p>
      : Array.from(rounds, ([id, group]) => <article key={id} className="panel-block">
          <h3>{group[0].label}</h3>
          {group.map(item => <div key={item.id}>
            <strong>{labels[item.kind]}</strong> <small>复盘于 {localTime(item.created_at)}</small>
            <p>{item.text}</p>
          </div>)}
        </article>)}
    <button type="button" disabled={!items && !error} onClick={() => reload(n => n + 1)}>刷新记录</button>
  </>;
}

export function AgentKnowledge({openQuestion, close, onControl, onAssess}: KnowledgeProps) {
  const [tab, select] = useState<"求职概况"|"项目备面"|"面试复盘">("求职概况");
  return <Drawer paper title="Agent 对我的了解" close={close}>
    <div className="agent-actions" role="group" aria-label="选择记录来源">
      {(["求职概况","项目备面","面试复盘"] as const).map(item =>
        <button key={item} type="button" aria-pressed={tab === item} onClick={() => select(item)}>{item}</button>)}
      {onControl && <button type="button" className="quiet" onClick={onControl}>日常记忆与权限 →</button>}
    </div>
    {tab === "求职概况" ? <IntakeRecords onAssess={onAssess}/> : tab === "面试复盘" ? <ReviewKnowledge close={close} />
      : <ProjectKnowledge openQuestion={openQuestion} close={close} />}
  </Drawer>;
}

function ProjectKnowledge({openQuestion, close}: KnowledgeProps) {
  const [items, setItems] = useState<Knowledge[]>();
  const [error, setError] = useState("");
  const [attempt, reload] = useState(0);
  const [filter, choose] = useState<Filter>("全部");
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    setItems(undefined);
    void request<{items: Knowledge[]}>("/agent-access/knowledge", "GET", undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setItems(result.items); })
      .catch(cause => {
        if (!controller.signal.aborted) setError(errorMessage(cause, "暂时无法读取可用的记忆。"));
      });
    return () => controller.abort();
  }, [attempt]);
  const shown = items?.flatMap(item => {
    const fragments = item.fragments.filter(f => filter === "全部" || filter === category(f.kind));
    const memories = filter === "全部" || filter === "经验与想法" ? item.memories : [];
    const guess = filter === "全部" || filter === "待核实推测" ? item.hypothesis : null;
    if (!(fragments.length || memories.length || guess)) return [];
    return [<article key={item.project_id + "/" + item.question_id} className="panel-block">
      <small>{item.project_name}</small>
      <h3>{item.question}</h3>
      {fragments.map(f => <div key={f.id}><strong>{labels[f.kind]}</strong><p>{f.text}</p></div>)}
      {memories.map(m => <div key={m.id}><strong>手写概括</strong><p>{m.text}</p></div>)}
      {guess && <div className="agent-guess"><strong>助手推测 · 未经你确认</strong><p>{guess.statement}</p>
        <details><summary>查看依据</summary>
          {guess.evidence.map((e, index) => <p key={index}>{labels[e.kind]} · {e.text}</p>)}
        </details>
      </div>}
      <button type="button" onClick={() => { close(); openQuestion(item.project_id, item.question_id); }}>
        回原题查看与管理
      </button>
    </article>];
  });
  return <>
    <div className="agent-actions" role="group" aria-label="按类型查看">
      {filters.map(value => <button type="button" key={value} aria-pressed={filter === value}
        onClick={() => choose(value)}>{value}</button>)}
    </div>
    {error ? <p role="alert">{error}</p> : !shown ? <p role="status">正在读取…</p>
      : shown.length ? shown : <p>当前还没有这类记录。</p>}
    <button type="button" disabled={!items && !error} onClick={() => reload(n => n + 1)}>刷新记录</button>
  </>;
}
