import { useEffect, useRef, useState, type ReactNode } from "react";
import { errorMessage, request, type Job, type RecentItem } from "./api";
import { HomeSuggestions, caption, label, source, type HomeContext, type Summary, type Target } from "./HomeSuggestions";
import { Picker } from "./Picker";
import { positions } from "./RoundJobPicker";
import { TaskPrompt } from "./TaskPrompt";
import { Icon, Notice } from "./ui";
import "./DayPlan.css";

type Task = {
  source?: string | null; version?: number | null; title?: string | null;
  minutes: number; state: "todo" | "done" | "skipped" | "deferred"; reason?: string | null;
};
type Plan = { day: string; revision: number; available: number | null; tasks: Task[] };
type Snapshot = { plan: Plan; project: Summary | null; targets: Record<string, Target> };
type Props = Pick<HomeContext, "open" | "disabled" | "hints"> & {
  jobs: Job[]; items?: RecentItem[]; last?: RecentItem; reminder?: string;
  pending: boolean; children: ReactNode;
};
type Proposal = {
  steps: { ref: string; minutes: number | null; reason: string }[];
  deferred: string[]; question: string | null;
};
const path = "/day-plan";
const states = { done: "已完成", skipped: "今天跳过", deferred: "暂不排", todo: "待做" };

function fromJob(job: Job): Target {
  const stage = job.stage || job.status;
  return {
    kind: "job", id: job.id, revision: job.revision, url: job.url, at: "",
    title: job.company + " · " + job.title,
    subtitle: { active: "待核对", draft: "申请草稿", planned: "待投", submitted: "已投", unknown: "进度未知" }[stage],
  };
}

function linked(item: Target): Task {
  return { source: source(item), version: item.revision, minutes: item.kind === "question" ? 20 : 10, state: "todo" };
}

function propose(choices: Target[]): Task[] {
  const selected = [
    choices.find(item => item.kind === "question" || item.kind === "project"),
    choices.find(item => item.kind === "job"),
    choices.find(item => item.kind === "file"),
    ...choices,
  ];
  const unique = new Set(selected.filter((item): item is Target => !!item));
  return Array.from(unique).slice(0, 3).map(linked);
}

function explain(item?: Target) {
  if (!item) return "按你选的顺序先做这一项。";
  if (item.kind === "file") return "从最近保存的资料开始。";
  if (item.kind === "job") {
    if (item.subtitle === "待核对") return "这份申请还有进度需要核对。";
    if (item.subtitle === "待投" && item.url) return "有原岗位链接，可以先核对申请要求。";
    return "投递清单标为「" + item.subtitle + "」，可以先核对最新进展。";
  }
  if (item.draft) return "这道题有一份草稿，可以先核对。";
  if (item.organized) return "这道题已有个人稿，可以直接回看。";
  if (item.discussed) return "可以从这道题已有的讨论继续。";
  return "从上次的备面记录继续。";
}

function taskName(task: Task, targets: HomeContext["targets"], hints?: HomeContext["hints"]) {
  if (!task.source) return task.title?.trim() || "";
  return targets[task.source] ? label(targets[task.source], hints) : "原记录不可用，请换一项";
}

// 只把本轮待安排的任务编号交给助手。完成与跳过的原任务不参与重排。
function AskToday({ plan, targets, disabled, apply }: {
  plan: Plan; targets: HomeContext["targets"]; disabled: boolean;
  apply: (plan: Plan) => void;
}) {
  const [goal, setGoal] = useState("");
  const [note, inform] = useState("");
  const pending = plan.tasks.filter(task => task.state === "todo" || task.state === "deferred");
  const fixed = plan.tasks.filter(task => !pending.includes(task));
  const byRef = new Map(pending.map((task, index) => ["t" + (index + 1), task]));
  const items = Array.from(byRef, ([ref, task]) => ({
    ref, label: taskName(task, targets), minutes: task.minutes,
  }));
  const previous = Array.from(byRef).filter(([, task]) => task.state === "todo").map(([ref]) => ref);
  const payload = {goal: goal.trim() || undefined, items, previous, minutes: plan.available ?? undefined};
  return <details className="home-request">
    <summary><Icon name="chat" size={16} />请助手调整<Icon name="chevron" size={14} /></summary>
    <p className="hint">只参考待做和暂不排的事项、时间与这次要求。建议由你核对后保存。</p>
    <input aria-label="这次的调整要求" placeholder="例如，先看作品集，其余的今天可以暂缓" maxLength={500}
      value={goal} onChange={event => { setGoal(event.target.value); inform(""); }} />
    <TaskPrompt<Proposal> key={JSON.stringify(pending.map(t => [t.source, t.version]))}
      mode="today" payload={payload} disabled={disabled || !items.length || plan.available === 0}
      label="核对发送范围" onResult={(result, receipt) => {
        if (result.question) { inform(result.question); return; }
        const next = result.steps.map(({ref, minutes, reason}): Task => {
          const task = byRef.get(ref)!;
          return { ...task, minutes: minutes ?? task.minutes, reason, state: "todo" };
        });
        for (const ref of result.deferred) next.push({ ...byRef.get(ref)!, state: "deferred", reason: null });
        apply({ ...plan, tasks: [...next, ...fixed] });
        inform("建议已放入上方清单，请核对后保存。" + (receipt.input_tokens != null && receipt.output_tokens != null
          ? "本次输入 " + receipt.input_tokens + "、输出 " + receipt.output_tokens + " tokens。"
          : "本次用量请查看平台。"));
      }} />
    {note && <p role="status">{note}</p>}
  </details>;
}

