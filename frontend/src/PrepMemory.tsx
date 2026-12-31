import { useEffect, useMemo, useRef, useState } from "react";
import { localTime } from "./Drawer";
import type { PrepActions } from "./Prep";
import { prep, type Fragment, type MemoryChange, type MemoryKind, type Project,
  type Question, type Receipt, type ReceiptSummary, type ReviewInsight, type Turn } from "./prepApi";
import { errorMessage, request } from "./api";
import type { Segment } from "./interviewApi";
import { relatedTo } from "./prepPrompts";
import { Icon } from "./ui";

export const memoryLabels: Record<MemoryKind, string> = {
  personal: "本人分工", team: "团队做法", idea: "本人观点或设想",
  difficulty: "卡点", method: "做法", preference: "偏好", episode: "经历",
};
const states: Record<Fragment["status"], string> = {
  active: "可用", unavailable: "来源不可用", correct: "已纠正", resolve: "已解决", disable: "已停用",
};
const commands: Record<MemoryChange, string> = {
  correct: "纠正", resolve: "标为已解决", disable: "停用", delete: "删除",
};
const descriptions: Record<MemoryChange, string> = {
  correct: "核对分类和内容后保存。更正会成为本题的新发言，保留原讨论。",
  resolve: "以后不再把这一点当作卡点，其他片段保留。",
  disable: "以后不再使用这条记忆，原讨论和历史回答保留。",
  delete: "删除这条记忆后无法恢复。原讨论和历史回答仍保留在本机。",
};

function Origin({ question, id }: { question: Question; id: string }) {
  const source = question.turns.find(t => t.id === id && t.role === "user");
  if (!source) return <small>原发言不可用</small>;
  const label = source.style === "try" ? "我的试答" : source.style === "correction" ? "我的更正" : "我的原话";
  return <details>
    <summary>查看出处 · {label} · {localTime(source.created_at)}</summary>
    <div className="prep-quote">{source.text}</div>
  </details>;
}

export function ReviewSource({ item }: {
  item: Pick<ReviewInsight, "kind" | "label" | "created_at" | "text">;
}) {
  return <span>
    <b>面试复盘 · {memoryLabels[item.kind]}</b><br />
    <small>{item.label} · {localTime(item.created_at)}</small><br />
    <span style={{whiteSpace:"pre-wrap"}}>{item.text}</span>
  </span>;
}

const reviewLimit = 12;

type InterviewNote = Pick<Segment,"id"|"speaker"|"text"|"uncertain"> & {round_id:string;label:string};
type ReviewData = {notes:InterviewNote[]; items:ReviewInsight[]; error:boolean};
export type ReviewLibrary = {data?:ReviewData; refresh:()=>void};

// 同一条目内换题只做本地匹配。从日历回到备面时重新读取，避免沿用已更正的内容。
export function useReviewLibrary(active:boolean, single:boolean):ReviewLibrary {
  const [data, setData] = useState<ReviewData>();
  const [attempt, reload] = useState(0);
  useEffect(() => {
    setData(undefined);
    if (!active) return;
    const controller = new AbortController();
    const {signal} = controller;
    void Promise.allSettled([
      request<InterviewNote[]>("/interviews/prep-notes","GET",undefined,signal),
      single ? prep.reviews(signal) : Promise.resolve([]),
    ]).then(([notes, insights]) => {
      if (!signal.aborted) setData({
        notes:notes.status==="fulfilled" ? notes.value : [],
        items:insights.status==="fulfilled" ? insights.value : [],
        error:notes.status==="rejected" || insights.status==="rejected",
      });
    });
    return () => controller.abort();
  }, [active,single,attempt]);
  return {data, refresh:()=>reload(n=>n+1)};
}

