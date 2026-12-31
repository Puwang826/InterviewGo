import { useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, request, type Job } from "./api";
import {
  interval, interviews, ivPost, roundName,
  type Conflict, type Evidence, type Round, type Schedule, type Slot, type Suggestion,
} from "./interviewApi";
import { TaskPrompt } from "./TaskPrompt";
import { RoundJobPicker } from "./RoundJobPicker";
import { Icon, Notice } from "./ui";
import "./RoundEditor.css";

type Props = {
  round?: Round; jobId?: string; jobs: Job[];
  date:string; time?:string; schedule:Schedule; action:RoundAction; markBusy?:()=>void;
  onSaved: (round: Round, createdJob:boolean) => void; close: () => void;
};
type Details = Pick<Round, "invitation" | "label" | "format" | "location" | "result" | "follow_up">;
const readings = {
  open: "询问空闲时间", proposed: "提出候选时段", confirmed: "约定时间",
  reschedule: "沟通改期", cancelled: "取消邀约", unknown: "需要核对",
};
type Reading = {
  status: keyof typeof readings; times: Evidence[]; question: string | null;
} & Record<"company" | "role" | "round" | "format" | "duration" | "message_date" | "evidence", Evidence | null>;
type Save = (data: object) => void;
const blank = (): Slot => ({ start: "", end: "" });

function Times({ slot, update }: {
  slot: Slot; update: (slot: Slot) => void;
}) {
  return <div className="re-columns">
    <label>开始时间<input type="datetime-local" value={slot.start}
      onChange={e => update({ ...slot, start: e.target.value })} /></label>
    <label>结束时间<input type="datetime-local" value={slot.end}
      onChange={e => update({ ...slot, end: e.target.value })} /></label>
  </div>;
}

function Findings({ reading, adopt }: { reading: Reading; adopt: (fields: Partial<Details>) => void }) {
  const data = [
    ["公司", reading.company?.quote], ["岗位", reading.role?.quote],
    ["消息日期", reading.message_date?.quote], ["面试时间", reading.times.map(t => t.quote).join("、")],
    ["时长", reading.duration?.quote], ["轮次", reading.round?.quote], ["形式", reading.format?.quote],
  ];
  return <div className="re-inset">
    <strong>助手判断 · {readings[reading.status]}</strong>
    {reading.evidence && <p>原话「{reading.evidence.quote}」</p>}
    <dl>{data.map(([title, value]) => <div key={title}><dt>{title}</dt><dd>{value || "未明确"}</dd></div>)}</dl>
    {reading.question && <p>{reading.question}</p>}
    <p className="hint">请按原消息核对岗位和日期。这里不会改变面试进度，也不会推算相对日期。</p>
    <div className="re-actions">
      {reading.round && reading.round.quote.length <= 120 &&
        <button onClick={() => adopt({ label: reading.round!.quote })}>带入轮次</button>}
      {reading.format && reading.format.quote.length <= 120 &&
        <button onClick={() => adopt({ format: reading.format!.quote })}>带入形式</button>}
    </div>
  </div>;
}

