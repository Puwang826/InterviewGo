import { type PointerEvent, type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError, errorMessage } from "./api";
import { type BusyInput, CalendarChat, localDay, shiftDay } from "./BusyText";
import { Drawer } from "./Drawer";
import { type Busy, interval, ivPost, type Round, roundName, type Schedule } from "./interviewApi";
import { Icon, Notice } from "./ui";
import "./WeekCalendar.css";

type Props = Schedule & {
  actions: ReactNode;
  openRound: (id: string) => void;
  refresh: () => void;
  openPlanner: () => void;
  addRound: (date: string, time?: string, markBusy?: () => void) => void;
  day: string;
  changeDay: (day: string) => void;
  week: boolean;
  setWeek: (week:boolean) => void;
  allDay: boolean;
  setAllDay: (allDay:boolean) => void;
  focusDate?: string;
};
type Edit = BusyInput & { original?: Busy };
type Entry = {
  start: string; end: string | null; key: string; title: string;
  kind: "busy" | "hold" | "confirmed" | "finished";
  round?: Round; busy?: Busy; conflict: boolean;
};
type Drag = { day: string; from: number; to: number };
type PointerDrag = Drag & { originY: number };
const names = { busy: "不可用", hold: "暂留", confirmed: "已约", finished: "已结束" };
const weekday = (day: string) => (new Date(day + "T12:00").getDay() + 6) % 7;
const dayName = (day: string) => "周" + "一二三四五六日"[weekday(day)];
const minutes = (value: string) => Number(value.slice(11, 13)) * 60 + Number(value.slice(14, 16));
const two = (num: number) => String(num).padStart(2, "0");
const hhmm = (min: number) => two(Math.floor(min / 60)) + ":" + two(min % 60);

function entries(rounds: Round[], busy: Busy[]): Entry[] {
  const events: Entry[] = busy.map(b => ({
    key: b.id, title: "不可用", kind: "busy", start: b.start, end: b.end,
    busy: b, conflict: b.conflicts.length > 0,
  }));
  for (const r of rounds) {
    const common = { round: r, title: roundName(r) };
    const clashes = (start: string, end: string | null) => r.conflicts.some(c =>
      c.start >= start && c.start < (end ?? start.slice(0, 10) + "T24:00"));
    if (r.start && (r.status === "confirmed" || r.status === "finished")) {
      events.push({ ...common, start: r.start, end: r.end, kind: r.status, key: r.id, conflict: clashes(r.start, r.end) });
    }
    r.holds.forEach((s, i) => events.push({ ...common, ...s, kind: "hold", key: r.id + "-" + i,
      conflict: clashes(s.start, s.end) }));
  }
  return events.sort((a, b) => a.start.localeCompare(b.start));
}

function details(item: Entry) {
  return [names[item.kind], item.round && item.title, interval(item), !item.end && "时长待核",
    item.conflict && "有冲突待核对"].filter(Boolean).join(" · ");
}

const daytime = { start: 8*60, end: 22*60 };
const fullDay = { start: 0, end: 24*60 };
type WindowMinutes = typeof daytime;
const dateLabel = (s:string) => Number(s.slice(5,7))+"/"+Number(s.slice(8,10));
function outsideTime(item:Entry) {
  const { start,end }=item;
  const when=dateLabel(start)+" "+start.slice(11,16);
  if (!end) return when+" 起";
  return when+"–"+(start.slice(0,10)===end.slice(0,10) ? "" : dateLabel(end)+" ")+end.slice(11,16);
}

function agendaTime({start,end}:Entry, day:string) {
  if (!start.startsWith(day)) return end?.startsWith(day) ? "至 "+end.slice(11,16) : "全天";
  if (!end || !end.startsWith(day)) return start.slice(11,16)+" 起";
  return start.slice(11,16)+"–"+end.slice(11,16);
}

// 同一时间窗用于绘制、点选及拖划。左闭右开，结束时间未知时只按起点定位。
function intersects(item:Entry,day:string,range:WindowMinutes) {
  const start=day+"T"+hhmm(range.start), end=day+"T"+hhmm(range.end);
  return item.start<end && (item.end ? item.end>start : item.start>=start);
}

