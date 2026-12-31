import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, errorMessage } from "./api";
import { ModePanel, useAgentSettings } from "./AgentMode";
import { Drawer, localTime } from "./Drawer";
import { memoryLabels } from "./PrepMemory";
import { Icon, Notice } from "./ui";
import {
  correctDailySource, deleteDailyItem, readAutonomy, readDailyMemory, runDailyMemory, setAutonomy, setDailyMemory,
  type Autonomy, type DailyMemory, type DailySource, type DailyTool, type MemoryPart,
} from "./dailyControlApi";
import "./DailyControl.css";

type Props = { onChange: () => void; onClose: () => void; onKnowledge?: () => void };
type Save<T> = (action: () => Promise<T>, mode?: "manual" | "revoke") => Promise<void>;

// 两项授权分别读取、分别提交。没有回执时只允许重新核对，不自动重放。
function useControl<T>(read: (signal: AbortSignal) => Promise<T>, onChange: Props["onChange"]) {
  const [state, setState] = useState<T>();
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState("");
  const [saving, setSaving] = useState(false);
  const [reading, setReading] = useState(false);
  const [manual, setManual] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const lock = useRef<{manual:boolean} | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    read(controller.signal).then(data => {
      if (!controller.signal.aborted) setState(data);
    }).catch(cause => {
      if (!controller.signal.aborted) setError(errorMessage(cause, "暂时无法核对设置。"));
    }).finally(() => {
      if (!controller.signal.aborted) setReading(false);
    });
    return () => controller.abort();
  }, [read, attempt]);

  const save: Save<T> = async (action, mode) => {
    // 整理时仍可撤权。撤权优先，迟到的整理回执不能覆盖新状态。
    if (!state || error || reading || (lock.current && !(lock.current.manual && mode === "revoke"))) return;
    const operation = {manual: mode === "manual"};
    lock.current = operation;
    setManual(operation.manual);
    setSaving(!operation.manual);
    setConflict("");
    try {
      const value = await action();
      if (lock.current !== operation) return;
      setState(value);
      onChange();
    } catch (cause) {
      if (lock.current !== operation) return;
      if (cause instanceof ApiError && cause.status === 409) {
        setConflict(cause.message);
        setReading(true);
        setAttempt(n => n + 1);
        onChange();
        return;
      }
      setError(errorMessage(cause, "未收到处理结果，请重新核对。"));
    } finally {
      if (lock.current === operation) {
        lock.current = null;
        setManual(false);
        setSaving(false);
      }
    }
  };
  function reload() {
    if (lock.current) return;
    setReading(true);
    setError("");
    setConflict("");
    setAttempt(n => n + 1);
  }
  return {state, error, conflict, saving, reading, manual, save, reload};
}

function Permission<T extends Autonomy | DailyMemory>({title, control, busy, children}: {
  title: string; control: ReturnType<typeof useControl<T>>; busy: boolean;
  children: (state: T, save: Save<T>) => ReactNode;
}) {
  const { state, error, conflict, saving, reading, reload, save } = control;
  return <section className="daily-section" aria-label={title}>
    <div className="daily-row">
      <h3>{title}</h3>
      <span role="status" className={state?.enabled && !error ? "daily-on" : ""}>
        {saving ? "正在保存…" : error ? "待核对" : !state || reading ? "读取中…" : state.enabled ? "已开启" : "已关闭"}
      </span>
    </div>
    {error && <Notice error>{error}
      <button type="button" disabled={busy} onClick={reload}>重新核对</button>
    </Notice>}
    {conflict && !error && <Notice error>{conflict}</Notice>}
    {state && <fieldset disabled={busy || !!error || reading}>
      {state.message && <p className="daily-feedback" role="status">{state.message}</p>}
      {children(state, save)}
    </fieldset>}
  </section>;
}

function Limit({label, value, min, max, change}: {
  label:string; value:string; min:number; max:number; change:(value:string)=>void;
}) {
  return <label className="daily-limit">{label}
    <input type="number" required min={min} max={max} step={1} value={value}
      onChange={event=>change(event.target.value)} aria-label={label + "次数"}/>
    次
  </label>;
}

const tools = [
  ["calendar", "calendar", "面试日历", "本周、下周的场次、时间与轮次"],
  ["jobs", "briefcase", "投递记录", "公司、岗位、进度与投递日期"],
  ["prep", "book", "备面进度", "条目、问题和准备进度"],
  ["memory", "chat", "日常记忆", "已整理的经验、偏好和已确认的求职概况"],
] as const;