function Invitation({ value, change, loading }: {
  value: Details; change: (fields: Partial<Details>) => void; loading: (busy: boolean) => void;
}) {
  const [source, setSource] = useState<"text" | "ocr">("text");
  const [ocrText, setOcrText] = useState("");
  const [error, setError] = useState("");
  const [reading, setReading] = useState<Reading>();

  async function read(file: File) {
    const body = new FormData();
    body.append("file", file);
    setOcrText(""); setError(""); loading(true);
    try {
      const result = await request<{ text: string }>(interviews + "/ocr", "POST", body);
      if (result.text.trim()) setOcrText(result.text);
      else setError("没有提取到可核对的文字，可以手填或粘贴。");
    } catch (cause) {
      setError(errorMessage(cause, "本机未能提取截图文字。可直接填写邀约内容。"));
    } finally {
      loading(false);
    }
  }

  function replace(text: string, from: "text" | "ocr") {
    change({ invitation: text });
    setReading(undefined);
    setSource(text ? from : "text");
  }

  return <div className="re-stack">
    <label>邀约原文（可选）
      <textarea rows={4} value={value.invitation} maxLength={12000}
        placeholder="粘贴招聘方的消息，或直接填写下方信息"
        onChange={e => replace(e.target.value, source)} />
    </label>
    <details>
      <summary>从选定截图提取文字</summary>
      <p className="hint">仅在本机提取 PNG 或 JPEG（最多 8 MiB）。请先去掉无关聊天与联系方式，核实消息日期和时间。</p>
      <input aria-label="选择邀约截图" type="file" accept="image/png,image/jpeg"
        onChange={e => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) void read(file);
        }} />
      {error && <Notice error>{error}</Notice>}
      {ocrText && <div className="re-stack">
        <label>截图文字（请校正后带入）<textarea rows={5} value={ocrText}
          onChange={e => setOcrText(e.target.value)} /></label>
        {ocrText.length > 12000 && <p>请将原文缩短到 12000 字以内。</p>}
        <div className="re-actions">
          <button disabled={!ocrText.trim() || ocrText.length > 12000}
            onClick={() => { replace(ocrText, "ocr"); setOcrText(""); }}>
            {value.invitation ? "用截图文字替换原文" : "带入邀约原文"}
          </button>
          <button className="quiet" onClick={() => setOcrText("")}>舍弃提取结果</button>
        </div>
      </div>}
    </details>
    {value.invitation.trim() && <>
      <TaskPrompt<Reading> mode="invitation" label="请助手识别邀约"
        payload={{ text: value.invitation, source }} onResult={result => setReading(result)} />
      {reading && <Findings reading={reading} adopt={change} />}
    </>}
  </div>;
}

function Conflicts({ items }: { items: Conflict[] }) {
  const labels = { hold: "暂留", busy: "不可用", confirmed: "已约", unknown: "结束时间待核对" };
  return <>{items.map((item, index) =>
    <small className="re-risk" key={index}>
      {[labels[item.kind], item.company, item.title, item.label,
        item.kind==="unknown" ? interval(item)+" 开始" : "重叠时段 "+interval(item)].filter(Boolean).join(" · ")}
      {item.minutes != null && "（" + item.minutes + " 分钟）"}
    </small>)}</>;
}

type Choice = Suggestion & { ref: string };
const selectedTimes = (options: Choice[]) => options.map(({ start, end }) => ({ start, end }));
const publicTimes = (options: Choice[]) => options.map(slot => ({ ref: slot.ref, label: interval(slot) }));

