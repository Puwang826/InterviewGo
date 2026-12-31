import { useEffect, useState, type ComponentType, type ReactNode } from "react";
import type { FileKind, ImportSummary, Job, RecentItem } from "./api";
import { DayPlan } from "./DayPlan";
import { InterviewNudge } from "./InterviewNudge";
import type { Round } from "./interviewApi";
import { Companion, Icon, Notice } from "./ui";

// open 只接收服务复核后的本机定位信息，原话可以带回讨论区，授权不随之转移。
export type ReadTarget = Pick<RecentItem, "kind" | "id" | "revision" | "question_id">;
export interface DeskAssistantProps {
  entry: "home" | "jobs" | "library" | "prep" | "interviews";
  onCalendar?: (target: { date: string; week?: boolean; id?: string; nonce: string }) => void;
  calendarView?: { day: string; week: boolean; id?: string; mode?: "list" | "create" | "editing" };
  input: string;
  onInput: (text: string) => void;
  onControl?: () => void;
  grantEpoch?: number;
  disabled: boolean;
  open: (item: ReadTarget, lookup?: { message: string; requestId: string }) => void;
  onBusy: (busy: boolean) => void;
  navigate: (section: "jobs" | "files" | "prep" | "interviews" | "day-plan") => void;
  record: {
    model: string; host: string; revision: number; disabled: boolean;
    submit: (message: string, revision: number) => Promise<boolean>;
  };
}
export type DeskAssistant = ComponentType<DeskAssistantProps>;

export function PeekingCat() {
  return <span className="desk-cat" aria-hidden="true"><Companion className="intro-companion" size={74} /></span>;
}

interface Imports {
  disabled: boolean;
  pick: (kind: FileKind) => void;
  excel?: () => void;
  web?: () => void;
}

export function FileActions({ disabled, pick, excel, web }: Imports) {
  return <>
    {excel && <button type="button" disabled={disabled} aria-label="投递表" onClick={excel}>
      <Icon name="table" size={16} />投递表
    </button>}
    <button type="button" disabled={disabled} onClick={() => pick("resume")}>
      <Icon name="resume" size={16} />简历
    </button>
    <button type="button" disabled={disabled} onClick={() => pick("material")}>
      <Icon name="folder" size={16} />知识文档
    </button>
    {web && <button type="button" disabled={disabled} onClick={web}>
      <Icon name="link" size={16} />博文链接
    </button>}
  </>;
}


const today = new Intl.DateTimeFormat("zh-CN", {month:"long",day:"numeric",weekday:"long"});

export function TodayLabel() {
  const [day, setDay] = useState(() => new Date());
  useEffect(() => {
    const midnight = new Date();
    midnight.setHours(24,0,1,0);
    const timer = window.setTimeout(() => setDay(new Date()), midnight.getTime() - Date.now());
    return () => window.clearTimeout(timer);
  }, [day]);
  return <time className="desk-date" dateTime={day.toISOString()}>{today.format(day)}</time>;
}

export function HomeComposer({disabled, first, assistant, pick, excel, web}: Imports & { first: boolean; assistant: ReactNode }) {
  return <div className="desk-start">
    <TodayLabel />
    <h1>{first ? "从哪件事开始？" : "今天想做什么？"}</h1>
    {assistant}
    <div className="desk-imports">
      <FileActions disabled={disabled} pick={pick} excel={excel} web={web} />
    </div>
  </div>;
}

const statuses = [
  ["submitted", "已投"], ["planned", "待投"], ["unknown", "进度未知"],
] as const;

function JobProgress({ jobs, go }: { jobs: Job[]; go: () => void }) {
  // 草稿和待核对沿用清单的 status。stage 只决定提醒，不能重复累计。
  const counts = { submitted: 0, planned: 0, unknown: 0 };
  for (const job of jobs) counts[job.status]++;
  const visible = statuses.filter(([key]) => counts[key]);
  return <button className="desk-progress desk-text" onClick={go}>
    <span className="desk-counts">
      {visible.map(([key, title]) => <span key={key}><b>{counts[key]}</b> {title}</span>)}
    </span>
    <span className="desk-meter" aria-hidden="true">
      {visible.map(([key]) => <i key={key} className={key} style={{ flexGrow: counts[key] }} />)}
    </span>
  </button>;
}

interface ActivityProps {
  hints: ReadonlyMap<string,string>;
  items?: RecentItem[];
  error: boolean;
  retry: () => void;
  open: (item: RecentItem) => void;
  disabled: boolean;
  draft?: ImportSummary;
  resumeImport: () => void;
}

