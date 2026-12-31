import { useEffect, useId, useMemo, useRef, useState, type PointerEvent } from "react";
import type { FileItem, Job } from "./api";
import type { Section } from "./DeskHeader";
import type { Round } from "./interviewApi";
import { upcomingRounds, useDeskTime } from "./InterviewNudge";
import type { Recent } from "./prepApi";
import { Icon } from "./ui";
import "./Stationery.css";

interface Props {
  section: Section;
  navigate: (section: Section) => void;
  jobs: Job[];
  files: FileItem[];
  projects?: Pick<Recent, "name"|"updated_at">[];
  rounds?: Round[];
  arranging: boolean;
  finish: () => void;
  disabled: boolean;
}

const names = { jobs: "投递记录", interviews: "面试日历", files: "资料库", prep: "备面笔记" };
const items = { jobs: "jobs", interviews: "calendar", files: "files", prep: "book" };
type Tool = keyof typeof names;
type Layout = { tool: Tool; size: number }[];
const order: Tool[] = ["jobs", "interviews", "files", "prep"];
const sizes = [1, 1.09, .92];
const sizeNames = ["适中", "大", "小"];
const resizeLabels = ["放大一点", "换成小号", "换回适中"];
const layoutKey = "interviewgo.stationery.v1";
const defaults = (): Layout => order.map(tool => ({ tool, size: 0 }));

// 只记四个位置和大小。取消布置或在别的工具中切换不会改动已保存的位置。
function readLayout(): Layout {
  try {
    const saved: Layout = JSON.parse(localStorage.getItem(layoutKey) ?? "null");
    if (Array.isArray(saved) && saved.length === order.length &&
      order.every(id => saved.some(({ tool }) => id === tool)) &&
      saved.every(({ size }) => Number.isInteger(size) && sizes[size])) {
      return saved.map(({ tool, size }) => ({ tool, size }));
    }
  } catch { /* 本机存储不可用时仍能布置当前页面。 */ }
  return defaults();
}

function positions(layout: Layout, section: Section, w: number, h: number) {
  const others = layout.filter(item => item.tool !== section);
  return layout.map((item, i) => {
    const side = i % 2 ? 1 : -1;
    const row = i < 2 ? -1 : 1;
    if (section === "home") {
      const narrow = w <= 750;
      const dx = narrow ? .237*w : Math.min(.24*w, 390);
      const dy = Math.min(h * (narrow ? .257 : .245), 263);
      const scale = narrow ? Math.min(w/630, h/900, .88) : Math.min(1.14, w/1270, h/748);
      return { x: w/2 + side*dx, y: h/2 + row*dy, scale: scale*sizes[item.size] };
    }
    if (w <= 1000) {
      const x = w/2 + (others.indexOf(item) - 1)*Math.min(w*.305, 135);
      return { x, y: 85, scale: Math.min(w/990, .335) };
    }
    // 展开工具后保留另三件的左右关系。同侧只有一件时，在这侧居中。
    const gap = Math.max(108, Math.min(w*.1085, 168));
    const paired = layout[(i+2)%4].tool !== section;
    return {
      x: side < 0 ? gap/2 : w-gap/2,
      y: h*.45 + (paired ? row*Math.min(148, h*.195) : 0),
      scale: Math.min((gap-16)/266, h/855),
    };
  });
}

const jobStatus = { active: "待核对", draft: "草稿", submitted: "已投", planned: "待投", unknown: "进度未知" };

