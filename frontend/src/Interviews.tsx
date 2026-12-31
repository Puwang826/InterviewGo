import { Activity, useCallback, useEffect, useEffectEvent, useRef, useState } from "react";
import { errorMessage, request, type FileItem, type Job } from "./api";
import { interval, interviews, roundName, schedule, stages, type Material, type Round, type Schedule } from "./interviewApi";
import { InterviewJournal } from "./InterviewJournal";
import { localDay } from "./BusyText";
import { RoundEditor, type RoundAction } from "./RoundEditor";
import { WeekCalendar } from "./WeekCalendar";
import { Icon, Notice } from "./ui";
import "./Interviews.css";

type Props = {
  jobs: Job[]; files: FileItem[]; jobId?: string;
  onJobsChanged: () => void; showAll: () => void; showJob: (id: string) => void;
  deskTarget?: { date:string; week?:boolean; id?:string; nonce:string };
  onView?: (view:{day:string; week:boolean; id?:string; mode?:"list"|"create"|"editing"})=>void;
  onSchedule?: (rounds:Round[])=>void;
  onReviewActive?: (active:boolean)=>void;
};

function RoundList({rounds, open}: {rounds:Round[]; open:(id:string)=>void}) {
  return (["confirmed", "invited", "finished", "cancelled"] as const).map(status => {
    const group = rounds.filter(r => r.status === status).sort((a,b) =>
      (status === "confirmed" ? 1 : -1) * (a.start ?? "").localeCompare(b.start ?? ""));
    if (!group.length) return null;
    return <section key={status} className="iv-group">
      <h2>{stages[status]} <small>{group.length}</small></h2>
      {group.map(r => <button key={r.id} className="iv-line" onClick={()=>open(r.id)}>
        <span><strong>{r.company}</strong> · {r.title}
          <small>{[r.label, r.format, r.result || r.follow_up].filter(Boolean).join(" · ")}</small>
        </span>
        <span>{r.holds.length ? "暂留 " + r.holds.length + " 个时段" : interval(r)}
          {!!r.conflicts.length && <small className="iv-clash">存在时间冲突</small>}
        </span><Icon name="right" size={15} />
      </button>)}
    </section>;
  });
}

function Address({value}:{value:string}) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) {
      return <a href={url.href} rel="noreferrer" target="_blank">会议链接 <Icon name="external" size={14}/></a>;
    }
  } catch { /* 线下地点及无法确认的链接按原文展示。 */ }
  return <span>{value}</span>;
}

type Panel = "prep" | "notes" | "review";
type Creation = {date:string; time?:string; markBusy?:()=>void; jobId?:string; visible:boolean};

function RoundInfo({round:r, rounds, edit, job}: {round:Round; rounds:Round[]; edit:(action:RoundAction)=>void; job:()=>void}) {
  const active = r.status==="invited" || r.status==="confirmed";
  return <header className="iv-round">
    <div className="desk-heading">
      <h1>{roundName(r)}</h1>
      <div className="desk-actions">
        <button onClick={()=>edit("edit")}><Icon name="edit" size={15} />编辑</button>
        <button onClick={()=>edit("finish")}>记录结果</button>
        {active ? <button className="quiet" onClick={()=>edit("cancel")}>取消面试</button>
          : <button className="quiet" onClick={()=>edit("reopen")}>重新安排</button>}
      </div>
    </div>
    <div className="iv-inline">
      <b>{stages[r.status]}</b>
      {(r.start || r.status==="invited") && <span>{interval(r)}</span>}
      {r.format && <span>{r.format}</span>}
      <Address value={r.location}/>
      <button className="quiet" onClick={job}>查看岗位</button>
      {active && <button className="quiet" onClick={()=>edit("plan")}>候选与回复</button>}
    </div>
    {r.holds.map(h => <p key={interval(h)}>暂留　{interval(h)}</p>)}
    {r.conflicts.map((c,i) => {
      const other = c.kind==="confirmed" || c.kind==="unknown" ? rounds.find(item=>item.id===c.id) : undefined;
      const label = c.kind==="hold" ? "与暂留时段重叠" : c.kind==="busy" ? "与标忙时段重叠" : "时间冲突";
      return <p key={i} className="iv-clash">{label}　{[c.company,c.title,c.label,
        interval(other ?? c)].filter(Boolean).join(" · ")}</p>;
    })}
    {r.result && <p>面试结果　{r.result}</p>}
    {r.follow_up && <p>后续跟进　{r.follow_up}</p>}
    {(r.invitation || !!r.history.length) && <details>
      <summary>邀约和时间变更</summary>
      <p className="iv-verbatim">{r.invitation}</p>
      {r.history.map((h,i) => <p key={i}>原约定　{interval(h)}</p>)}
    </details>}
  </header>;
}