export function DeskImports({ draft, resumeImport, ...actions }: Imports & Pick<ActivityProps, "draft" | "resumeImport">) {
  return <section className="desk-import-page" aria-label="可导入的内容">
    {draft && <div className="import-draft">
      <div className="row-title">
        <strong>导入草稿</strong>
        <small>{draft.name}{draft.sheet && " · " + draft.sheet}</small>
      </div>
      <button disabled={actions.disabled} onClick={resumeImport}>继续核对<Icon name="arrow" size={16} /></button>
    </div>}
    <div className="desk-imports"><FileActions {...actions} /></div>
  </section>;
}

function RecentError({ retry }: Pick<ActivityProps, "retry">) {
  return <Notice error>暂时无法读取最近记录。<button onClick={retry}>重新读取</button></Notice>;
}

interface TodayProps extends ActivityProps {
  rounds?: Round[];
  onCalendar?: DeskAssistantProps["onCalendar"];
  jobs: Job[];
  goJobs: () => void;
  showJob: (id: string) => void;
  pending: boolean;
  hiddenJob?: string;
  dismiss: (key: string) => void;
}

export function Today(props: TodayProps) {
  const { items, jobs, disabled } = props;
  const review = jobs.find(job => job.stage === "active");
  const key = review && review.id + "-" + review.revision;
  const last = items?.find(item => item.kind === "question" || item.kind === "project")
    ?? items?.find(item => item.kind !== "job" || item.id !== review?.id);
  return <section className="desk-today" aria-label="今日计划">
    <InterviewNudge inPlan rounds={props.rounds} onCalendar={props.onCalendar} disabled={disabled}/>
    {props.error && <RecentError retry={props.retry} />}
    <DayPlan jobs={jobs} items={items} disabled={disabled} open={props.open} last={last} hints={props.hints}
      reminder={key !== props.hiddenJob ? review?.id : undefined} pending={props.pending}>
    {(last || jobs.length > 0) && <div className="desk-status-pair">
    {last && <div className="desk-summary">
      <span><Icon name="history" size={15} />继续上次</span>
      <button className="desk-text desk-resume" disabled={disabled} onClick={() => props.open(last)}>
        <span>
          <strong>{last.title}</strong>
          <small>{last.subtitle || kinds[last.kind]}{last.kind === "file" && props.hints.get(last.id)}</small>
        </span>
        <Icon name="arrow" size={16} />
      </button>
    </div>}
    {jobs.length > 0 && <div className="desk-summary">
      <span><Icon name="briefcase" size={15} />投递进展</span>
      <div className="desk-breakdown">
        <JobProgress jobs={jobs} go={props.goJobs} />
        {review && key && key !== props.hiddenJob && <span className="desk-reminder">
          <button className="desk-text" disabled={disabled} onClick={() => props.showJob(review.id)}>
            {review.company}待核对
          </button>
          <button className="desk-text" aria-label="暂时忽略提醒" onClick={() => props.dismiss(key)}>
            <Icon name="close" size={14} />
          </button>
        </span>}
      </div>
    </div>}
    </div>}
    {props.pending && <div className="desk-summary">
      <span>投递记录</span>
      <button className="desk-text" onClick={props.goJobs}>查看上次记录的处理进度<Icon name="arrow" size={16} /></button>
    </div>}
    </DayPlan>
  </section>;
}

const kinds = { job: "岗位", file: "资料", project: "备面条目", question: "备面问题" };
const date = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" });

export function DeskHistory({ items, error, retry, disabled, open, draft, resumeImport, hints }: ActivityProps) {
  return <section className="desk-history">
    <div className="desk-heading"><h1>最近记录</h1></div>
    {draft && <button className="desk-text" onClick={resumeImport} disabled={disabled}>
      继续核对 · {draft.name}<Icon name="arrow" size={16} />
    </button>}
    {error ? <RecentError retry={retry} /> : !items ? <p role="status">正在读取最近记录…</p> :
      !items.length && !draft && <p className="empty">添加岗位、保存资料或开始备面后，可以在这里继续。</p>}
    {items?.map(item => <button className="desk-log" key={[item.kind, item.id, item.question_id].join("/")}
      disabled={disabled} onClick={() => open(item)}>
      <span className="desk-category">{kinds[item.kind]}</span>
      <span><strong>{item.title}</strong><small>{item.subtitle}{item.kind === "file" && hints.get(item.id)}</small></span>
      <time dateTime={item.at}>{Number.isNaN(Date.parse(item.at)) ? "" : date.format(new Date(item.at))}</time>
      <Icon name="right" size={15} />
    </button>)}
  </section>;
}