function previews({ jobs, files, projects, rounds }: Pick<Props, "jobs" | "files" | "projects" | "rounds">, now: Date) {
  const upcoming = upcomingRounds(rounds, now);
  const next = upcoming[0];
  const date = next ? new Date(next.start) : now;
  const sameDay = next ? upcoming.filter(r => r.start.slice(0,10) === next.start.slice(0,10)) : [];
  const recent = jobs.slice(0,3);
  const file = files.find(f => f.kind === "resume") ?? files[0];
  const project = projects?.[0];
  const updated = project && new Date(project.updated_at);
  const when = updated?.toDateString() === now.toDateString() ? "今天" :
    updated?.toLocaleDateString("zh-CN", {month:"long", day:"numeric",
      year: updated.getFullYear() === now.getFullYear() ? undefined : "numeric"});

  return {
    jobs: <span className="paper-stack">
      <span className="order-paper">
        <b>{names.jobs}</b>
        {recent.map(job => <span key={job.id} className="jobline">
          <span title={[job.company,job.title].filter(Boolean).join(" · ")}>
            {job.title && jobs.some(other => other.id !== job.id && other.company === job.company)
              ? job.title : job.company || job.title}
          </span>
          <span>{upcoming.find(r => r.job_id === job.id)?.label || jobStatus[job.stage ?? job.status]}</span>
        </span>)}
        {!recent.length && <span className="jobline">还没有投递记录</span>}
        <svg className="clip" viewBox="0 0 28 66" fill="none" stroke="currentColor" strokeWidth="2.8"
          strokeLinecap="round" aria-hidden="true"><path d="M24 34V12.5a10 10 0 0 0-20 0V55a7.5 7.5 0 0 0 15 0V20a4.8 4.8 0 0 0-9.6 0v28"/></svg>
      </span>
    </span>,
    interviews: <span className="almanac">
      <span className="calpage">
        <span className="calhead"><b>{names.interviews}</b><span>{date.getMonth()+1} 月</span></span>
        <span className="caldate"><strong>{date.getDate()}</strong>周{"日一二三四五六"[date.getDay()]}</span>
        <span className="caltime">{next ? <>
          <strong>{next.start.slice(11,16)}</strong><span>{next.company || next.title}</span>
          {sameDay.length > 1 && <small>+{sameDay.length-1}</small>}
        </> : <span>{rounds ? "暂无已约面试" : "查看日程"}</span>}</span>
      </span>
      <i className="binder"/><i className="binder right-ring"/>
    </span>,
    files: <span className="filecase">
      <span className="fileback"/><span className="rear-leaf"/>
      <span className="resume-leaf">
        <span>{file?.name ?? "简历和知识资料"}</span>{file && <strong>V{file.version}</strong>}
      </span>
      <span className="filefront"><b>{names.files}</b></span>
    </span>,
    prep: <span className="journal">
      <i className="book-ribbon"/>
      <span className="book-cover">
        <b>{names.prep}</b>
        <span className="book-topic">{when && <small>{when}</small>}
          <span>{project?.name || (projects ? "开始准备" : "查看条目")}</span>
        </span>
        <svg className="wave" viewBox="0 0 90 14" fill="none" stroke="currentColor" strokeWidth="2.4"
          strokeLinecap="round" aria-hidden="true"><path d="M3 9Q13-1 23 7T43 7T63 7T83 7"/></svg>
      </span>
    </span>,
  };
}

type Drag = { tool: Tool; x: number; y: number; target?: Tool };