function allocation(plan: Plan) {
  let remaining = Math.max(0, Math.min(plan.available ?? 1440, 1440));
  return plan.tasks.map(task => {
    const count = task.state === "todo" ? Math.max(0, Math.min(remaining, task.minutes)) : 0;
    remaining -= count;
    return count;
  });
}

function PlanPanel({ saved, choices, targets, jobs, open, hints, disabled, save, undo }: HomeContext & {
  saved: Plan; jobs: Job[]; choices: Target[]; save: (plan: Plan) => void; undo?: () => void;
}) {
  const [draft, setDraft] = useState<Plan>();
  const [editing, edit] = useState<number>();
  const [showTime, editTime] = useState(false);
  // 最近记录和今日安排分别读取。首次建议在本人动手前可补齐，开始编辑后只用本次草稿。
  const plan = draft ?? (saved.revision ? saved : { ...saved, tasks: propose(choices) });
  const { tasks, available } = plan;
  const preview = !!draft || !saved.revision;
  const times = allocation(plan);
  const first = times.findIndex(n => n > 0);
  const total = times.reduce((x, y) => x + y, 0);
  const names = tasks.map(task => task.source || "custom/" + task.title?.trim());
  const duplicate = new Set(names).size !== tasks.length;
  const outdated = tasks.some(task => task.source && targets[task.source]?.revision !== task.version);
  const badTime = tasks.some(task => !Number.isInteger(task.minutes) || task.minutes < 1 || task.minutes > 1440)
    || (available != null && (!Number.isInteger(available) || available < 0 || available > 1440));
  const invalid = duplicate || outdated || badTime || (!tasks.length && !saved.revision)
    || tasks.some(task => !taskName(task, targets));
  function adjust(next: Task[], minutes = available) {
    setDraft({ ...plan, available: minutes, tasks: next.map(task => ({ ...task, reason: null })) });
  }
  function move(index: number, to: number) {
    const next = [...tasks];
    next.splice(to, 0, ...next.splice(index, 1));
    adjust(next);
    edit(to);
  }
  function change(index: number, task: Task) {
    adjust(tasks.map((old, i) => i === index ? task : old));
  }
  function mark(index: number, state: Task["state"]) {
    // 已有时间上限时按分配值扣减一次。跳过不占用时间，也不触碰任何业务状态。
    save({
      ...plan, available: state === "done" && available != null ? available - times[index] : available,
      tasks: tasks.map((task, i) => i === index ? { ...task, state, reason: null } : task),
    });
  }
  // 岗位批次和版本提示只用于本地选项，不改变任务标识和给助手的内容。
  const jobHints = new Map(positions(jobs).map(row => [row.job.id, row.detail]));
  function detail(item: Target) {
    const hint = item.kind === "job" ? jobHints.get(item.id) : item.kind === "file" ? hints.get(item.id)?.slice(3) : "";
    return [caption(item), hint].filter(Boolean).join(" · ");
  }
  const options = Object.entries(targets).map(([value, item]) => ({
    value, label: item.title, detail: detail(item),
  }));
  return <fieldset className="day-panel" disabled={disabled}>
    <div className="day-overview">
      <div aria-live="polite">
        <strong>{first >= 0 ? "待做 " + times.filter(Boolean).length + " 项"
          : !tasks.length ? "还没安排今天的事" : available === 0 ? "今天暂不安排" : "暂无待做事项"}</strong>
        {first >= 0 && <span>预计 {total} 分钟</span>}
      </div>
      {showTime ? <div className="day-time">
        <label>还可用<input type="number" min={0} max={1440} placeholder="不限" autoFocus
          value={available ?? ""} onChange={event => adjust(tasks, event.target.value ? Number(event.target.value) : null)} />分钟</label>
        <button type="button" className="desk-text" onClick={() => editTime(false)}>确定</button>
      </div> : <button type="button" className="desk-text" onClick={() => editTime(true)}>
        <Icon name="clock" size={15} />{available == null ? "设置可用时间" : "还可用 " + available + " 分钟"}
      </button>}
    </div>
    <ol className="day-list">
      {tasks.map((task, index) => {
        const item = task.source ? targets[task.source] : undefined;
        const name = item?.title || taskName(task, targets) || "请填写任务";
        const active = first === index;
        const status = task.state !== "todo" ? states[task.state] : times[index] ? "" : "时间不足";
        const seq = "第 " + (index + 1) + " 项";
        const reason = task.reason || (active ? explain(item) : "");
        const isEditing = editing === index;
        const stale = task.source && item?.revision !== task.version;
        return <li className="day-row" key={index} data-first={active} data-state={task.state} data-editing={isEditing}>
          {!preview && task.state === "todo" && !isEditing ?
            <button type="button" className="day-check" disabled={invalid} aria-label={"完成" + seq}
              title={"完成" + (available == null ? "" : "，扣减 " + times[index] + " 分钟")}
              onClick={() => mark(index, "done")}><Icon name="check" size={15} /></button> :
            <span className="day-index" aria-hidden="true">{task.state === "done" ? <Icon name="check" size={17} />
              : String(index + 1).padStart(2, "0")}</span>}
          {isEditing ? <div className="day-editor">
            <div className="day-fields">
              <Picker label={seq + "任务"} value={task.source ?? ""} placeholder="查找岗位、资料或备面内容"
                disabled={disabled} options={[
                  {value:"",label:"自己填写"},
                  ...(task.source && !item ? [{ value:task.source, label:"原记录不可用", disabled:true }] : []),
                  ...options,
                ]} onChange={value => {
                  const next = targets[value];
                  change(index, next ? linked(next) : { state:"todo", minutes:task.minutes, title:"" });
                }}/>
              <label><input type="number" aria-label={seq + "预计分钟"} min={1} max={1440}
                value={task.minutes || ""} onChange={event => change(index, { ...task, minutes:Number(event.target.value) })} />分钟</label>
            </div>
            {!task.source ? <input aria-label={seq + "内容"} maxLength={160} placeholder="今天想做的事" autoFocus
              value={task.title ?? ""} onChange={event => change(index, { ...task, title:event.target.value })} />
              : item && <small>{detail(item)}</small>}
            <div className="day-buttons">
              {stale && item && <button type="button" className="desk-text"
                onClick={() => change(index, { ...task, version:item.revision })}>使用最新记录</button>}
              {task.state !== "todo" && <button type="button" className="desk-text"
                onClick={() => change(index, { ...task, state:"todo" })}>放回待做</button>}
              {index > 1 && task.state === "todo" && <button type="button" className="desk-text"
                onClick={() => move(index, 0)}>先做这项</button>}
              {index > 0 && <button type="button" className="desk-text" onClick={() => move(index, index - 1)}>上移</button>}
              {index < tasks.length - 1 && <button type="button" className="desk-text"
                onClick={() => move(index, index + 1)}>下移</button>}
              <button type="button" className="desk-text day-remove" onClick={() => {
                adjust(tasks.filter((_, i) => i !== index));
                edit(undefined);
              }}>移除</button>
              <button type="button" className="day-fold" onClick={() => edit(undefined)}>收起编辑</button>
            </div>
          </div> : <>
            <div className="day-entry">
              {item ? <button type="button" className="desk-text day-name" onClick={() => open(item)}>
                <bdi>{name}</bdi>{active && <span>开始<Icon name="arrow" size={15} /></span>}
              </button> : <strong className="day-name">{name}</strong>}
              {item && <small>{detail(item)}</small>}
              {stale ? <p role="alert">记录已变化，请编辑这项并核对来源。</p> : reason && <p>{reason}</p>}
              {!!times[index] && times[index] < task.minutes && <p>原估计 {task.minutes} 分钟，这次先用 {times[index]} 分钟。</p>}
            </div>
            <div className="day-actions">
              <span>{status || times[index] + " 分钟"}</span>
              {!preview && (task.state === "todo" ?
                <button type="button" className="desk-text" disabled={invalid} onClick={() => mark(index, "skipped")}>跳过</button>
                : <button type="button" className="desk-text" disabled={invalid} onClick={() => mark(index, "todo")}>放回待做</button>)}
              <button type="button" className="desk-text" aria-label={"编辑" + seq} onClick={() => edit(index)}>
                <Icon name="edit" size={15} />编辑
              </button>
            </div>
          </>}
        </li>;
      })}
    </ol>
    {duplicate && <p role="alert">有重复任务，请换一项或移除。</p>}
    {badTime && <p role="alert">请用整数分钟，单项 1 至 1440 分钟，剩余时间可以是 0。</p>}
    <div className="day-tools">
      <button type="button" className="desk-text" disabled={tasks.length >= 30} onClick={() => {
        adjust([...tasks, { title:"", minutes:10, state:"todo" }]);
        edit(tasks.length);
      }}><Icon name="plus" size={16} />添加一项</button>
      {!!tasks.length && <AskToday plan={plan} targets={targets} disabled={disabled || invalid}
        apply={next => { edit(undefined); setDraft(next); }} />}
    </div>
    {preview && (draft || !!tasks.length) && <div className="day-save">
      <small>{draft ? "尚未保存" : "根据最近记录拟定"}</small>
      {draft && <button type="button" className="desk-text" onClick={() => {
        edit(undefined);
        editTime(false);
        setDraft(undefined);
      }}>取消调整</button>}
      <button type="button" className="primary" disabled={invalid} onClick={() => save(plan)}>保存今日计划</button>
    </div>}
    {!preview && undo && <div className="day-save">
      <button type="button" className="desk-text" onClick={undo}>撤销上次调整</button>
    </div>}
  </fieldset>;
}

