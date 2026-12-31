import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError, errorMessage, parseAddress, request, withUsage, type ModelUsage } from "./api";
import { readAutonomy, type Autonomy, type DailyTool } from "./dailyControlApi";
import { useAgentMode, useOnlyLocal } from "./AgentMode";
import { localDay, shiftDay } from "./BusyText";
import type { DeskAssistantProps } from "./DeskHome";
import { localTime, versionName } from "./Drawer";
import { Companion, Icon, Notice } from "./ui";
import { FeedbackLinks } from "./Feedback";
import { DeskCoaching } from "./DeskCoaching";
import { ReadingText } from "./ReadingText";
import "./PersonalAssistant/dialog.css";

type Section = Parameters<DeskAssistantProps["navigate"]>[0];
type Turn = {request_id: string; message: string};
type Exchange = {message:string; reply:string};
// 本轮之前的完整问答只留在当前界面。超出大小时移除最早一整轮，不截取原话。
function recentAnswers(turns:Exchange[]) {
  const result = turns.slice(-4);
  while (result.length && new TextEncoder().encode(JSON.stringify(result)).length > 48000) result.shift();
  return result;
}
type Preview = Turn & {
  kind: "preview"; model: string; endpoint: string; revision: number;
  max_calls: number; grant_revision: number; memory_scope: string | null;
  request_access?: boolean; tools?: DailyTool[]; include_jd?: boolean; use_pending?: boolean; max_chars?: number;
  repeated: boolean; max_tokens: number; timeout_seconds?: number; chars: number; history_count?: number;
};
type Answer = {kind:"answer"; reply:string; refs?:string[]; usage?:{calls:number; read:string[]; provisional_count?:number}};
type Candidate = {ref: string; label: string; detail: string; local_context?: string};
type Progress = {
  project: string; question: string | null; at: string | null; excerpt: string | null;
  style: string | null; state: "draft" | "saved" | "discussed" | "unstarted";
};
type Discussion = {action: "resume_question"; project_id: string; question_id: string | null; progress: Progress};
type Selection = Turn & {kind: "select"; revision: number; label: string; handoff: boolean} & (
  Discussion | {action: "lookup_resume"; job_id: string; applied_on: string | null;
    resume: {id: string; name: string; version: number} | null}
);
type Appointment = {id: string; company: string; title: string; label: string; start: string};
type Schedule = Turn & {
  kind: "calendar"; date: string; week: boolean; appointments: Appointment[];
  operation: "list" | "prioritize" | "explain"; focus_id: string | null;
};
type Result = Preview | Selection | Schedule | Turn & (
  Answer | {kind:"collaborate";terms:string[]} |
  {kind: "clarify"; question: string; candidates: Candidate[]} |
  {kind: "record"; revision: number} | {kind: "navigate"; section: Section} |
  {kind: "stop"; detail: string; reason?: string; usage?: ModelUsage}
);
type Phase = "preview" | "access" | "decide" | "select" | "cancel" | "record";
const waiting = {
  preview: "正在查看本机记录…", access: "正在核对本次范围…", decide: "正在理解你的话…", select: "正在核对记录…",
  cancel: "正在撤回…", record: "正在记投递…",
};
const states = {draft: "草稿待核对", saved: "已有个人稿", discussed: "已讨论，尚未整理", unstarted: "还没讨论"};
const examples: Record<DeskAssistantProps["entry"],string> = {
  home: "下周有哪些面试，先准备哪家？",
  jobs: "打开面试日历",
  library: "打开投递记录",
  prep: "打开资料库",
  interviews: "下周有哪些面试，先准备哪家？",
};
const localHints: Record<DeskAssistantProps["entry"],string> = {
  home: "输入公司、岗位、条目名或题目，查找本机记录",
  jobs: "输入已投的公司或岗位",
  library: "输入公司或岗位，查找本机投递记录",
  prep: "按条目名或题目查找已有讨论",
  interviews: "输入公司或岗位，查找本机投递记录",
};
const sections: Section[] = ["jobs", "files", "prep", "interviews", "day-plan"];
const toolLabels: Record<DailyTool,string> = {
  calendar:"面试日历", jobs:"投递记录", prep:"备面进度", memory:"日常记忆",
};
const callLimit = (access: Autonomy) => access.enabled ? access.max_calls : 1;
const onceCalls = 3;