function NoteQuote({note,remaining,quote}:{note:InterviewNote;remaining:number;quote:(s:string)=>void}) {
  const [part,pick] = useState("");
  const speaker = {interviewer:"面试官",candidate:"本人",unknown:""}[note.speaker];
  const source = ["面后笔记",note.label,speaker,note.uncertain && "内容待核实"].filter(Boolean).join(" · ");
  const text = "【" + source + "】\n" + (part || note.text).replace(/^/gm,"> ");
  return <div className="entry-review-note">
    <b>{source}</b>
    <textarea aria-label={"面后笔记 · " + note.label} value={note.text} readOnly rows={2}
      onSelect={e=>pick(note.text.slice(e.currentTarget.selectionStart,e.currentTarget.selectionEnd).trim())}/>
    {text.length > remaining ? <small>内容较长，可选中一段再引用。</small> :
      <button type="button" className="quiet" onClick={()=>quote(text)}>
        {part ? "引用选段到输入框" : "引用到输入框"}
      </button>}
  </div>;
}

export function ReviewChoices({library,question,selected=[],change,remaining,quote}: {
  library:ReviewLibrary; question:string; selected?: ReviewInsight[]; change: (next?: ReviewInsight[]) => void;
  remaining:number; quote:(text:string)=>void;
}) {
  const {data} = library;
  const panel = useRef<HTMLDetailsElement>(null);
  const [open,expand] = useState(false);
  const {notes,matched,others} = useMemo(()=>{
    const matches = relatedTo(question);
    const matched:ReviewInsight[] = [], others:ReviewInsight[] = [];
    for (const item of data?.items ?? []) (matches(item.text) ? matched : others).push(item);
    return {notes:data?.notes.filter(note=>matches(note.text)) ?? [], matched, others};
  },[data,question]);
  if (!data || (!notes.length && !data.items.length && !selected.length && !data.error)) return null;
  const chosen = new Set(selected.map(item => item.id));
  const title = chosen.size ? "已选 " + chosen.size + " 条复盘经验"
    : notes.length ? "有 " + notes.length + " 条相关面后笔记"
    : matched.length ? "有 " + matched.length + " 条相关复盘经验" : "参考面试复盘";
  return <details className="entry-reviews" ref={panel} onToggle={e=>expand(e.currentTarget.open)}>
    <summary>{title}<Icon name="chevron" size={14}/></summary>
    {open && <div className="pref-content prep-experiences" role="group" aria-label="参考面试复盘">
      {notes.map(note=><NoteQuote key={note.id} note={note} remaining={remaining} quote={text=>{
        if (panel.current) panel.current.open=false;
        quote(text);
      }}/>)}
      {!!(data.items.length || chosen.size) && <div className="prep-row">
        <h3>本次参考 · 已选 {chosen.size} / {reviewLimit}</h3>
        {!!chosen.size && <button type="button" className="quiet" onClick={()=>change()}>取消参考</button>}
      </div>}
      {[...matched,...others].map(item => <label key={item.id}>
          <input type="checkbox" checked={chosen.has(item.id)}
            disabled={chosen.size >= reviewLimit && !chosen.has(item.id)}
            onChange={e => change(e.target.checked
              ? [...selected, item] : selected.filter(other => other.id !== item.id))} />
          <ReviewSource item={item} />
      </label>)}
      {data.error && <p role="alert">部分面试记录暂时无法读取。</p>}
      <button type="button" className="quiet" onClick={()=>{change();library.refresh();}}>
        {chosen.size ? "刷新并重新选择" : "刷新面试记录"}
      </button>
    </div>}
  </details>;
}

export function Adoption({ turn, question }: { turn: Turn; question: Question }) {
  if (turn.sent_count === undefined) return null;
  const uses = turn.adopted ?? [];
  const count = turn.adopted_count;
  return <details className="prep-uses">
    <summary>回答时发送 {turn.sent_count} 条记忆 · {
      count === undefined ? "采用数量未知" : "采用 " + count + " 条"
    }</summary>
    <p className="hint">此处只统计交给本次回答的片段。采用项由回答声明，已核对来源。</p>
    {uses.map((use, index) => <div className="prep-citation" key={index}>
      {use.effect === "review" ? <ReviewSource item={use} /> : <>
        <b>{memoryLabels[use.kind]} · {use.effect === "followup" ? "调整追问" :
          use.effect === "personalize" ? "调整练法" : "回答依据"}</b>
        <div>{use.text}</div>
        <Origin question={question} id={use.turn_id} />
      </>}
    </div>)}
    {count !== undefined && count > uses.length && <p>部分依据已失效，不再展示。</p>}
  </details>;
}