function Reply({ round, selected, save, fallback }: {
  round?: Round; selected: Choice[]; save: Save; fallback: string;
}) {
  const [draft, setDraft] = useState("");
  const [tone, setTone] = useState("polite");
  const [proposed, setProposed] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [ready, setReady] = useState(false);
  const [blocked, setBlocked] = useState(false);

  function revise(text: string) {
    setDraft(text); setNotice(""); setError("");
  }

  async function writeReply() {
    setBusy(true); setError(""); setNotice("");
    try {
      const text = selected.length ? (await ivPost<{ reply: string }>("/reply", {
        round_id: round?.id, slots: selectedTimes(selected),
      })).reply : fallback;
      revise(text); setReady(true);
    } catch (cause) {
      setBlocked(true);
      setError(errorMessage(cause, "未能重新核对空档，请重新计算时段。"));
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    setError(""); setNotice("");
    try {
      await navigator.clipboard.writeText(draft);
      setNotice("已复制。请自行发送，日历没有变化。");
    } catch {
      setError("无法写入剪贴板，可直接选中草稿手动复制。");
    }
  }

  return <div className="re-stack re-inset">
    <strong>{selected.length ? "准备回复" : "协调其他时间"}</strong>
    {selected.map(item => <p key={item.ref}>{interval(item)}</p>)}
    {!ready && <div className="re-actions">
      <button disabled={busy || blocked} onClick={writeReply}>
        {selected.length ? "按所选时段在本机拟稿" : "拟稿，请对方另提时间"}
      </button>
    </div>}
    {ready && <>
      <label>回复草稿<textarea rows={4} value={draft} onChange={e => revise(e.target.value)} /></label>
      <div className="re-actions">
        <button disabled={!draft.trim()} onClick={copy}>复制回复</button>
      </div>
      <details>
        <summary>让助手另拟一版</summary>
        <p className="hint">只带入所选时段和语气。请核对后自行发送。</p>
        <label>语气<select value={tone} onChange={e => { setTone(e.target.value); setProposed(""); }}>
          <option value="polite">礼貌自然</option><option value="brief">简洁</option>
        </select></label>
        <TaskPrompt<{draft: string}> mode="reply_draft" label="核对拟稿范围"
          payload={{ slots: publicTimes(selected), tone }} onResult={({ draft }) => setProposed(draft)} />
        {proposed && <div>
          <p className="re-original">{proposed}</p>
          <button onClick={() => { revise(proposed); setProposed(""); }}>用这版替换草稿</button>
        </div>}
      </details>
    </>}
    {notice && <Notice>{notice}</Notice>}
    {error && <Notice error>{error}</Notice>}
    {round && selected.length > 0 && <>
      <p className="hint">只有已向招聘方报出上面这些时间时才记录暂留。
        {round.holds.length > 0 && "会替换本轮原有的全部暂留。"}
        {round.start && "原已约时间保留到双方确认改期。"}
      </p>
      <div className="re-actions">
        <button disabled={busy || blocked} onClick={() => save({ action: "hold", holds: selectedTimes(selected) })}>
          我已报出所选时段，记录暂留
        </button>
      </div>
    </>}
  </div>;
}

type Calculation = { options: Suggestion[]; reply: string };
type Ranked = { ranking: { ref: string; reason: string }[] };

function Options({ round, report, save }: { round?: Round; report: Calculation; save: Save }) {
  const [checked, setChecked] = useState<string[]>([]);
  const [goal, setGoal] = useState("");
  const [ranked, setRanked] = useState<Ranked>();
  const choices = report.options.map((item, index) => ({ ...item, ref: "s" + (index + 1) }));
  const available = choices.filter(slot => slot.available);
  const unavailable = choices.filter(slot => !slot.available);
  const selected = available.filter(slot => checked.includes(slot.ref));
  const ordered = ranked
    ? ranked.ranking.map(r => available.find(slot => slot.ref === r.ref)!).filter(Boolean)
    : available;

  return <div className="re-stack">
    <h3>{available.length ? "可选时段 · 按建议顺序" : "这次没有找到合适的空档"}</h3>
    {available.length > 1 && <details>
      <summary>按这次的具体偏好重新排序</summary>
      <label>本次偏好<input value={goal} maxLength={1000} placeholder="如希望两场之间多留些准备时间"
        onChange={e => { setGoal(e.target.value); setRanked(undefined); }} /></label>
      <p className="hint">只提供可选时段、是否与暂留重叠、当天场次和本次偏好。</p>
      <TaskPrompt<Ranked> mode="rank_slots" label="请助手排序" disabled={!goal.trim()}
        payload={{ goal: goal.trim(), slots: available.map(item => ({
          ref: item.ref, label: interval(item), tentative: item.conflicts.some(c => c.kind === "hold"),
          confirmed_count: item.daily_count,
        })) }} onResult={result => setRanked(result)} />
      {ranked && <button className="quiet" onClick={() => setRanked(undefined)}>恢复本机排序</button>}
    </details>}
    {ordered.map(slot => {
      const marked = checked.includes(slot.ref);
      const reason = ranked?.ranking.find(r => r.ref === slot.ref)?.reason;
      return <label key={slot.ref} className="re-choice">
        <input type="checkbox" checked={marked} disabled={!marked && selected.length >= 64}
          onChange={() => setChecked(marked ? checked.filter(r => r !== slot.ref) : [...checked, slot.ref])} />
        <span><strong>{interval(slot)}</strong>
          <small>{slot.reason} · 当天另有 {slot.daily_count} 场</small>
          {reason && <small>助手建议 · {reason}</small>}
          <Conflicts items={slot.conflicts} />
        </span>
      </label>;
    })}
    {unavailable.length > 0 && <details open={!available.length}>
      <summary>已避开的时段（{unavailable.length}）</summary>
      {unavailable.map(item => <div key={item.ref}>
        <strong>{interval(item)}</strong><p>{item.reason}</p>
        <Conflicts items={item.conflicts} />
      </div>)}
    </details>}
    {selected.length || !available.length
      ? <Reply key={checked.join(",")} round={round} selected={selected} save={save} fallback={report.reply} />
      : <p className="hint">选中时段后可拟回复。</p>}
  </div>;
}

function Planner({ round, save }: { round?: Round; save: Save }) {
  const [windows, setWindows] = useState<Slot[]>(round?.holds.length ? round.holds : [blank()]);
  const [prefer, setPrefer] = useState("none");
  const [limit, setLimit] = useState("");
  const [minutes, setMinutes] = useState("");
  const [report, setReport] = useState<Calculation>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  function reset() {
    setReport(undefined); setError("");
  }
  function edit(slots: Slot[]) {
    reset(); setWindows(slots);
  }
  async function calculate() {
    reset();
    if (windows.some(slot => !slot.start || !slot.end || slot.start >= slot.end)) {
      setError("请填写每个时段，结束时间应在开始之后。");
      return;
    }
    if ((minutes && (!Number.isInteger(+minutes) || +minutes < 1 || +minutes > 1440)) ||
        (limit && (!Number.isInteger(+limit) || +limit < 1 || +limit > 99))) {
      setError("时长可填 1 至 1440 分钟，场次偏好可填 1 至 99 场，均可留空。");
      return;
    }
    setBusy(true);
    try {
      setReport(await ivPost<Calculation>("/suggest", {
        round_id: round?.id, slots: windows, prefer,
        daily_limit: limit ? Number(limit) : null,
        duration_minutes: minutes ? Number(minutes) : null,
      }));
    } catch (cause) {
      setError(errorMessage(cause, "本机暂时无法核对时段，未改变日历。"));
    } finally {
      setBusy(false);
    }
  }
  return <div className="re-stack">
    {round && round.holds.length > 0 && <div className="re-inset">
      <strong>本轮已报出的暂留</strong>
      {round.holds.map(slot => <p key={slot.start + slot.end}>{interval(slot)}</p>)}
      <button onClick={() => save({ action: "release" })}>释放本轮全部暂留</button>
    </div>}
    {round?.invitation && <details><summary>查看邀约原文</summary><p className="re-original">{round.invitation}</p></details>}
    <fieldset className="re-stack" disabled={busy}>
      <h3>可以安排在哪些时段？</h3>
      <p className="hint">填写时长可在每段中找空档。</p>
      {windows.map((slot, i) => <div className="re-window" key={i}>
        <Times slot={slot} update={next => edit(windows.map((item, j) => j === i ? next : item))} />
        {windows.length > 1 &&
          <button className="quiet" aria-label={"移除第 " + (i + 1) + " 个候选时段"}
            onClick={() => edit(windows.filter((_, j) => j !== i))}><Icon name="close" /></button>}
      </div>)}
      <div className="re-actions">
        <button disabled={windows.length >= 64} onClick={() => edit([...windows, blank()])}>
          <Icon name="plus" />添加时段
        </button>
      </div>
      <div className="re-columns">
        <label>所需时长（分钟）<input type="number" min="1" max="1440" value={minutes}
          placeholder="按完整时段核对" onChange={e => { reset(); setMinutes(e.target.value); }} /></label>
        <label>每天希望最多几场<input type="number" min="1" max="99" value={limit}
          placeholder="不限" onChange={e => { reset(); setLimit(e.target.value); }} /></label>
        <label>时间偏好<select value={prefer} onChange={e => { reset(); setPrefer(e.target.value); }}>
          <option value="none">没有偏好</option><option value="early">尽量早</option>
          <option value="late">尽量晚</option><option value="morning">优先上午</option>
          <option value="afternoon">优先下午</option>
        </select></label>
      </div>
      <div className="re-actions">
        <button className="primary" onClick={calculate}>{busy ? "正在核对…" : "在本机查找合适时段"}</button>
      </div>
    </fieldset>
    {error && <Notice error>{error}</Notice>}
    {report && <Options round={round} save={save} report={report} />}
  </div>;
}

function Outcome({ value, change }: { value: Details; change: (fields: Partial<Details>) => void }) {
  return <div className="re-columns">
    <label>本轮结果<textarea rows={3} maxLength={1500} placeholder="结果暂未知可留空" value={value.result}
      onChange={e => change({ result: e.target.value })} /></label>
    <label>后续跟进<textarea rows={3} maxLength={1500} placeholder="记下约定的下一步" value={value.follow_up}
      onChange={e => change({ follow_up: e.target.value })} /></label>
  </div>;
}

const titles = {
  create: "新增面试", edit: "编辑面试", finish: "记录结果",
  cancel: "取消面试", plan: "候选与回复", reopen: "重新安排",
};
export type RoundAction = keyof typeof titles;
type Match = Job & {source: string};
type DateFields = { date:string; start:string; endDate:string; end:string };

function Timing({fields, change}: {fields: DateFields; change: (v:DateFields)=>void}) {
  const crossDay = fields.endDate && fields.endDate !== fields.date;
  return <div className="re-schedule">
    <label>日期<input type="date" value={fields.date} onChange={e=>change({...fields,date:e.target.value,
      endDate:crossDay ? fields.endDate : e.target.value})}/></label>
    <label>开始时间<input type="time" value={fields.start} onChange={e=>change({...fields,start:e.target.value})}/></label>
    <label>结束时间（选填）<input type="time" value={fields.end}
      onChange={e=>change({...fields,end:e.target.value})}/></label>
    {fields.end && <details open={!!crossDay || fields.end <= fields.start} className="re-day">
      <summary>跨天</summary><label>结束日期<input type="date" value={fields.endDate}
        onChange={e=>change({...fields,endDate:e.target.value})}/></label>
    </details>}
  </div>;
}

function Position({ jobs, id, select, company, title, onCompany, onTitle, matches, match, decide }: {
  jobs:Job[]; id:string; select:(value:string)=>void;
  company:string; title:string; onCompany:(value:string)=>void; onTitle:(value:string)=>void;
  matches:Match[]; match:string; decide:(value:string)=>void;
}) {
  const stages = {planned:"待投",submitted:"已投",unknown:"进度未知"};
  return <>
    {jobs.length > 0 && <RoundJobPicker jobs={jobs} id={id} select={select}/>}
    {id==="create" && <div className="re-columns">
      <label>公司名称<input maxLength={120} value={company} onChange={e=>onCompany(e.target.value)} /></label>
      <label>岗位名称<input maxLength={4300} value={title} onChange={e=>onTitle(e.target.value)} /></label>
    </div>}
    {matches.length>0 && <div className="re-inset" role="group" aria-label="核对相似岗位">
      <strong>找到相似岗位，这场面试属于哪一项？</strong>
      {matches.map(j=><label key={j.id} className="re-choice">
        <input type="radio" name="match" checked={match===j.id} onChange={()=>decide(j.id)} />
        <span>{j.company} · {j.title} · {stages[j.status]}
          <small>{[j.applied_on,j.source,j.url].filter(Boolean).join(" · ")}</small>
        </span>
      </label>)}
      <label className="re-choice">
        <input type="radio" name="match" checked={match==="create"} onChange={()=>decide("create")}/>
        <span>另一个岗位或招聘批次</span>
      </label>
    </div>}
  </>;
}

function overlap(schedule:Schedule, start:string, end:string|null, round?:Round) {
  // 时长未知时，只提示开始时刻已被占用，不凭空推算面试结束时间。
  function intersects(slot:{start:string; end:string|null}) {
    return (end ? slot.start < end : slot.start <= start) &&
      (slot.end ? slot.end > start : slot.start >= start);
  }
  const warnings = schedule.busy.filter(intersects).map(b=>"已标忙 · "+interval(b));
  for (const r of schedule.rounds) {
    if (r.id===round?.id) continue;
    if (r.status==="confirmed" && r.start && intersects({start:r.start,end:r.end})) {
      warnings.push(roundName(r)+" · "+interval(r));
    }
    for (const h of r.holds.filter(intersects)) warnings.push("暂留 · "+roundName(r)+" · "+interval(h));
  }
  return warnings;
}

function Editor({ action, round, jobs, jobId, date, time, markBusy, schedule, onSaved, close }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [job, setJob] = useState(jobId ?? (jobs.length ? "" : "create"));
  const [company, setCompany] = useState("");
  const [title, setTitle] = useState("");
  const [matches, setMatches] = useState<Match[]>([]);
  const [match, decide] = useState("");
  const [details, setDetails] = useState<Details>({
    invitation: round?.invitation ?? "", label: round?.label ?? "", format: round?.format ?? "",
    location: round?.location ?? "", result: round?.result ?? "", follow_up: round?.follow_up ?? "",
  });
  const [fields, setFields] = useState<DateFields>({
    date: round?.start?.slice(0,10) ?? date, start: round?.start?.slice(11) ?? time ?? "",
    endDate: (round?.end ?? round?.start)?.slice(0,10) ?? date, end: round?.end?.slice(11) ?? "",
  });
  const [reading, setReading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [error, setError] = useState("");
  const lock = useRef(false);
  const chosen = matches.length ? matches.find(j=>j.id===match) : jobs.find(item => item.id === job);
  const newJob = !round && job==="create" && !chosen;
  const start = fields.date && fields.start ? fields.date+"T"+fields.start : null;
  const end = fields.endDate && fields.end ? fields.endDate+"T"+fields.end : null;
  const canSchedule = !round || round.status==="invited" || round.status==="confirmed";
  const rescheduling = !!round && canSchedule && !!start && (round.start!==start || round.end!==end);
  const badTime = !!fields.end && (!end || !start || start>=end);
  const ready = Boolean(round || chosen || (newJob && company.trim() && title.trim() &&
    (!matches.length || match==="create")));
  const valid = ready && (!canSchedule || (!badTime && (start ||
    (round?.status==="invited" && !fields.start && !fields.end))));
  const conflicts = canSchedule && start && !badTime ? overlap(schedule,start,end,round) : [];
  const editing = action==="create" || action==="edit";
  const locationLabel = details.format.includes("线上") || details.format.includes("视频") ? "会议链接"
    : details.format.includes("线下") ? "面试地点" : "地点或会议链接";
  useEffect(()=>{
    const node=dialog.current!;
    // 书桌上登记时允许临时查阅其他工具。已有轮次的变更仍在原弹窗中核对。
    if (action==="create" && node.closest(".open-desk")) node.show();
    else node.showModal();
    return ()=>node.close();
  },[action]);
  function reset() { setMatches([]); decide(""); setError(""); }
  function change(values: Partial<Details>) { setDetails(current=>({...current,...values})); }
  async function save(data: object) {
    if (lock.current || uncertain || reading) return;
    lock.current = true;
    setSaving(true); setError("");
    try {
      const response = await ivPost<{item:Round}|{choices:Match[]}>(
        round ? "/rounds/" + encodeURIComponent(round.id) : "/rounds",
        { ...data, operation_id: crypto.randomUUID(), ...(round && { revision: round.revision }) },
      );
      if ("choices" in response) {
        setMatches(response.choices); decide(""); lock.current=false;
        dialog.current?.scrollTo({top:0});
        return;
      }
      if (!response.item?.id) throw new Error();
      onSaved(response.item, newJob);
    } catch (cause) {
      if (cause instanceof ApiError && cause.status < 500) {
        if (cause.status===409) reset();
        setError(cause.message); lock.current=false;
      } else {
        setError("未收到保存结果，请返回日历刷新核对。");
        setUncertain(true);
      }
    } finally { setSaving(false); }
  }

  function submitDetails() {
    if (!valid) return;
    if (!round) {
      const position = chosen ? { job_id:chosen.id, job_revision:chosen.revision } : {
        job:{company:company.trim(),title:title.trim(),new_batch:
          matches.length ? matches.map(({id,revision})=>({id,revision})) : undefined},
      };
      void save({...details,...position,status:"confirmed",start,end});
    } else if (rescheduling) {
      const {label,format,location,invitation}=details;
      void save({action:"confirm",label,format,location,invitation,start,end});
    } else void save({action:"edit",...details});
  }

  const heading = !round && action==="plan" ? "找空档" : titles[action];
  return <dialog ref={dialog} className="round-editor" aria-label={heading} onKeyDown={e=>{
    if (e.key!=="Escape" || e.defaultPrevented || e.nativeEvent.isComposing || e.currentTarget.matches(":modal")) return;
    e.preventDefault(); e.stopPropagation();
    if (!saving && !reading) close();
  }} onCancel={e=>{
    e.preventDefault(); if (!saving && !reading) close();
  }}>
    <header className="re-heading">
      <div><h2>{heading}</h2>{round && <p>{roundName(round)}</p>}</div>
      <button type="button" className="quiet" aria-label="关闭" disabled={saving||reading} onClick={close}><Icon name="close" /></button>
    </header>
    <fieldset className="re-stack" disabled={saving||reading||uncertain}>
      {editing && <>
        {!round && <Position jobs={jobs} id={job} select={value=>{reset();setJob(value);}}
          company={company} title={title} onCompany={v=>{reset();setCompany(v);}}
          onTitle={v=>{reset();setTitle(v);}} matches={matches} match={match} decide={decide}/>}
        {canSchedule && <>
          {round && round.holds.length>0 && <div className="re-actions">
            {round.holds.map(slot=><button key={slot.start + slot.end} onClick={()=>setFields({
              date:slot.start.slice(0,10),start:slot.start.slice(11),endDate:slot.end.slice(0,10),end:slot.end.slice(11),
            })}>带入 {interval(slot)}</button>)}
          </div>}
          <Timing fields={fields} change={setFields}/>
          {badTime && <Notice error>请核对起止时间，跨天时请补充结束日期。</Notice>}
          {!!conflicts.length && <div className="week-warning">
            <strong>时段有重叠</strong>{conflicts.map((v,i)=><p key={i}>{v}</p>)}
          </div>}
        </>}
        <div className="re-columns">
          <label>轮次<input list="round-labels" maxLength={120} value={details.label} placeholder="如二面"
            onChange={e=>change({label:e.target.value})}/></label>
          <datalist id="round-labels">{["初面","一面","二面","三面","终面"].map(x=><option key={x}>{x}</option>)}</datalist>
          <label>面试形式<input list="round-formats" maxLength={120} value={details.format} placeholder="线上、线下或电话"
            onChange={e=>change({format:e.target.value})}/></label>
          <datalist id="round-formats">{["线上","线下","电话"].map(x=><option key={x}>{x}</option>)}</datalist>
        </div>
        <label>{locationLabel}<input maxLength={4096} value={details.location}
          onChange={e=>change({location:e.target.value})}/></label>
        {round && (round.status==="invited" || round.invitation) && <details>
          <summary>原邀约</summary>
          <Invitation value={details} change={change} loading={setReading}/>
        </details>}
        {rescheduling && !!round?.holds.length && <small>确定后会释放本轮暂留。</small>}
        <div className="re-actions re-footer">
          {markBusy && <button className="quiet" onClick={()=>{close();markBusy();}}>改为标忙</button>}
          <button className="primary" disabled={!valid} onClick={submitDetails}>
            {!round ? "保存面试" : rescheduling && round.status==="invited" ? "确定面试时间" : "保存修改"}
          </button>
        </div>
      </>}
      {action==="plan" && <Planner round={round} save={save}/>}
      {round && action==="finish" && <>
        <Outcome value={details} change={change}/>
        <div className="re-actions re-footer">
          <button className="primary" onClick={()=>save({action:canSchedule?"finish":"edit",result:details.result,
            follow_up:details.follow_up})}>{canSchedule?"结束并保存结果":"保存结果"}</button>
        </div>
      </>}
      {round && action==="cancel" && <>
        <p>取消 {interval(round)} 这场面试并释放占用？不会通知招聘方。</p>
        <div className="re-actions re-footer">
          <button onClick={close}>保留面试</button>
          <button className="primary" onClick={()=>save({action:"cancel"})}>确认取消面试</button>
        </div>
      </>}
      {round && action==="reopen" && <>
        <p>恢复为待商量，原时间保留在历史中。</p>
        <button onClick={()=>save({action:"reopen"})}>重新安排</button>
      </>}
    </fieldset>
    {reading && <Notice>正在提取文字…</Notice>}
    {saving && <Notice>正在保存…</Notice>}
    {error && <Notice error>{error}</Notice>}
  </dialog>;
}

export function RoundEditor(props: Props) {
  return <Editor key={props.round?.id ?? "create"} {...props}/>;
}