function Prepared({round, dismiss, open}:{round:Round;dismiss:()=>void;open:()=>void}) {
  const [available, set] = useState<string[]>([]);
  useEffect(()=>{
    const requestScope = new AbortController();
    const url = interviews + "/rounds/" + encodeURIComponent(round.id) + "/journal";
    void request<{materials: Record<string, Material>}>(url,"GET",undefined,requestScope.signal)
      .then(data=>set(Object.values(data.materials).filter(m=>m.kind!=="job").map(m=>m.label)))
      .catch(()=>set([]));
    return ()=>requestScope.abort();
  },[round.id]);
  return <div className="iv-saved" role="status">
    <div><strong>{roundName(round)}</strong> · {interval(round)}
      {!!available.length && <small>{available.join(" · ")}</small>}
    </div>
    <div className="desk-actions">
      <button className="quiet" onClick={open}>本场准备 <Icon name="arrow" size={14}/></button>
      <button className="quiet" aria-label="收起本场准备提示" onClick={dismiss}><Icon name="close" size={14}/></button>
    </div>
  </div>;
}

export function Interviews({jobs, files, jobId, showAll, showJob, onJobsChanged, deskTarget, onView, onSchedule, onReviewActive}: Props) {
  const [data, setData] = useState<Schedule>();
  const [error, fail] = useState("");
  const [listing, list] = useState(!!jobId);
  const [selected, choose] = useState("");
  const [initialPanel, panel] = useState<Panel>();
  const [editing, edit] = useState<RoundAction>();
  const [creation, create] = useState<Creation>();
  const [offer, suggest] = useState<Round>();
  const [day, setDay] = useState(()=>localDay(new Date()));
  // 日期和查看范围留在本次工作台，切换工具不重置。
  const [week, setWeek] = useState(true);
  const [allDay, setAllDay] = useState(false);
  const [focusDate, focus] = useState<string>();
  const [handled, handle] = useState<string>();
  const serial = useRef(0);
  const lastJob = useRef<string | undefined>(undefined);
  const refresh = useCallback(() => {
    const token = ++serial.current;
    schedule().then(value => {
      if (token === serial.current) { setData(value); fail(""); }
    }).catch(e => { if (token === serial.current) fail(errorMessage(e,"未能读取日历，请稍后刷新。")); });
  }, []);
  useEffect(()=>{ refresh(); return ()=>{ ++serial.current; }; },[refresh]);
  const job = jobs.find(j=>j.id === jobId);
  const rounds = data?.rounds.filter(r => !jobId || r.job_id === jobId) ?? [];
  const round = data?.rounds.find(r=>r.id === selected);
  const target = !jobId && deskTarget && deskTarget.nonce!==handled ? deskTarget : undefined;
  const mode = editing ? "editing" : creation?.visible ? "create"
    : (listing && !round) || (jobId && jobId!==round?.job_id) ? "list" : undefined;
  const focusedId = mode ? undefined : round?.id;
  const reportView = useEffectEvent(()=>onView?.({day,week,id:focusedId,mode}));
  const reportSchedule = useEffectEvent((items:Round[])=>onSchedule?.(items));
  const ready = !!data && !target;
  useEffect(()=>{ if (data) reportSchedule(data.rounds); },[data]);
  useEffect(()=>{ if (ready) reportView(); },[ready,day,week,focusedId,mode]);
  useEffect(()=>{
    if (!target || editing) return;
    handle(target.nonce);
    setDay(target.date); setWeek(target.week ?? true); focus(target.date);
    list(false); choose(target.id ?? ""); panel(undefined); suggest(undefined);
    // 明确定位时暂收未提交的登记，原字段和岗位不借给新场次。
    create(prev=>prev && {...prev,visible:false});
  },[target,editing]);
  useEffect(()=>{
    if (!jobId) { lastJob.current=undefined; return; }
    if (!data || lastJob.current===jobId) return;
    lastJob.current=jobId;
    choose(""); list(true); suggest(undefined);
    create(prev=>prev ? {...prev,visible:prev.jobId===jobId}
      : job && !rounds.length ? {date:day,jobId,visible:true} : undefined);
  },[jobId,data,day,job,rounds.length]);
  function open(id:string, section?:Panel) {
    choose(id); suggest(undefined); panel(section);
  }
  function addRound(date:string,time?:string,markBusy?:()=>void) {
    create(prev=>prev ? {...prev,visible:true} : {date,time,markBusy,jobId,visible:true});
  }
  function saved(r:Round, createdJob:boolean, original?:Round) {
    setData(prev => prev && {...prev, rounds:[r,...prev.rounds.filter(item=>item.id!==r.id)]});
    if (createdJob) onJobsChanged();
    if (r.status==="confirmed" && r.start && (!original || original.start!==r.start || original.end!==r.end)) {
      setDay(r.start.slice(0,10)); focus(r.start);
      if (jobId) showAll();
      choose(""); list(false);
      suggest(original?.status==="confirmed" ? undefined : r);
    }
    refresh();
  }
  function switchView() {
    if (jobId) showAll();
    list(!listing);
    suggest(undefined);
  }
  const calendar = !listing && !round;
  const actions = <div className="desk-actions">
    <button className="quiet" onClick={switchView}>{listing?"返回日历":"全部面试"}</button>
    <button className="primary" onClick={()=>addRound(day)}><Icon name="plus" size={16}/>{creation?"继续登记":"新增面试"}</button>
  </div>;
  return <div className={"iv"+(calendar && !creation?.visible ? " iv-calendar" : "")}>
    {error && <Notice error>{error}<button className="quiet" onClick={refresh}>刷新</button></Notice>}
    {!data && !error && <p role="status">正在读取面试安排…</p>}
    {data && round ? <Activity mode={creation?.visible?"hidden":"visible"}>
      <button className="quiet iv-back" onClick={()=>open("")}><Icon name="left" />返回{listing?"面试列表":"日历"}</button>
      {creation && <button className="quiet iv-back" onClick={()=>addRound(day)}>继续登记</button>}
      <RoundInfo round={round} rounds={data.rounds} edit={edit} job={()=>showJob(round.job_id)}/>
      <InterviewJournal key={round.id} round={round} files={files} initialPanel={initialPanel}
        onReviewActive={onReviewActive}/>
    </Activity> : data && listing && !creation?.visible && <>
      <header className="desk-heading iv-heading">
        <h1>{job ? job.company+" · "+job.title : "全部面试"}</h1>
        {actions}
      </header>
      {rounds.length ? <RoundList rounds={rounds} open={open}/> :
        <div className="iv-blank"><h2>还没有面试安排</h2></div>}
    </>}
    {data && <Activity mode={calendar && !creation?.visible ? "visible" : "hidden"}>
      {offer && <Prepared key={offer.id} round={offer} dismiss={()=>suggest(undefined)} open={()=>open(offer.id,"prep")}/>}
      <WeekCalendar {...data} actions={calendar ? actions : null} day={day} changeDay={setDay} focusDate={focusDate} openRound={open}
        week={week} setWeek={setWeek} allDay={allDay} setAllDay={setAllDay}
        addRound={addRound} openPlanner={()=>edit("plan")} refresh={refresh}/>
    </Activity>}
    {creation && data && <Activity mode={creation.visible?"visible":"hidden"}>
      <RoundEditor action="create" {...creation} jobs={jobs} schedule={data}
        onSaved={(r,newJob)=>{create(undefined); saved(r,newJob);}} close={()=>create(undefined)}/>
    </Activity>}
    {editing && data && <RoundEditor action={editing} date={day} jobs={jobs} jobId={jobId} schedule={data} round={round}
      onSaved={(r,newJob)=>{edit(undefined); saved(r,newJob,round);}} close={()=>edit(undefined)}/>}
  </div>;
}