type Context = { question: Question; edit: PrepActions["edit"] };
function FragmentEntry({ question, edit, item }: Context & { item: Fragment }) {
  const [action, setAction] = useState<MemoryChange>();
  const [text, setText] = useState("");
  const [kind, setKind] = useState(item.kind);
  const options: MemoryChange[] = [];
  if (item.active) {
    options.push("correct");
    if (item.kind === "difficulty") options.push("resolve");
    options.push("disable");
  }
  options.push("delete");

  async function apply() {
    if (!action) return;
    const saved = await edit({ op: "fragment", action, question_id: question.id, memory_id: item.id,
      text: action === "correct" ? text.trim() : undefined, new_kind: action === "correct" ? kind : undefined });
    if (saved) setAction(undefined);
  }

  return <article className="prep-memory">
    <div><b>{memoryLabels[item.kind]}</b> · {item.active ? item.text :
      states[item.status] + " · " + localTime(item.created_at)}</div>
    {item.active && <Origin question={question} id={item.turn_id} />}
    {!action ? <div className="prep-buttons">
      {options.map(key => <button key={key} className="quiet" onClick={() => {
        setAction(key);
        setText(item.text);
        setKind(item.kind);
      }}>{commands[key]}</button>)}
    </div> : <div className="prep-change">
      {action === "correct" && <>
        <label>片段分类
          <select value={kind} onChange={e => setKind(e.target.value as MemoryKind)}>
            {Object.entries(memoryLabels).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </label>
        <label>更正这条记忆
          <textarea autoFocus rows={2} maxLength={3000} value={text} onChange={e => setText(e.target.value)} />
        </label>
      </>}
      <p className="hint">{descriptions[action]}</p>
      <div className="prep-buttons">
        <button className="quiet" onClick={() => setAction(undefined)}>取消</button>
        <button disabled={action === "correct" && (!text.trim() || (text.trim() === item.text && kind === item.kind))}
          onClick={() => void apply()}>确认{commands[action]}</button>
      </div>
    </div>}
  </article>;
}

export function Fragments({ question, edit }: Context) {
  if (!question.fragments?.length) return null;
  const active = question.fragments.filter(f => f.active);
  const past = question.fragments.filter(f => !f.active);
  const row = (item: Fragment) =>
    <FragmentEntry key={item.id + item.status} item={item} question={question} edit={edit} />;
  return <details className="prep-experiences">
    <summary>Agent 对我的了解 · 本题 {active.length} 条可用</summary>
    <p className="hint">片段取自本题发言。分类可供核对，手动更改不调用模型。</p>
    {active.map(row)}
    {!!past.length && <details>
      <summary>不再使用的记忆 · {past.length}</summary>
      {past.map(row)}
    </details>}
  </details>;
}

export function Inference({ question, edit }: Context) {
  const [confirming, setConfirming] = useState(false);
  const guess = question.hypothesis;
  if (!guess) return null;
  if (guess.status !== "active") return <p className="hint">本题推测{
    { withdrawn: "已撤回", invalidated: "已失效", confirmed: "已确认" }[guess.status]
  }，不再推断。</p>;
  return <article className="prep-experiences">
    <h3>助手推测 · 待本人核实</h3>
    <div>{guess.statement}</div>
    <details>
      <summary>查看推测依据 · {guess.evidence.length} 条</summary>
      {guess.evidence.map((item, index) => <div className="prep-citation" key={index}>
        <b>{memoryLabels[item.kind]}</b>
        <div>{item.text}</div>
        <Origin question={question} id={item.turn_id} />
      </div>)}
    </details>
    {confirming ? <>
      <p className="hint">撤回后不再归纳本题推测，保留原始发言。</p>
      <div className="prep-buttons">
        <button className="quiet" onClick={() => setConfirming(false)}>取消</button>
        <button onClick={() => edit({ op: "withdraw", question_id: question.id })}>确认撤回</button>
      </div>
    </> : <button className="quiet" onClick={() => setConfirming(true)}>撤回推测</button>}
  </article>;
}

const receiptStatus = { saved: "已保存", no_change: "未改动", unknown: "结果未知" };
const stageLabels = {
  prep_chat:"备面对话", prep_interview:"条目讨论", prep_checklist:"整理问题", prep_discuss:"本题讨论", prep_answer:"起草回答",
  coach_memory:"核对经验", coach_practice:"备面建议",
  memory: "记忆分析", discussion: "讨论回答", organize: "整理发言", reflect: "归纳经验", practice: "本题练习",
};

export function UsageReceipt({ project, id }: { project: Project; id: string }) {
  const [receipt, setReceipt] = useState<Receipt>();
  const [history, setHistory] = useState<ReceiptSummary[]>();
  const [selected, setSelected] = useState<string>();
  const [busy, setBusy] = useState<"history" | "latest" | "entry">();
  const [error, setError] = useState("");
  async function toggleHistory() {
    setError("");
    setReceipt(undefined);
    setSelected(undefined);
    if (history) {
      setHistory(undefined);
      return;
    }
    setBusy("history");
    try {
      const { items } = await prep.receipts(project);
      if (!Array.isArray(items)) throw new Error();
      setHistory(items);
    } catch (cause) {
      setError(errorMessage(cause, "未能读取历史回执，请稍后手动核对。"));
    } finally {
      setBusy(undefined);
    }
  }
  async function check(entry?: string) {
    const target = entry ?? id;
    setSelected(entry);
    setBusy(entry ? "entry" : "latest");
    setError("");
    setReceipt(undefined);
    try {
      const result = await prep.receipt(project, target);
      if (result.project_id !== project.id || result.operation_id !== target) throw new Error();
      setReceipt(result);
      setHistory(items => items?.map(item => item.operation_id === target ? { ...item, status: result.status } : item));
    } catch (cause) {
      setError(errorMessage(cause, "未能核对回执，未重发请求。"));
    } finally {
      setBusy(undefined);
    }
  }
  const detail = <>
    {error && <p role="alert">{error}</p>}
    {receipt && <div role="status">
      <p>{receipt.status === "saved" ? "本机已保存，请核对最新记录。" :
        receipt.status === "no_change" ? "本次未改动记忆。" : "本机未确认结果，请先核对平台用量，避免重复发送。"}</p>
      {receipt.prior_calls === 1 && <p>查找原题已调用 1 次，以下为继续本题的请求记录。</p>}
      {receipt.calls.map(call => <p key={call.id}>
        {stageLabels[call.stage]} · {call.received_at ?
          "输入 " + (call.input_tokens ?? "未知") + "，输出 " + (call.output_tokens ?? "未知") + " tokens" :
          "用量未知，可能已计费"}
      </p>)}
    </div>}
  </>;
  return <div className="prep-receipt">
    <button className="quiet" disabled={!!busy} onClick={() => void check()}>
      {busy === "latest" ? "正在核对…" : "核对最近用量"}
    </button>
    <button className="quiet" aria-expanded={!!history} disabled={!!busy} onClick={() => void toggleHistory()}>
      {busy === "history" ? "正在读取…" : history ? "收起历史回执" : "历史回执"}
    </button>
    {!selected && detail}
    {history && <div className="prep-receipt-list">
      {!history.length && <p>暂无记忆任务回执。</p>}
      {history.map(item => {
        const index = project.questions.findIndex(q => q.id === item.question_id);
        const title = index < 0 ? "未关联题目" : `第 ${index + 1} 题 · ${project.questions[index].text}`;
        const chosen = selected === item.operation_id;
        return <div key={item.operation_id}>
          <button className="quiet" disabled={!!busy} onClick={() => void check(item.operation_id)}>
            <span>{localTime(item.created_at)} · <b>{receiptStatus[item.status]}</b><br />{title}</span>
            <span>{chosen && busy ? "核对中…" : "核对用量"}</span>
          </button>
          {chosen && detail}
        </div>;
      })}
    </div>}
  </div>;
}