function DeskGrant({state, save}: { state:Autonomy; save:Save<Autonomy> }) {
  const [selected, setSelected] = useState<DailyTool[]>(state.enabled ? state.tools : []);
  const [jd, setJd] = useState(state.enabled && state.include_jd);
  const [pending, setPending] = useState(state.enabled && state.use_pending);
  const [count, setCount] = useState(String(state.max_calls));
  const recommended = state.recommended_tokens ?? 1024;
  // 已授权的额度只随本人选择改变。单独变更工具或次数不能顺便提高输出上限。
  const [tokens, setTokens] = useState(state.enabled ? state.max_tokens : recommended);
  const valid = Number.isInteger(+count) && +count >= 2 && +count <= 5 && selected.length > 0;
  const changed = tokens !== state.max_tokens || +count !== state.max_calls || jd !== state.include_jd || pending !== state.use_pending ||
    tools.some(([key]) => selected.includes(key) !== state.tools.includes(key));
  function toggle(tool: DailyTool, checked:boolean) {
    setSelected(list => checked ? [...list,tool] : list.filter(k=>k!==tool));
    if (tool === "jobs" && !checked) setJd(false);
    if (tool === "memory" && !checked) setPending(false);
  }

  return <>
    <p>提问时，助手可按需把勾选的内容发给 <strong>{state.model} · {state.host}</strong>。修改记录仍会先问你。</p>
    <div className="daily-tools">
      {tools.map(([key, icon, name, detail]) => <label key={key}>
        <input type="checkbox" checked={selected.includes(key)} onChange={e=>toggle(key,e.target.checked)}/>
        <span><b><Icon name={icon} size={16}/>{name}</b><small>{detail}</small></span>
      </label>)}
      {selected.includes("jobs") && <label className="daily-jd">
        <input type="checkbox" checked={jd} onChange={e=>setJd(e.target.checked)}/>
        找到唯一岗位时，允许查阅最新岗位描述
      </label>}
      {selected.includes("memory") && <label className="daily-jd">
        <input type="checkbox" aria-label="即用待整理原话" checked={pending} onChange={e=>setPending(e.target.checked)}/>
        <span><b>即用待整理原话</b>
          <small>从待整理的发言中选最多 3 条相关原话，临时补充本次要求和限制。{!pending && "未开启时，最近 3 条仅用于核对更正。"}连同已整理的内容，最多 6 段、3,000 字。</small>
        </span>
      </label>}
    </div>
    {recommended > 1024 && <label className="daily-reserve">
      <input type="checkbox" checked={tokens===recommended}
        onChange={e=>setTokens(e.target.checked ? recommended : 1024)}/>
      允许较长回答，每次输出上限从 1,024 提至 {recommended.toLocaleString()} tokens，费用可能增加
    </label>}
    <p>每次最多输出 {tokens.toLocaleString()} tokens，按平台计费。授权跨重启保留，换模型或地址后需重新授权。</p>
    <details className="daily-more">
      <summary>调用上限说明</summary>
      <p>每次提问从第一次调用开始算，最多在本机查阅 8 次。整项输入上限 {state.max_chars.toLocaleString()} 个字符。</p>
    </details>
    <div className="daily-row">
      <Limit label="每次提问最多调用" min={2} max={5} value={count} change={setCount}/>
      <div className="daily-buttons">
        {state.enabled && <button type="button" onClick={()=>void save(()=>setAutonomy(state))}>撤回授权</button>}
        {(!state.enabled || changed) && <button type="button" className="primary"
          disabled={!state.model || !state.host || !valid}
          onClick={()=>void save(()=>setAutonomy(state,{tools:selected, include_jd:jd, use_pending:pending, max_calls:+count, max_tokens:tokens}))}>
          {state.enabled ? "更新授权" : "授权并开启"}
        </button>}
      </div>
    </div>
    {!!selected.length && !valid && <small>调用次数需为 2 到 5 的整数。</small>}
  </>;
}

type EditProps = { state: DailyMemory; save: Save<DailyMemory> };
const levels = {topic:"主题要点", pattern:"可能的规律", profile:"对我的理解"};
const removeMessages = {
  source:"删除这条原话？相关摘录和归纳也会失效。删除后无法恢复。",
  note:"删除这条摘录？相关归纳也会失效，原始发言保留。删除后无法恢复。",
  insight:"删除这条归纳？保留原始发言和摘录。删除后无法恢复。",
};