function sourceNames(refs: string[] = []) {
  const names = refs.map(ref=>ref.replace(/_\d+$/, ""));
  return (Object.keys(toolLabels) as DailyTool[]).filter(key=>names.includes(key)).map(key=>toolLabels[key]);
}

function Receipt({answer}: {answer: Answer}) {
  const used = sourceNames(answer.refs);
  const read = sourceNames(answer.usage?.read).filter(name=>!used.includes(name));
  const calls = answer.usage?.calls;
  if (!used.length && !read.length && (!calls || calls===1)) return null;
  return <small className="desk-receipt">{[
    used.length ? "参考了" + used.join("、") : "",
    read.length ? "查阅了" + read.join("、") : "",
    answer.usage?.provisional_count ? `查阅了 ${answer.usage.provisional_count} 条待整理原话` : "",
    calls ? "调用 " + calls + " 次" : "",
  ].filter(Boolean).join(" · ")}</small>;
}

function SendScope({info, disabled, manage}: {info:string; disabled:boolean; manage?:()=>void}) {
  const [expanded, toggle] = useState(false);
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  return <div className="desk-scope"
    onBlur={e=>{if (!e.currentTarget.contains(e.relatedTarget)) toggle(false);}}
    onKeyDown={e=>{
      if (expanded && e.key==="Escape") {
        e.preventDefault();
        e.stopPropagation();
        toggle(false);
        trigger.current?.focus();
      }
    }}>
    <button type="button" ref={trigger} title="查看发送范围" aria-label="查看发送范围"
      aria-expanded={expanded} aria-controls={expanded ? id : undefined}
      disabled={disabled} onClick={()=>toggle(value=>!value)}><Icon name="lock" size={16}/></button>
    {expanded && <div className="desk-scope-summary" id={id} tabIndex={-1}>
      <strong>本次发送</strong>
      <p>{info}</p>
      {manage && <button type="button" className="desk-text" onClick={()=>{
        toggle(false);
        trigger.current?.focus();
        manage();
      }}>管理权限与记忆<Icon name="right" size={14}/></button>}
    </div>}
  </div>;
}

function monday(day: string) {
  return shiftDay(day, -(new Date(day + "T12:00").getDay() + 6) % 7);
}

function viewKey(entry: DeskAssistantProps["entry"], view: DeskAssistantProps["calendarView"]) {
  if (entry !== "interviews" || !view) return entry;
  return [entry, view.week ? monday(view.day) : view.day, view.week, view.id, view.mode].join("/");
}

function scheduleLabel({date, week}: Schedule) {
  const today = localDay(new Date());
  const short = (day: string) => Number(day.slice(5,7)) + "月" + Number(day.slice(8,10)) + "日";
  if (!week) return date === today ? "今天" : short(date);
  const thisWeek = monday(today);
  if (date === thisWeek) return "本周";
  if (date === shiftDay(thisWeek, 7)) return "下周";
  return short(date) + "至" + short(shiftDay(date, 6));
}