function positions(day: string, visible: Entry[], range:WindowMinutes, height:number) {
  const result: { item: Entry; top: number; size: number; lane: number; width: number }[] = [];
  const y=(value:string)=>height*(minutes(value)-range.start)/(range.end-range.start);
  // 在实际可见的像素上分列，避免短面试相互覆盖或越过末行。只改显示，不改冲突判定。
  // 一小时略低于 21px 时，也让前后整点相接的两场各占完整列宽。
  const minimum=Math.max(18,Math.min(21,Math.floor(height*60/(range.end-range.start))));
  let ends: number[] = [];
  let group = 0;
  for (const item of visible) {
    if (!intersects(item,day,range)) continue;
    const from=item.start.startsWith(day) ? Math.max(0,y(item.start)) : 0;
    const to=!item.end ? from : item.end.startsWith(day) ? Math.min(height,y(item.end)) : height;
    const top=Math.min(from,height-minimum);
    const size=Math.max(minimum,to-top);
    if (ends.every(value => value <= top + 0.001)) {
      group = result.length;
      ends = [];
    }
    const free = ends.findIndex(value => value <= top + 0.001);
    const lane = free < 0 ? ends.length : free;
    ends[lane] = top+size;
    result.push({ item, top, size, lane, width: ends.length });
    if (free < 0) for (let i = group; i < result.length; i++) result[i].width = ends.length;
  }
  return result;
}

function choice({ day, from, to }: Drag): Edit {
  const start = Math.min(from, to);
  const end = from === to ? Math.min(1440, start + 30) : Math.max(from, to);
  return { date: day, start: hhmm(start), endDate: end === 1440 ? shiftDay(day, 1) : day,
    end: hhmm(end % 1440) };
}

function pointerMinute(event: PointerEvent<HTMLDivElement>, range:WindowMinutes, initial = false) {
  const box = event.currentTarget.getBoundingClientRect();
  const offset = (event.clientY - box.top) / box.height * (range.end-range.start);
  return Math.max(range.start, Math.min(range.end-(initial ? 15 : 0), range.start+15*Math.round(offset/15)));
}

function pointerEnd(event:PointerEvent<HTMLDivElement>, drag:PointerDrag, range:WindowMinutes) {
  // 紧凑全天视图下 15 分钟可能只有几像素。末格原地点击仍应登记面试。
  const quarter=event.currentTarget.clientHeight*15/(range.end-range.start);
  return Math.abs(event.clientY-drag.originY)<Math.min(5,quarter*.75) ? drag.from : pointerMinute(event,range);
}