function Source({source,save}: {source:DailySource; save:Save<DailyMemory>}) {
  const [draft, edit] = useState<string>();
  return <div className="daily-source">
    <small>{localTime(source.at)}{source.pending && (
      source.priority === "urgent" || source.priority === "high" ? " · 优先整理" : " · 待整理"
    )}</small>
    {draft === undefined ? <>
      <p>{source.text}</p>
      <button type="button" className="quiet" onClick={()=>edit(source.text)}>纠正原话</button>
    </> : <>
      <textarea rows={3} maxLength={3000} value={draft} onChange={e=>edit(e.target.value)} aria-label="更正我的发言"/>
      <small>旧摘录和归纳将失效。开启自动整理时，更正内容会进入待整理队列。</small>
      <div className="daily-buttons">
        <button type="button" className="quiet" onClick={()=>edit(undefined)}>取消</button>
        <button type="button" className="primary" disabled={!draft.trim() || draft.trim()===source.text}
          onClick={()=>void save(()=>correctDailySource(source,draft.trim()))}>保存更正</button>
      </div>
    </>}
  </div>;
}

function Group({title, count, children}: { title:string; count:number; children:()=>ReactNode }) {
  // 查授权时不挂载全部历史文本。折叠已打开的组时保留尚未提交的更正。
  const [seen, show] = useState(false);
  if (!count) return null;
  return <details onToggle={event=>{if (event.currentTarget.open) show(true);}}>
    <summary>{title} · {count}</summary>
    {seen && children()}
  </details>;
}

function MemoryList({state,save}: EditProps) {
  if (!state.sources.length) return null;
  const sources = new Map(state.sources.map(s=>[s.id,s]));
  function evidence(ids:string[]) {
    return <details className="daily-evidence">
      <summary>查看依据与纠正</summary>
      {ids.map(id => {
        const source = sources.get(id);
        return source && <Source key={id + source.revision} source={source} save={save}/>;
      })}
    </details>;
  }
  function remove(type:MemoryPart, item:DailySource | DailyMemory["notes"][number] | DailyMemory["insights"][number]) {
    if (window.confirm(removeMessages[type])) void save(()=>deleteDailyItem(type,item));
  }
  return <div className="daily-list">
    <Group title="助手归纳" count={state.insights.length}>
      {()=>state.insights.map(i=><article key={i.id}>
        <small>{levels[i.level]}</small><p>{i.text}</p>
        {evidence(i.source_ids)}
        <button type="button" className="quiet" onClick={()=>remove("insight",i)}>删除归纳</button>
      </article>)}
    </Group>
    <Group title="我的原话" count={state.sources.length}>
      {()=>state.sources.map(s=><article key={s.id}>
        <Source key={s.revision} source={s} save={save}/>
        <button type="button" className="quiet" onClick={()=>remove("source",s)}>删除原话</button>
      </article>)}
    </Group>
    <Group title="原话摘录" count={state.notes.length}>
      {()=>state.notes.map(n=><article key={n.id}>
        <small>{memoryLabels[n.kind]}</small><p>{n.text}</p>
        {evidence([n.source_id])}
        <button type="button" className="quiet" onClick={()=>remove("note",n)}>删除摘录</button>
      </article>)}
    </Group>
  </div>;
}