function CalendarReply({turn, open}: {turn: Schedule; open: DeskAssistantProps["onCalendar"]}) {
  const [first, next] = turn.appointments;
  const time = (a: Appointment) => "周" + "日一二三四五六"[new Date(a.start).getDay()] + " " + a.start.slice(11);
  const count = turn.appointments.length;
  if (!count) return <p>{scheduleLabel(turn)}没有待参加的已约面试。</p>;
  const target = turn.appointments.find(a => a.id === turn.focus_id);
  const name = (a: Appointment) => turn.appointments.some(b => b.id !== a.id && b.company === a.company)
    ? [a.company, a.title, a.label].filter(Boolean).join(" · ") : a.company;
  return <div className="dialog-calendar">
    <p>{turn.operation === "explain" && target ? <>
      我按剩余准备时间排的。<b>{name(target)}</b> 在{time(target)}面试，
      {next ? <>比{time(next)}的{name(next)}更早。</> : <>是{scheduleLabel(turn)}剩下唯一的已约面试。</>}
    </> : <>
      {scheduleLabel(turn)}还有 {count} 场已约面试。
      {target ? <>建议先准备<b>{name(target)}</b>，{time(target)} 就要面试。</> :
        turn.operation === "prioritize" ? <>最早的几场都在{time(first)}，时间冲突了，建议先核对安排。</> :
        turn.appointments.slice(0, 2).map((a, i) => <span key={a.id}>{i ? "，" : ""}{time(a)} {name(a)}</span>)}
      {turn.operation === "list" && (count > 2 ? "，其余场次见日历。" : "。")}
    </>}</p>
    {target && open && <button type="button" className="desk-text"
      onClick={() => open({id:target.id, date:target.start.slice(0,10), week:turn.week, nonce:crypto.randomUUID()})}>
      查看这场<Icon name="arrow" size={15} />
    </button>}
  </div>;
}

function Choices({ items, choose }: {items: Candidate[]; choose: (ref: string) => void}) {
  const [limit, setLimit] = useState(3);
  return <div className="dialog-choices">
    {items.slice(0, limit).map(item => <button type="button" key={item.ref} onClick={() => choose(item.ref)}>
      <span>{item.label}
        {item.detail && <small>{item.detail}</small>}
        {item.local_context && <small>{item.local_context}</small>}
      </span>
      <Icon name="right" size={15} />
    </button>)}
    {limit < items.length && <button type="button" className="quiet" onClick={() => setLimit(limit + 6)}>
      还有 {items.length - limit} 条
    </button>}
  </div>;
}

function original(open: DeskAssistantProps["open"], turn: Selection & Discussion) {
  const entry = turn.question_id === null;
  open({kind:entry ? "project" : "question", id:turn.project_id, question_id:turn.question_id, revision:turn.revision},
    entry && !turn.handoff ? undefined : {message:turn.handoff ? turn.message : "", requestId:turn.request_id});
}

function Found({ turn, open }: {turn: Selection; open: DeskAssistantProps["open"]}) {
  if (turn.action === "lookup_resume") return <>
    <b>{turn.label}</b>
    <p>{turn.resume ? <>当时用的是 <a href={api.download(turn.resume.id)} download={turn.resume.name}>
      <Icon name="download" size={15} />{versionName(turn.resume.name, turn.resume.version)}
    </a></> : "这次投递没有记录简历版本。"}</p>
    <button type="button" className="desk-text" onClick={() =>
      open({kind:"job", id:turn.job_id, revision:turn.revision})}>查看投递记录<Icon name="arrow" size={15} /></button>
  </>;
  const p = turn.progress;
  return <>
    <small>{p.project}{p.at && " · " + localTime(p.at)}</small>
    {p.question && <p><b>{p.question}</b></p>}
    {p.excerpt && <p>{p.style === "try" ? "你当时试答" : "你当时说"}「{p.excerpt}」</p>}
    <div className="dialog-follow">
      {p.question && <span>目前{states[p.state]}</span>}
      <button type="button" className="desk-text" onClick={() => original(open, turn)}>
        {p.question ? "回到原题" : "回到原对话"}<Icon name="arrow" size={15} />
      </button>
    </div>
  </>;
}

const cancel = (request_id: string) => request<{ok:boolean}>("/assistant/cancel", "POST", {request_id});