function BusyEditor({ draft, events, close, saved }: {
  draft: Edit; events: Entry[]; close: () => void; saved: (item: Busy | null) => void;
}) {
  const [fields, set] = useState(draft);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [remove, setRemove] = useState(false);
  const original = draft.original;
  const start = fields.date + "T" + fields.start;
  const end = fields.endDate + "T" + fields.end;
  const complete = !!(fields.date && fields.endDate && fields.start && fields.end);
  const overlaps = complete && end > start ? events.filter(e => e.kind !== "finished"
    && (!original || e.key !== original.id) && e.start < end && (e.end ? e.end > start : e.start >= start)) : [];
  async function submit() {
    if (pending || uncertain) return;
    setPending(true); setError("");
    try {
      const times = remove ? {} : { start, end };
      const revision = original ? { revision: original.revision, action: remove ? "remove" : "edit" } : {};
      const result = await ivPost<{ item: Busy | null }>(original ? "/busy/" + original.id : "/busy",
        { operation_id: crypto.randomUUID(), ...revision, ...times });
      draft.onSaved?.();
      saved(result.item);
    } catch (err) {
      setError(errorMessage(err, "没有收到保存结果，请关闭并刷新日历核对。"));
      if (!(err instanceof ApiError) || err.status >= 500 || err.status === 409) setUncertain(true);
      setPending(false);
    }
  }
  return <Drawer title={original ? "调整标忙" : "标忙"} subtitle=""
    close={close} locked={pending}>
    {draft.quote && <p>时间原话　{draft.quote}</p>}
    <form className="week-editor" onSubmit={e => { e.preventDefault(); void submit(); }}>
      <fieldset disabled={pending || remove || uncertain}>
        <label className="field">开始日期<input type="date" value={fields.date} required
          onChange={e => set({ ...fields, date: e.target.value,
            endDate: fields.date === fields.endDate ? e.target.value : fields.endDate })}/></label>
        <label className="field">开始时间<input type="time" value={fields.start} required
          onChange={e => set({ ...fields, start: e.target.value })}/></label>
        <label className="field">结束日期<input type="date" value={fields.endDate} required
          onChange={e => set({ ...fields, endDate: e.target.value })}/></label>
        <label className="field">结束时间<input type="time" value={fields.end} required
          onChange={e => set({ ...fields, end: e.target.value })}/></label>
      </fieldset>
      {!remove && complete && end <= start && <Notice error>结束时间须晚于开始时间，请核对跨天日期。</Notice>}
      {!remove && !!overlaps.length && <div className="week-warning">
        <strong>请核对同时段的安排</strong>
        {overlaps.map(item => <p key={item.key}>{details(item)}</p>)}
      </div>}
      {remove && original && <p>只解除这段标忙　{interval(original)}</p>}
      {error && <Notice error>{error}</Notice>}
      <div className="panel-actions">
        {original && !remove && !uncertain && <button type="button" disabled={pending}
          onClick={() => setRemove(true)}>解除标忙</button>}
        <button type="button" disabled={pending} onClick={remove && !uncertain ? () => setRemove(false) : close}>
          {uncertain ? "关闭" : "取消"}
        </button>
        {!uncertain && <button type="submit" className="primary"
          disabled={pending || (!remove && (!complete || end <= start))}>
          {pending ? "处理中…" : remove ? "确认解除标忙" : original ? "保存调整" : "确认标忙"}
        </button>}
      </div>
    </form>
  </Drawer>;
}