function MemoryGrant({state, save, reload, manual}: EditProps & {reload:()=>void; manual:boolean}) {
  const [count, setCount] = useState(String(state.max_calls));
  const [reserve, setReserve] = useState(state.reserve_last);
  const valid = Number.isInteger(+count) && +count >= 1 && +count <= 24;
  const reserveLast = +count > 1 && reserve;
  const dirty = +count !== state.max_calls || reserveLast !== state.reserve_last;
  const running = manual || !!state.running;
  const extra = state.used >= state.max_calls;
  const next = state.pending > 0 ? "整理原话" : "归纳摘录";
  const work = state.pending > 0 || state.changed > 0;
  const canRun = state.enabled && work && !running && !dirty;
  function run() {
    if (!canRun) return;
    if (extra && !window.confirm(
      `今日常规次数已用完。允许额外调用 1 次${next}？\n${state.model} · ${state.host}\n按平台计费，仅限这一次，每日上限不变。`
    )) return;
    void save(()=>runDailyMemory(state, extra),"manual");
  }
  return <>
    <p>开启后，你在书桌新发的消息会保存在本机。后台可将原话、摘录和归纳发给 <strong>{state.model} · {state.host}</strong> 整理，按平台另行计费。重启后仍生效。</p>
    <div className="daily-row">
      <Limit label="每天最多调用" min={1} max={24} value={count} change={setCount}/>
      <div className="daily-buttons">
        {state.enabled && <button type="button" onClick={()=>void save(()=>setDailyMemory(state),"revoke")}>停止整理</button>}
        {(!state.enabled || dirty) &&
          <button type="button" className="primary" disabled={running || !valid || !state.host || !state.model}
            onClick={()=>void save(()=>setDailyMemory(state,+count,reserveLast))}>
            {state.enabled ? "更新日限" : "开启自动整理"}
          </button>}
      </div>
    </div>
    {!valid && <small>每天可调用 1 到 24 次，请输入整数。</small>}
    {valid && +count>1 && <label className="daily-reserve">
      <input type="checkbox" checked={reserveLast} onChange={e=>setReserve(e.target.checked)}/>
      留最后 1 次给急需的内容或手动整理
    </label>}
    {(state.enabled || state.used > 0 || state.extra_used > 0) && <div className="daily-row daily-usage">
      <small>今日已用 {state.used} / {state.max_calls} 次{state.extra_used > 0 && ` · 另用 ${state.extra_used} 次`}</small>
      <button type="button" className="quiet" disabled={manual} onClick={reload}><Icon name="refresh" size={14}/>刷新状态</button>
    </div>}
    {(work || running) && <div className="daily-row daily-run">
      <div>
        <strong>{state.pending} 条原话待整理 · {state.changed} 条摘录待归纳</strong>
        {state.enabled && work && <small>{running
          ? (state.running === "reflect" || !state.pending ? "正在归纳摘录…" : "正在整理原话…")
          : dirty ? "请先更新日限，或改回原设置。"
          : `本次${next}，${extra ? "需另行确认额外 1 次。" : "最多用掉今天的 1 次。"}`
        }</small>}
      </div>
      <button type="button" disabled={!canRun} onClick={e=>{if (e.detail<=1) run();}}>立即整理</button>
    </div>}
    {state.feedback && !manual && <small role="status">{state.feedback}</small>}
    <details className="daily-more">
      <summary>何时整理与计费</summary>
      <p>急需的发言优先处理。其他发言按重要程度，空闲 2、15 或 60 分钟后整理，攒够一批也可提前。值得深入的摘录再单独归纳。手动整理每次只做其中一步。</p>
      <p>每次输入最多 60,000 个字符，输出最多 {state.max_tokens.toLocaleString()} tokens。按本机日期计数，改额度和重新开启都保留当天用量。</p>
      <p>停止后保留原记录，已发出的请求仍可能计费。换模型需重新授权。是否在书桌回答里使用这些记忆，由上方的「日常记忆」单独控制。</p>
    </details>
  </>;
}

export function DailyControl({onChange, onClose, onKnowledge}:Props) {
  const access = useAgentSettings();
  const [switching, setSwitching] = useState(false);
  const [syncError, syncFailed] = useState(false);
  function changed() {
    onChange();
    if (access?.settings.agent_mode) {
      void api.settings().then(access.update).catch(()=>syncFailed(true));
    }
  }
  const desk = useControl(readAutonomy,changed);
  const memory = useControl(readDailyMemory,changed);
  const busy = switching || desk.saving || memory.saving;
  const advanced = <>
    <Permission title="书桌助手可查阅的内容" control={desk} busy={busy}>
      {(state,save)=><DeskGrant key={state.revision} state={state} save={save}/>}
    </Permission>
    <Permission title="自动整理日常记忆" control={memory} busy={busy}>
      {(state,save)=><MemoryGrant key={state.revision} state={state} save={save}
        reload={memory.reload} manual={memory.manual}/>}
    </Permission>
  </>;
  return <Drawer paper title="助手权限与记忆" close={onClose} locked={busy}>
    <div className="daily-control">
      {syncError?<Notice error>权限已更新，请刷新后查看当前设置。</Notice>:
        <ModePanel busy={busy} saving={setSwitching} changed={onChange}/>}
      {access?.settings.agent_mode ? access.settings.agent_mode!=="local" &&
        <details className="daily-advanced">
          <summary>高级设置</summary>
          {advanced}
        </details> : advanced}
      <section className="daily-section" aria-label="日常记忆">
        <div className="daily-row">
          <h3>日常记忆</h3>
          {onKnowledge && <button type="button" className="quiet" disabled={busy || memory.manual}
            onClick={onKnowledge}>求职概况与备面记录 →</button>}
        </div>
        {memory.state && !memory.error && (memory.state.sources.length
          ? <fieldset disabled={busy || memory.manual || memory.reading}>
              <MemoryList state={memory.state} save={memory.save}/>
            </fieldset>
          : <small>还没有整理过的书桌对话。</small>)}
      </section>
    </div>
  </Drawer>;
}