export function RecordLookup({
  input, entry, disabled, onBusy, onInput, open, navigate, record, calendarView, onCalendar,
  grantEpoch=0, onControl,
}: DeskAssistantProps) {
  const mode = useAgentMode();
  const localOnly = useOnlyLocal();
  const [access, setAccess] = useState<Autonomy>();
  const [accessError, setAccessError] = useState(false);
  const [attempt, reloadAccess] = useState(0);
  const [turn, show] = useState<Result>();
  const [error, setError] = useState("");
  const [phase, setPhase] = useState<Phase>();
  const [waitSeconds, setWaitSeconds] = useState<number>();
  const [exchanges, keep] = useState<Exchange[]>([]);
  const [includeHistory, share] = useState(false);
  const dialogue = turn?.kind === "answer";
  const history = includeHistory ? exchanges.flatMap(row=>[
    {role:"user",text:row.message}, {role:"assistant",text:row.reply},
  ]) : [];
  const text = useRef<HTMLTextAreaElement>(null);
  const composerId = useId();
  const id = useRef<string | undefined>(undefined);
  const sequence = useRef(0);
  const pending = useRef<Phase | undefined>(undefined);
  const scope = viewKey(entry, calendarView);
  const currentView = useRef(scope);
  const currentModel = useRef(record.revision);
  const grantKey = mode + "/" + grantEpoch;
  const currentGrant = useRef(grantKey);
  const active = !!input.trim();
  const modelChanged = !!access && !localOnly && (access.model_revision !== record.revision || access.model !== record.model);
  const allowed = access?.enabled && access.tools.map(key=>key==="jobs" && access.include_jd
    ? "投递记录及岗位描述" : toolLabels[key]).join("、");
  const sendInfo = localOnly ? "只查找本机记录。" : accessError ? "暂时无法核对发送范围。" : !access ? "正在核对发送范围。" : modelChanged ? "模型已变化，请刷新工作台。" : !record.host
    ? "仅查本机记录，理解自然语言需先设置模型。"
    : mode === "ask" ? "先在本机查找，需要借助模型时再问你。"
    : [
        `${record.host} / ${record.model} · 最多 ${callLimit(access)} 次，每次输出最多 ${access.max_tokens} tokens，可能计费。`,
        "本次消息、当前页面名称" + (includeHistory ? "和所选前文" : "") + "。",
        allowed && "按需发送查询结果，范围包括" + allowed + "。",
        mode === "custom" && access.tools.includes("memory") && (access.use_pending
          ? "可用最多 3 条相关的待整理原话临时补充本次要求。记忆合计最多 6 段、3,000 字。"
          : "另含最近最多 3 条待整理原话，仅用于核对更正。"),
        access.memory_enabled && "自动整理已开启，新发言保存在本机，整理单独计费。",
      ].filter(Boolean).join("\n");
  const canSend = active && !!access && !modelChanged && !phase && !disabled && (!turn || turn.kind === "calendar" || dialogue);
  const example = turn?.kind === "calendar"
    ? turn.focus_id && turn.operation !== "explain" ? "为什么先准备这家？"
      : turn.operation === "list" && turn.appointments.length ? "先准备哪家？" : ""
    : turn ? "" : examples[entry];

  function release() {
    if (id.current) void cancel(id.current).catch(() => {});
    id.current = undefined;
  }

  function clearAnswers() {
    keep([]);
    share(false);
  }
  useEffect(() => () => {
    sequence.current++;
    release();
    if (pending.current) onBusy(false);
  }, [onBusy]);

  useLayoutEffect(() => {
    if (currentGrant.current === grantKey) return;
    currentGrant.current = grantKey;
    share(false);
    if (pending.current === "preview" || pending.current === "access" || pending.current === "decide") {
      const sent = pending.current === "decide";
      sequence.current++;
      pending.current = undefined;
      release();
      show(undefined);
      setPhase(undefined);
      onBusy(false);
      setError(sent ? "授权已更新。已发出的请求可能计费，请先核对用量。" : "授权已更新，请核对后再发送。");
    } else if (turn?.kind === "preview") {
      release();
      show(undefined);
      setError("权限或记忆已更新，请核对后再发送。");
    }
  }, [grantKey, turn?.kind, onBusy]);

  // 此处只预取本机授权摘要，不读取日常记忆正文，也不启动模型。
  useLayoutEffect(() => {
    const controller = new AbortController();
    setAccess(undefined);
    setAccessError(false);
    readAutonomy(controller.signal).then(value=>{
      if (!controller.signal.aborted) setAccess(value);
    }).catch(()=>{
      if (!controller.signal.aborted) setAccessError(true);
    });
    return () => controller.abort();
  }, [grantKey, record.revision, attempt]);

  useLayoutEffect(() => {
    if (currentView.current === scope && currentModel.current === record.revision) return;
    // 换模型或上下文后只保留父级按入口分开的输入，旧请求的迟到结果也不能带回前文。
    currentView.current = scope;
    currentModel.current = record.revision;
    sequence.current++;
    clearAnswers();
    release();
    show(undefined);
    setError("");
    if (pending.current) {
      pending.current = undefined;
      setPhase(undefined);
      onBusy(false);
    }
  }, [scope, record.revision, onBusy]);

  useEffect(() => {
    if (phase !== "decide" && phase !== "cancel") return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [phase]);

  function type(value: string) {
    release();
    if (turn && turn.kind !== "calendar" && !dialogue) {
      share(false);
      show(undefined);
    }
    setError("");
    onInput(value);
  }

  function chargeMatches(preview: Preview, once = false) {
    if (mode === "ask") {
      if (access?.enabled || access?.memory_enabled || preview.use_pending !== false || preview.memory_scope !== null) return false;
      if (once) {
        const tools = preview.tools;
        if (!preview.include_jd || !tools || tools.length !== 4 ||
            !Object.keys(toolLabels).every(tool=>tools.includes(tool as DailyTool)) ||
            preview.max_chars !== access?.max_chars) return false;
      } else if (preview.tools?.length || preview.include_jd) return false;
    }
    return !!access && !localOnly && !modelChanged && !!record.host && preview.revision === record.revision && preview.model === record.model
      && !!preview.request_access === once && (!once || mode === "ask")
      && preview.grant_revision === access.revision && preview.memory_scope === access.memory_scope
      && preview.max_calls === (once ? onceCalls : callLimit(access))
      && (preview.history_count ?? 0) === history.length
      && parseAddress(preview.endpoint)?.host === record.host
      && Number.isSafeInteger(preview.max_tokens) && preview.max_tokens > 0
      && preview.max_tokens <= (access.enabled ? access.max_tokens : 1024);
  }

  async function run(next: Phase, ref?: string) {
    const revoking = next === "cancel" && pending.current === "decide";
    if (!revoking && (pending.current || disabled)) return;
    const message = next === "preview" ? input.trim() : turn?.message ?? "";
    const round = ++sequence.current;
    const current = () => sequence.current === round;
    pending.current = next;
    setPhase(next);
    onBusy(true);
    setError("");
    let mayCharge = revoking;
    try {
      if (next === "cancel") {
        if (id.current && !(await cancel(id.current)).ok) throw new Error();
        if (!current()) return;
        id.current = undefined;
        share(false);
        show(undefined);
        if (revoking) setError("已停止等待。已发出的请求可能计费。");
        return;
      }
      if (next === "record") {
        if (turn?.kind !== "record" || record.disabled || record.revision !== turn.revision) return;
        show(undefined);
        mayCharge = true;
        const accepted = await record.submit(turn.message, turn.revision);
        if (!accepted && current()) setError("请先核对投递清单和任务状态，未自动重发。");
        return;
      }
      const decide = async (preview:Preview) => {
        mayCharge = true;
        setWaitSeconds(preview.timeout_seconds);
        pending.current = "decide";
        setPhase("decide");
        return request<Result>("/assistant/decide", "POST", {request_id:id.current, consent:true});
      };
      let reply: Result;
      if (next === "preview" || next === "access") {
        if (!access || modelChanged) return;
        const once = next === "access";
        if (once) {
          // 上一步的凭据只覆盖原话。本人选择查阅后才请求本轮新预览。
          if (mode !== "ask" || turn?.kind !== "preview" || !chargeMatches(turn) || id.current !== turn.request_id)
            throw new ApiError("发送范围已变化，请重新核对。",409);
          if (!(await cancel(turn.request_id)).ok) throw new Error();
          if (!current()) return;
          id.current = undefined;
        } else release();
        show(undefined);
        const calendar = entry === "interviews" && calendarView && !calendarView.mode ? {
          day:calendarView.day, week:calendarView.week, id:calendarView.id || undefined,
          previous:turn?.kind === "calendar" && turn.focus_id ? turn.request_id : undefined,
        } : undefined;
        reply = await request<Result>("/assistant/preview", "POST", {entry, message, scope:"dialog", calendar,
          grant_revision:access.revision, memory_scope:access.memory_scope,
          ...(once ? {request_access:true} : {}),
          ...(history.length ? {history,include_history:true} : {})});
        if (!current()) {
          if (reply.request_id) void cancel(reply.request_id).catch(() => {});
          return;
        }
        if (!reply.request_id || reply.message !== message) throw new Error();
        id.current = reply.request_id;
        if (reply.kind === "preview") {
          // 以用户发出这句话时的范围和预算核对，不接受服务端临时扩大的授权。
          if (!chargeMatches(reply,once)) throw new ApiError("发送范围或模型已变化，请核对后再发送。",409);
          const repeatApproved = once && turn?.kind === "preview" && turn.repeated;
          if ((once || mode !== "ask") && (!reply.repeated || repeatApproved)) reply = await decide(reply);
        }
      } else if (next === "select") {
        reply = await request<Result>("/assistant/select", "POST", {request_id:id.current, ref});
      } else {
        if (turn?.kind !== "preview" || !chargeMatches(turn,!!turn.request_access))
          throw new ApiError("发送范围或模型已变化，请核对后再发送。",409);
        reply = await decide(turn);
      }
      if (!current()) return;
      if (!id.current || reply.request_id !== id.current || reply.message !== message ||
          !["preview","select","navigate","record","clarify","stop","calendar","answer","collaborate"].includes(reply.kind)) throw new Error();
      if (reply.kind !== "preview" && !(reply.kind === "clarify" && reply.candidates.length))
        id.current = undefined;
      if (reply.kind === "stop" && reply.reason === "uncertain") {
        // 留下原问题和可选前文。重新点击发送仍会按新预览核对重复计费。
        share(false);
        show(undefined);
        setError(withUsage(reply.detail,reply.usage));
        return;
      }
      if (reply.kind === "answer") {
        if (typeof reply.reply !== "string" || !reply.reply.trim()) throw new Error();
        const exchange = { message, reply:reply.reply };
        keep(recentAnswers([...exchanges, exchange]));
        share(false);
        onInput("");
      } else if (reply.kind !== "preview") clearAnswers();
      if (reply.kind === "collaborate") {
        if (!Array.isArray(reply.terms) || reply.terms.some(t=>typeof t!=="string" || !message.includes(t))) throw new Error();
        onInput("");
      }
      if (reply.kind === "navigate") {
        if (!sections.includes(reply.section)) throw new Error();
        show(undefined);
        onInput("");
        navigate(reply.section);
        return;
      }
      if (reply.kind === "calendar") {
        const {date, week, focus_id, appointments} = reply;
        if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || typeof week !== "boolean" || !Array.isArray(appointments)
          || (focus_id && focus_id !== appointments[0]?.id)) throw new Error();
        onInput("");
        if (onCalendar) {
          currentView.current = viewKey("interviews", {day:date, week});
          onCalendar({date, week, nonce:reply.request_id});
        }
      }
      if (reply.kind === "select") {
        if (!Number.isInteger(reply.revision)) throw new Error();
        if (reply.action === "resume_question") {
          if (!reply.project_id || !reply.progress?.project) throw new Error();
          if (reply.question_id === null) {
            if (reply.progress.question !== null || reply.progress.state !== "discussed") throw new Error();
          } else if (!reply.question_id || !reply.progress.question) throw new Error();
          if (reply.handoff) original(open, reply);
        } else if (reply.action !== "lookup_resume" || !reply.job_id) throw new Error();
        onInput("");
      }
      show(reply);
    } catch (cause) {
      if (!current()) return;
      release();
      share(false);
      show(undefined);
      if (cause instanceof ApiError && cause.status===409) reloadAccess(n=>n+1);
      setError(errorMessage(cause, "暂时无法核实结果，请检查模型设置或重新读取。") +
        (mayCharge ? " 此次可能计费，未自动重发。" : ""));
    } finally {
      if (current()) {
        pending.current = undefined;
        setPhase(undefined);
        onBusy(false);
      }
    }
  }

  const feedback = <FeedbackLinks agent />;
  return <section className="desk-dialog" aria-label="和助手对话">
    {accessError && <Notice error>暂时无法读取助手权限。
      <button type="button" onClick={()=>reloadAccess(n=>n+1)}>重新读取</button>
      {feedback}
    </Notice>}
    {modelChanged && <Notice error>模型已变化，请刷新工作台后再发送。{!accessError && feedback}</Notice>}
    {error && <Notice error>{error}{!accessError && !modelChanged && feedback}</Notice>}
    {turn?.kind === "collaborate" && <DeskCoaching key={turn.request_id} goal={turn.message} terms={turn.terms}
      onClose={()=>show(undefined)} onBusy={onBusy}
      openQuestion={(id,question_id)=>open({kind:"question",id,question_id})}/>}
    {turn && turn.kind !== "collaborate" && !phase && <fieldset disabled={disabled} className="dialog-reply" aria-live="polite">
      {turn.kind === "answer" && <div className="daily-answer">
        <ReadingText text={turn.reply} enumerate/>
        <Receipt answer={turn}/>
      </div>}
      {turn.kind === "calendar" && <CalendarReply turn={turn} open={onCalendar} />}
      {turn.kind === "select" && <Found turn={turn} open={open} />}
      {turn.kind === "stop" && (localOnly && turn.reason === "no_match" ? <div className="dialog-follow">
        <span>本机没有找到相关记录。</span>
        {onControl && <button type="button" className="desk-text" onClick={onControl}>调整助手权限</button>}
      </div> : <p>{turn.detail}</p>)}
      {turn.kind === "clarify" && <>
        <b>{turn.question}</b>
        {turn.candidates.length > 0 && <Choices key={turn.request_id} items={turn.candidates}
          choose={ref => void run("select", ref)} />}
      </>}
      {turn.kind === "preview" && (mode === "ask" && !turn.request_access ? <div className="dialog-access">
        <b>这次可以参考你的记录吗？</b>
        <details>
          <summary>发送范围与费用</summary>
          <p>{record.host} · {turn.model}。发送这句话、当前页面名称{includeHistory && "和所选前文"}，调用 1 次。
            允许查阅后，可按需发送面试日历、投递记录和岗位描述、备面进度及日常记忆的相关内容，本次合计最多调用 {onceCalls} 次。
            每次最多输出 {turn.max_tokens} tokens，可能计费。</p>
        </details>
        {turn.repeated && <small>这句话已发过，再发可能重复计费。</small>}
        <div className="dialog-follow">
          <button type="button" className="quiet" onClick={() => void run("cancel")}>取消</button>
          <button type="button" onClick={() => void run("decide")}>{includeHistory ? "只发对话" : "只发这句"}</button>
          <button type="button" className="primary" onClick={() => void run("access")}>本次允许查阅</button>
        </div>
      </div> : <div className="dialog-follow">
        <span>同一句话已发过，再发一次可能重复计费。最多 {turn.max_calls} 次，每次最多输出 {turn.max_tokens} tokens。</span>
        <button type="button" onClick={() => void run("cancel")}>取消</button>
        <button type="button" onClick={() => void run("decide")}>仍要发送</button>
      </div>)}
      {turn.kind === "record" && (messageLimit(turn, record) || <div className="dialog-follow">
        <span>按已投记录这句话。需再发至 {record.host} · {record.model}，可能计费。</span>
        <button type="button" onClick={() => void run("cancel")}>取消</button>
        <button type="button" className="primary" onClick={() => void run("record")}>确认记投递</button>
      </div>)}
      {!error && !accessError && !modelChanged && turn.kind !== "preview" && turn.kind !== "record" && feedback}
    </fieldset>}
    {!!exchanges.length && !phase && (dialogue || !turn || turn.kind==="preview") &&
      <div className="daily-history">
        <label><input type="checkbox" checked={includeHistory} disabled={disabled || turn?.kind==="preview"}
          onChange={e=>share(e.target.checked)} />本次带上最近 {exchanges.length} 轮问答</label>
        <button type="button" className="quiet" disabled={disabled || turn?.kind==="preview"}
          onClick={()=>{clearAnswers();show(undefined);}}>清空问答</button>
        <details><summary>查看前文</summary>
          {exchanges.map((item,i)=><div key={i}><strong>我</strong><p>{item.message}</p>
            <strong>助手</strong><p>{item.reply}</p></div>)}
        </details>
      </div>}
    <form className="desk-composer" onSubmit={event => {
      event.preventDefault();
      if (canSend) void run("preview");
    }}>
      <label className="lookup-speaker" htmlFor={composerId}><Companion /></label>
      <textarea id={composerId} ref={text} rows={1} maxLength={3000} value={input}
        aria-label="给助手发消息"
        readOnly={!!phase} disabled={disabled && !phase}
        onKeyDown={e => {
          if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || e.keyCode === 229) return;
          e.preventDefault();
          if (canSend) void run("preview");
        }}
        onChange={event => type(event.target.value)}
        placeholder={record.host && !localOnly ? entry === "home" && !turn ? "今天想聊点什么？" : "接着聊点什么？" : localHints[entry]} />
      <span id={composerId + "-scope"} hidden>{sendInfo}</span>
      <div className="desk-message-actions">
        {!phase && (active || access?.enabled || access?.memory_enabled) && <SendScope info={sendInfo}
          disabled={disabled || !access} manage={onControl}/>}
        <button type="submit" className="desk-submit" aria-label="发送" disabled={!canSend}
          aria-describedby={composerId + "-scope"} title={sendInfo}>
          <Icon name="arrow" size={24} />
        </button>
      </div>
      {phase && <div className="desk-send">
        <span role="status">{waiting[phase]}{phase==="decide" && waitSeconds && ` 单次最长 ${waitSeconds} 秒`}</span>
        {phase === "decide" && <button type="button" onClick={() => void run("cancel")}>停止等待</button>}
      </div>}
      {!active && !phase && record.host && !localOnly && example && <button className="desk-example"
        type="button" disabled={disabled} onClick={() => { type(example); text.current?.focus(); }}>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M18 18 5 5m0 10V5h10"/>
        </svg>{example}
      </button>}
    </form>
  </section>;
}

function messageLimit(turn: Turn & {revision:number}, record: DeskAssistantProps["record"]) {
  if (turn.message.length > 1500) return "请把投递描述缩短到 1,500 字以内。";
  if (!record.host || record.revision !== turn.revision) return "模型设置已变，请重新核对。";
  if (record.disabled) return "还有一笔投递待处理，请先核对投递清单。";
  return null;
}