export function Stationery({section, navigate, jobs, files, projects, rounds, arranging, finish, disabled}: Props) {
  const [saved, setSaved] = useState(readLayout);
  const [draft, setDraft] = useState<Layout>();
  const [selected, select] = useState<Tool>();
  const [message, notify] = useState("");
  const now = useDeskTime();
  const [frame, resize] = useState(() => ({width: window.innerWidth, height: window.innerHeight}));
  const board = useRef<HTMLDivElement>(null);
  const start = useRef<{ tool: Tool; x: number; y: number; pointer: number } | null>(null);
  const suppressClick = useRef(false);
  const [drag, setDrag] = useState<Drag>();
  const id = useId();
  const layout = draft ?? saved;
  const places = positions(layout, section, frame.width, frame.height);
  const size = layout.find(item => item.tool === selected)?.size ?? 0;
  const papers = useMemo(() => previews({jobs, files, projects, rounds}, now), [jobs, files, projects, rounds, now]);

  useEffect(() => {
    const measure = () => resize({width: window.innerWidth, height: window.innerHeight});
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);

  useEffect(() => {
    if (arranging) board.current?.focus({ preventScroll: true });
    else {
      select(undefined);
      setDraft(undefined);
      start.current = null;
      setDrag(undefined);
    }
  }, [arranging]);

  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => notify(""), 3000);
    return () => window.clearTimeout(timer);
  }, [message]);

  function save() {
    setSaved(layout);
    try {
      localStorage.setItem(layoutKey, JSON.stringify(layout));
      notify("已记住布局");
    } catch { notify("布局仅当前页有效"); }
    finish();
  }

  function swap(a: Tool, b: Tool) {
    const next = [...layout];
    const i = next.findIndex(item => item.tool === a);
    const j = next.findIndex(item => item.tool === b);
    [next[i], next[j]] = [next[j], next[i]];
    setDraft(next);
    select(a);
  }

  function pick(tool: Tool) {
    if (!arranging) navigate(tool);
    else if (selected && selected !== tool) swap(selected, tool);
    else select(selected === tool ? undefined : tool);
  }

  function begin(e: PointerEvent<HTMLButtonElement>, tool: Tool) {
    if (!arranging || disabled || start.current || e.button !== 0) return;
    suppressClick.current = false;
    start.current = { tool, x: e.clientX, y: e.clientY, pointer: e.pointerId };
    e.currentTarget.setPointerCapture(e.pointerId);
  }

  function target(e: PointerEvent<HTMLButtonElement>) {
    const i = places.findIndex(p => Math.abs(e.clientX-p.x) < 131*p.scale && Math.abs(e.clientY-p.y) < 114*p.scale);
    return layout[i]?.tool;
  }

  function move(e: PointerEvent<HTMLButtonElement>, i: number) {
    if (!start.current || e.pointerId !== start.current.pointer) return;
    const dx = e.clientX-start.current.x, dy = e.clientY-start.current.y;
    if (!suppressClick.current && Math.hypot(dx,dy) < 7) return;
    suppressClick.current = true;
    setDrag({ tool: layout[i].tool, x: places[i].x+dx, y: places[i].y+dy, target: target(e) });
  }

  function drop(e: PointerEvent<HTMLButtonElement>) {
    if (start.current?.pointer !== e.pointerId) return;
    const from = start.current.tool;
    start.current = null;
    if (e.type === "pointerup" && suppressClick.current) {
      const to = target(e);
      if (to && to !== from) swap(from, to);
    }
    setDrag(undefined);
  }

  if (section === "history") return null;
  return <div ref={board} className="desk-stationery" role="group" aria-label={arranging ? "布置桌面" : "常用工具"}
    tabIndex={arranging ? -1 : undefined} data-arranging={arranging} data-mini={section !== "home"}
    onKeyDown={e => {
      if (arranging && e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        finish();
      }
    }}>
    {layout.map(({tool}, i) => {
      if (section === tool) return null;
      const moving = drag?.tool === tool;
      const point = moving ? drag : places[i];
      return <button type="button" key={tool} data-item={items[tool]} className="artifact"
        aria-label={names[tool]} aria-describedby={id+tool} disabled={disabled}
        aria-pressed={arranging ? selected === tool : undefined}
        style={{left: point.x, top: point.y, transform: "translate(-50%, -50%) scale(" + places[i].scale + ")"}}
        data-drag={moving} data-over={drag?.target === tool}
        onPointerDown={e => begin(e, tool)} onPointerMove={e => move(e, i)} onPointerUp={drop}
        onPointerCancel={drop} onLostPointerCapture={drop}
        onClick={e => { if (!arranging || !e.detail || !suppressClick.current) pick(tool); }}>
        <span className="paper" id={id+tool}>{papers[tool]}</span>
      </button>;
    })}
    {arranging && <div className="layout-actions">
      <h2>布置桌面</h2><p>拖动文具，或依次点两件交换位置。</p>
      <div className="layout-size" aria-live="polite">
        {selected ? <>
          <span>{names[selected]} · {sizeNames[size]}</span>
          <button type="button" onClick={() => setDraft(layout.map(item => item.tool === selected ?
            {...item, size:(size+1)%sizes.length} : item))}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6"
              strokeLinecap="round" aria-hidden="true"><path d="M3 9V3h6m6 0h6v6m0 6v6h-6M3 15v6h6"/></svg>
            {resizeLabels[size]}
          </button>
        </> : <span>选中一件文具可以调整大小。</span>}
      </div>
      <div className="layout-buttons">
        <button type="button" onClick={() => { setDraft(defaults()); select(undefined); }}>
          <Icon name="refresh" size={16}/>恢复默认
        </button>
        <button type="button" onClick={finish}>取消</button>
        <button type="button" onClick={save}>完成<Icon name="check" size={16}/></button>
      </div>
    </div>}
    {!arranging && section === "home" && message && <span className="layout-message" role="status">{message}</span>}
  </div>;
}