export function DayPlan({ jobs, items, open, disabled, last, reminder, hints, children, pending }: Props) {
  const [data, setData] = useState<Snapshot>();
  const [error, warn] = useState("");
  const [busy, lock] = useState(false);
  const [previous, remember] = useState<Plan>();
  const [reload, refresh] = useState(0);
  const generation = useRef(0);
  useEffect(() => {
    if (busy || error) return;
    const seq = ++generation.current;
    const controller = new AbortController();
    request<Snapshot>(path, "GET", undefined, controller.signal).then(next => {
      if (seq === generation.current && !controller.signal.aborted) setData(next);
    }).catch(() => {
      if (seq === generation.current && !controller.signal.aborted) warn("暂时读不到今天的安排。");
    });
    return () => controller.abort();
  }, [items, busy, error, reload]);
  useEffect(() => {
    if (!data) return;
    const midnight = new Date();
    midnight.setHours(24, 0, 1, 0);
    const timer = window.setTimeout(() => refresh(n => n + 1), midnight.getTime() - Date.now());
    return () => window.clearTimeout(timer);
  }, [data]);
  async function persist(plan: Plan, undo = false) {
    if (busy || !data || disabled || error) return;
    ++generation.current;
    lock(true);
    try {
      const next = await request<Snapshot>(path, "PUT", plan);
      remember(undo ? undefined : data.plan);
      setData(next);
    } catch (e) {
      warn(errorMessage(e, "未收到保存结果，请重新读取核对。"));
    } finally { lock(false); }
  }
  const warning = error && <Notice error>{error}<button onClick={() => warn("")}>重新读取</button></Notice>;
  if (!data) return warning || <p role="status">正在读取今日计划…</p>;
  const {plan, project} = data;
  const targets: Record<string, Target> = { ...data.targets };
  for (const item of items ?? []) targets[source(item)] ??= item;
  const positions = jobs.map(fromJob);
  for (const item of positions) targets[source(item)] = item;
  const prep = (items ?? []).filter(item => item.kind === "question" || item.kind === "project");
  const files = (items ?? []).filter(item => item.kind === "file");
  const recentJobs = new Set([
    ...positions.filter(item => item.subtitle === "待核对").slice(0, 3),
    ...positions.filter(item => item.subtitle === "待投" && item.url).slice(0, 4),
    ...positions.slice(0, 5),
  ]);
  const current = project?.current_id ? "question/" + project.id + "/" + project.current_id : undefined;
  const keys = new Set([
    ...(current && targets[current] ? [current] : []),
    ...prep.map(source), ...Array.from(recentJobs, source), ...files.map(source),
    ...(project?.questions.slice(0, 6) ?? []),
  ]);
  const choices = Array.from(keys, key => targets[key]);
  const context = { targets, disabled: disabled || busy || !!error, open, hints };
  return <>
    {warning}
    <div id="day-plan" className="day-plan">
      <PlanPanel {...context} jobs={jobs} saved={plan} choices={choices}
        key={plan.day + "/" + plan.revision} save={persist}
        undo={previous?.day === plan.day && previous.revision + 1 === plan.revision
          ? () => persist({ ...previous, revision:plan.revision }, true) : undefined} />
    </div>
    {(!!choices.length || pending || last) && <details className="day-more">
      <summary>最近进展与建议<Icon name="chevron" size={15} /></summary>
      {children}
      <HomeSuggestions {...context} choices={choices} project={project} last={last} reminder={reminder} />
    </details>}
  </>;
}