export function WeekCalendar({ rounds, busy, actions, openRound, refresh, focusDate, addRound, openPlanner,
  day, changeDay, week, setWeek, allDay, setAllDay }: Props) {
  const today = localDay(new Date());
  const [drag, setDrag] = useState<PointerDrag>();
  const [draft, edit] = useState<Edit>();
  const [message, inform] = useState("");
  const [textBusy, setTextBusy] = useState(false);
  const [small, setSmall] = useState(()=>window.matchMedia("(max-width: 680px)").matches);
  const agenda = week && small;
  useEffect(()=>{
    const media = window.matchMedia("(max-width: 680px)");
    const sync = ()=>setSmall(media.matches);
    sync(); media.addEventListener("change",sync);
    return ()=>media.removeEventListener("change",sync);
  },[]);
  const range=allDay ? fullDay : daytime;
  const hours=(range.end-range.start)/60;
  const [height,resize] = useState(440);
  const body = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const first = week ? shiftDay(day, -weekday(day)) : day;
  const days = Array.from({ length: week ? 7 : 1 }, (_, i) => shiftDay(first, i));
  const after = shiftDay(first, days.length);
  const visible = entries(rounds, busy).filter(item => item.start < after
    && (item.end ? item.end > first + "T00:00" : item.start >= first));
  const outside = allDay ? [] : visible.filter(item=>days.some(d=>
    intersects(item,d,{start:0,end:range.start}) || intersects(item,d,{start:range.end,end:1440})));
  useLayoutEffect(()=>{
    const grid=body.current;
    if (!grid) return;
    const measure=()=>resize(grid.getBoundingClientRect().height);
    measure();
    const observer=new ResizeObserver(measure);
    observer.observe(grid);
    return ()=>observer.disconnect();
  },[agenda]);
  useEffect(() => {
    if (!scroller.current) return;
    const heading = scroller.current.querySelector<HTMLElement>("[data-date='" + day + "']");
    if (heading) scroller.current.scrollLeft = heading.offsetLeft - scroller.current.clientWidth / 2;
  }, [day, week, focusDate, agenda]);
  function select(item: Entry) {
    if (item.busy && item.end) edit({ original: item.busy, date: item.start.slice(0, 10),
      start: item.start.slice(11), endDate: item.end.slice(0, 10), end: item.end.slice(11) });
    if (item.round) openRound(item.round.id);
  }
  function jump(value: string) {
    if (value) { changeDay(value); inform(""); }
  }
  const unit = week ? "周" : "天";
  return <section className="week-calendar" aria-label="面试日历">
    <h1>面试日历</h1>
    <div className="week-toolbar">
      <div className="week-tools">
      <div className="week-date">
        <button type="button" aria-label={"上一" + unit} onClick={() => jump(shiftDay(day, -days.length))}>
          <Icon name="left" />
        </button>
        <input type="date" aria-label="定位日历日期" value={day} onChange={e => jump(e.target.value)} />
        <button type="button" aria-label={"下一" + unit} onClick={() => jump(shiftDay(day, days.length))}>
          <Icon name="right" />
        </button>
        <button type="button" onClick={() => jump(today)}>今天</button>
      </div>
      <div className="week-views">
        <button type="button" aria-pressed={!week} onClick={() => setWeek(false)}>日</button>
        <button type="button" aria-pressed={week} onClick={() => setWeek(true)}>周</button>
        {!agenda && <button type="button" className="quiet week-toggle" onClick={()=>setAllDay(!allDay)}>
          <Icon name="clock" size={15}/>{allDay ? "收起夜间" : "查看全天"}
        </button>}
      </div>
      <div className="week-actions">
        <button type="button" onClick={() => edit(choice({ day, from: 540, to: 600 }))}>
          <Icon name="plus" size={16} />标忙
        </button>
        <button type="button" className="quiet" onClick={openPlanner}>找空档</button>
        <button type="button" className="quiet" aria-expanded={textBusy} onClick={()=>setTextBusy(!textBusy)}>
          用文字标忙<Icon name="chevron" size={14}/>
        </button>
      </div>
      </div>
      {actions}
      <div className="week-text" hidden={!textBusy}><CalendarChat edit={edit} /></div>
    </div>
    {message && <Notice>{message}</Notice>}
    {agenda ? <div className="week-agenda" role="region" aria-label="本周全部时段">
      {days.map(d=><div className="agenda-day" key={d}>
        <button type="button" className="agenda-date" data-date={d} aria-current={d===today?"date":undefined}
          aria-label={dayName(d)+" "+dateLabel(d)} onClick={()=>{jump(d);setWeek(false);}}>
          {dayName(d)} <b>{dateLabel(d)}</b>
        </button>
        <div className="agenda-events">
          {visible.filter(item=>intersects(item,d,fullDay)).map(item=>
            <button type="button" key={item.key} className={"week-"+item.kind}
              title={details(item)} aria-label={details(item)} onClick={()=>select(item)}>
              <time>{agendaTime(item,d)}</time>
              <b>{item.conflict && "⚠ "}{item.round?.company || names[item.kind]}</b>
              {item.round && <small>{item.kind==="confirmed" ? item.round.label : names[item.kind]}</small>}
            </button>)}
        </div>
        <button type="button" className="agenda-add" aria-label={dateLabel(d)+" 登记面试"}
          onClick={()=>{jump(d);addRound(d);}}><Icon name="plus" size={15}/></button>
      </div>)}
    </div> : <>
    {!!outside.length && <div className="week-outside">
      <span>早晚安排</span>
      {outside.map(item=><button key={item.key} className={"week-"+item.kind}
        title={details(item)} aria-label={details(item)} onClick={()=>select(item)}>
        <time>{outsideTime(item)}</time>
        <b>{item.conflict && "⚠ "}{item.round?.company || names[item.kind]}</b>
      </button>)}
    </div>}
    <div className="week-scroll" ref={scroller} tabIndex={0} role="region"
      aria-label={allDay ? "全天时间表" : "08:00 至 22:00 时间表"}>
      <div className={"week-grid"+(week ? " week-seven" : "")+(allDay ? " week-full" : "")}
        style={{"--hours":hours} as React.CSSProperties}>
        <div className="week-heading">
          <span>时间</span>
          {days.map(d => <button key={d} type="button" data-date={d} aria-current={d === today ? "date" : undefined}
            className={d === day ? "selected" : ""} onClick={() => { jump(d); setWeek(false); }}>
            {dayName(d)} {dateLabel(d)}
          </button>)}
        </div>
        <div className="week-body" ref={body}>
          <div className="week-hours">{Array.from({ length: hours }, (_, h) =>
            <span key={h}>{hhmm(range.start+h*60)}</span>)}</div>
          {days.map(d => <div className="week-column" key={d} data-today={d===today || undefined}
            onPointerDown={e => {
              if (!e.isPrimary || e.button !== 0 || e.currentTarget !== e.target) return;
              e.currentTarget.setPointerCapture(e.pointerId);
              const from = pointerMinute(e,range,true);
              setDrag({ day: d, from, to: from, originY:e.clientY });
            }}
            onPointerMove={e => {
              if (drag?.day === d && e.isPrimary) setDrag({ ...drag, to: pointerEnd(e,drag,range) });
            }}
            onPointerCancel={() => setDrag(undefined)}
            onPointerUp={e => {
              if (drag?.day !== d || !e.isPrimary) return;
              const to = pointerEnd(e,drag,range);
              const selection = choice({ ...drag, to });
              setDrag(undefined);
              if (drag.from === to) addRound(d, selection.start, () => edit(selection));
              else edit(selection);
            }}>
            {positions(d, visible, range, height).map(({ item, top, size, lane, width }) => (
              <button key={item.key} type="button" className={"week-event week-" + item.kind}
                data-shared={width>1 || undefined}
                title={details(item)} aria-label={details(item)} onClick={() => select(item)}
                style={{ top, height:size,
                  left: (100 * lane / width) + "%", width: (100 / width) + "%" }}>
                <span className="week-primary">
                  <time>{item.start.startsWith(d) ? item.start.slice(11,16) : "跨日"}
                    {item.end && <span className="week-until">–{item.end.startsWith(d) ? item.end.slice(11,16) : "次日"}</span>}
                  </time>
                  <b>{item.conflict && "⚠ "}{item.round?.company || names[item.kind]}</b>
                </span>
                {item.round && size>=37 && <span className="week-secondary">{item.round.label} · {item.round.title}</span>}
              </button>
            ))}
            {drag?.day === d && <div className="week-selection"
              style={{ top: (Math.min(drag.from, drag.to)-range.start)/(hours*60)*100+"%",
                height: Math.abs(drag.from - drag.to)/(hours*60)*100+"%" }} />}
          </div>)}
        </div>
      </div>
    </div>
    </>}
    <div className="week-footer">
      {!agenda && <div className="week-keys">
        {Object.entries(names).map(([key, text]) => <span key={key} className={"week-" + key}>{text}</span>)}
        <small>点击添加面试 · 拖划标忙</small>
      </div>}
      {!!visible.length && <details className="week-list">
      <summary>查看时段明细（{visible.length}）{visible.some(e => e.conflict) && " · 有冲突待核对"}</summary>
      {visible.map(item => <button key={item.key} type="button" onClick={() => select(item)}>{details(item)}</button>)}
      </details>}
    </div>
    {draft && <BusyEditor draft={draft} events={entries(rounds, busy)} close={() => edit(undefined)}
      saved={item => {
        if (item) changeDay(item.start.slice(0, 10));
        inform(!item ? "已解除标忙。" : item.conflicts.length
          ? "已标忙，与已有安排重叠。请查看时段明细，其他安排已保留。" : "已标忙。");
        edit(undefined); refresh();
      }} />}
  </section>;
}
