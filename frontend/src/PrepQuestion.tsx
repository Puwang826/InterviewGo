import { useEffect, useId, useRef, useState } from "react";
import { localTime } from "./Drawer";
import type { PrepActions } from "./Prep";
import { EvidenceList } from "./PrepProject";
import { Inference } from "./PrepMemory";
import type { Answer, Memory, Project, Question, Turn } from "./prepApi";
import { Icon } from "./ui";
import "./PrepTopics.css";

type Active = { question: Question; edit: PrepActions["edit"] };
type DraftGuard = { onDirty: (dirty: boolean) => void };
const depths = { overview: "了解即可", explain: "需要掌握", deep: "重点深挖" };

function Basis({ project, question: q, showDepth }: { project: Project; question: Question; showDepth?: boolean }) {
  if (q.kind === "custom") return null;
  return <details>
    <summary>为什么会问{showDepth && q.depth && ` · ${depths[q.depth]}`}</summary>
    <div className="prep-criteria">
      <b>提问依据</b><div>{q.reason}</div>
      <b>要讲清什么</b><div>{q.criteria}</div>
      <EvidenceList project={project} evidence={q.evidence} />
    </div>
  </details>;
}

export function useAnswerEdit() {
  const [value,set] = useState<{id:string;text:string;original:string}>();
  // 两处「我的回答」和历史版本共享成功提示。重复复制同一版也从这次成功起计时。
  const [copied,markCopied] = useState<{at:string}>();
  useEffect(()=>{
    if (!copied) return;
    const timer = window.setTimeout(()=>markCopied(last=>last===copied ? undefined : last),3000);
    return ()=>window.clearTimeout(timer);
  },[copied]);
  return {value,set,dirty:!!value && value.text!==value.original,copied,markCopied};
}

type AnswerEditor = {editor:ReturnType<typeof useAnswerEdit>};

function Version({ answer, project, controls, editor }: AnswerEditor & {
  answer:Answer; project:Project; controls?:Active;
}) {
  const location = useId();
  const [failed,setFailed] = useState(false);
  const changing = controls && editor.value?.id === answer.id ? editor.value : undefined;
  const quotes = answer.draft_evidence ?? answer.evidence;
  async function copy() {
    try {
      await navigator.clipboard.writeText(answer.text);
      setFailed(false);
      editor.markCopied({at:location});
    } catch {
      setFailed(true);
    }
  }
  return <div className="prep-version-text">
    <header className="answer-tools">
      <small>{answer.edited && "本人修改 · "}{localTime(answer.created_at)}</small>
      {!changing && <>
        {controls && <button className="quiet" type="button" disabled={!!editor.value} onClick={()=>{
          editor.set({id:answer.id,text:answer.text,original:answer.text});
        }}>编辑</button>}
        <button className="quiet" type="button" onClick={copy}>复制全文</button>
      </>}
    </header>
    {failed ? <small role="alert" className="prep-warning">无法访问剪贴板，可选中原文手动复制。</small>
      : !changing && editor.copied?.at===location && <small role="status">已复制全文</small>}
    {changing && controls ? <section className="answer-change">
      <textarea aria-label="编辑我的回答" autoFocus value={changing.text} rows={6} maxLength={8000}
        onChange={e=>editor.set({...changing,text:e.target.value})}/>
      <p className="hint">替换后仍可查看旧版。只更新这道题的回答。</p>
      <footer className="prep-buttons">
        <button type="button" className="quiet" onClick={()=>editor.set(undefined)}>取消</button>
        <button type="button" className="primary" disabled={!changing.text.trim() || changing.text.trim()===answer.text}
          onClick={async()=>{
            if (await controls.edit({op:"revise_answer",question_id:controls.question.id,
              answer_id:answer.id,text:changing.text.trim()})) editor.set(undefined);
          }}>确认替换回答</button>
      </footer>
    </section> : <div className="answer-content">{answer.text}</div>}
    {!!quotes.length && <details>
      <summary>起草时的引文</summary>
      {(answer.edited || changing) && <p className="hint">引文对应起草时的内容，手动修改的部分未经核验。</p>}
      <EvidenceList evidence={quotes} project={project} />
    </details>}
  </div>;
}

function Saved({ project, question, edit, editor }: Active & AnswerEditor & { project: Project }) {
  const [current, ...history] = question.answers;
  if (!current) return null;
  return <details className="prep-saved">
    <summary>我的回答</summary>
    <Version key={current.id} answer={current} project={project} controls={{question,edit}} editor={editor} />
    {!!history.length && <details>
      <summary>历史版本 · {history.length}</summary>
      {history.map(a => <Version key={a.id} answer={a} project={project} editor={editor} />)}
    </details>}
  </details>;
}

const compactLimit = 3;

function recentTime(q: Question) {
  return Math.max(...[q.turns.at(-1), q.draft, q.answers[0]].map(item =>
    item ? Date.parse(item.created_at) || 0 : 0));
}

// 收拢时给当前练习、还没核对的草稿和已整理的回答留位置。展开后保留原题顺序。
function priorityQuestions(questions: Question[], current?: string) {
  const recent = [...questions].sort((a, b) => recentTime(b) - recentTime(a));
  const selected: Question[] = [];
  function include(matches: (q: Question) => boolean) {
    if (selected.some(matches)) return;
    const item = recent.find(matches);
    if (item) selected.push(item);
  }
  include(q => q.id === current);
  include(q => !!q.draft);
  include(q => q.answers.length > 0);
  return [...selected, ...recent.filter(q => !selected.includes(q))].slice(0, compactLimit);
}

const filters = {
  all: { name: "全部进度", matches: () => true },
  new: { name: "还没练", matches: (q: Question) => !q.turns.length && !q.draft && !q.answers.length },
  discussed: { name: "已讨论", matches: (q: Question) => !!q.turns.length },
  draft: { name: "草稿待核对", matches: (q: Question) => !!q.draft },
  saved: { name: "有我的回答", matches: (q: Question) => !!q.answers.length },
};

export function Topics({ project, edit, current, editor }: AnswerEditor & { project: Project; edit: PrepActions["edit"]; current?: string }) {
  const questions = project.questions;
  const root = useRef<HTMLElement>(null);
  const [all, setAll] = useState(false);
  const [query, search] = useState("");
  const [filter, setFilter] = useState<keyof typeof filters>("all");
  const [openDraft, setOpenDraft] = useState<string>();
  useEffect(() => {
    if (!openDraft) return;
    const draft = root.current?.closest(".prep")?.querySelector<HTMLDetailsElement>(".prep-topic-draft");
    if (draft?.dataset.draft === openDraft) {
      draft.open = true;
      draft.querySelector("summary")?.focus({preventScroll: true});
      draft.scrollIntoView({block: "nearest"});
    }
    setOpenDraft(undefined);
  }, [current, openDraft]);
  if (!questions.length) return null;
  const many = questions.length > compactLimit;
  const saved = questions.filter(filters.saved.matches).length;
  const discussed = questions.filter(filters.discussed.matches).length;
  const keyword = query.trim().toLowerCase();
  const list = !many ? questions : !all ? priorityQuestions(questions, current) : questions.filter(q =>
    filters[filter].matches(q) && (!keyword ||
      [q.text, q.topic, q.draft?.text, ...q.answers.map(a => a.text)].some(s => s?.toLowerCase().includes(keyword))));
  function resetFilters() {
    search("");
    setFilter("all");
  }
  return <section className="prep-topics" aria-label="问题与回答" ref={root} data-compact={many && !all || undefined}>
    <div className="pi-section-title">
      <h2>问题与回答 <small>{questions.length}</small></h2>
      {many && all ? <button className="quiet topic-collapse" aria-expanded="true"
        onClick={() => { setAll(false); resetFilters(); }}>收起问题<Icon name="chevron" size={14}/></button>
        : <span>{discussed} 题聊过 · {saved} 题已整理</span>}
    </div>
    {many && all && <div className="prep-topic-tools">
      <input type="search" value={query} aria-label="查找问题、草稿或回答" placeholder="查找问题、草稿或回答"
        onChange={e => search(e.target.value)}/>
      <select aria-label="按进度筛选" value={filter} onChange={e => setFilter(e.target.value as keyof typeof filters)}>
        {Object.entries(filters).map(([key, item]) => <option key={key} value={key}>
          {item.name} · {questions.filter(item.matches).length}
        </option>)}
      </select>
    </div>}
    {list.map(q => <article key={q.id} className="prep-topic" data-current={q.id===current || undefined}>
      <button type="button" className="prep-topic-pick" title={q.text} aria-current={q.id === current || undefined}
        onClick={() => {
          if (q.id === current) {
            root.current?.closest(".prep")?.querySelector<HTMLTextAreaElement>(".entry-input textarea")?.focus();
          } else void edit({op:"select",question_id:q.id});
        }}>
        <span>{q.text}</span>
        <span>{q.id === current ? "正在练" : q.turns.length || q.answers.length || q.draft ? "续练" : "练这题"}</span>
      </button>
      <div className="prep-topic-links">
        {q.turns.length > 0 ? <span className="practiced">已讨论</span> : !q.draft && !q.answers.length && <span>还没练</span>}
        {q.draft && <button type="button" className="quiet" onClick={async () => {
          if (q.id === current || await edit({op:"select",question_id:q.id})) setOpenDraft(q.draft?.id);
        }}>核对草稿</button>}
        <Saved question={q} edit={edit} editor={editor} project={project} />
        <Basis project={project} question={q} showDepth />
      </div>
    </article>)}
    {!list.length && <p className="hint">没有符合条件的题。<button className="quiet" onClick={resetFilters}>清除筛选</button></p>}
    {many && !all && <button className="quiet pi-expand" aria-expanded="false" onClick={() => setAll(true)}>
      查看全部 {questions.length} 题 <Icon name="chevron" size={14}/>
    </button>}
  </section>;
}

function Draft({ project, question, draft, edit, onDirty }: Active & DraftGuard & { project: Project; draft: Answer }) {
  const [text, setText] = useState(draft.text);
  const [discard, setDiscard] = useState(false);
  // 重新核对只覆盖眼前这份草稿及本次修订。更新记录时仍保留本人正在改的文字。
  const [checked, setChecked] = useState<{ id: string; revision: number }>();
  const reviewed = checked?.id === draft.id && checked.revision === project.revision;
  const ready = !!text.trim() && (!draft.needs_review || reviewed);
  const previous = question.answers[0];
  useEffect(() => () => onDirty(false), [onDirty]);
  return <section className="prep-paper prep-stack prep-draft">
    {previous && <div>
      <b>已保存的回答</b>
      <div className="prep-quote">{previous.text}</div>
      <p className="hint">确认替换后仍可查看历史版本。</p>
    </div>}
    <label>回答草稿
      <textarea rows={7} maxLength={8000} value={text} onChange={e => {
        setText(e.target.value);
        setChecked(undefined);
        onDirty(e.target.value !== draft.text);
      }} />
    </label>
    <details>
      <summary>核对起草依据</summary>
      <EvidenceList evidence={draft.evidence} project={project} />
    </details>
    {draft.needs_review && <div className="prep-options">
      <p role="alert" className="prep-warning">起草依据已更正、停用或无法核实，草稿未改，请重新核对。</p>
      <label>
        <input type="checkbox" checked={reviewed}
          onChange={e => setChecked(e.target.checked ? { id: draft.id, revision: project.revision } : undefined)} />
        我已重新核对这份草稿和起草依据
      </label>
    </div>}
    {discard ? <div className="prep-row">
      <p>只丢弃本次草稿，保留已保存的回答和原讨论。</p>
      <div className="prep-buttons">
        <button onClick={() => setDiscard(false)}>取消</button>
        <button onClick={() => edit({ op: "discard", question_id: question.id })}>确认丢弃</button>
      </div>
    </div> : <div className="prep-buttons">
      <button className="quiet" onClick={() => setDiscard(true)}>丢弃草稿</button>
      <button className="primary" disabled={!ready}
        onClick={() => ready && edit({ op: "confirm", question_id: question.id, text: text.trim(),
          reviewed_draft_id: draft.needs_review && reviewed ? draft.id : undefined })}>
        {previous ? "确认替换回答" : "保存为我的回答"}
      </button>
    </div>}
  </section>;
}

export function Keep({ question, turn, edit }: Active & { turn: Turn }) {
  const [text, setText] = useState<string>();
  if (question.blocked_turns?.includes(turn.id)) return null;
  if (question.memories.some(m => m.turn_id === turn.id && m.active)) return <small>已保留这条经验</small>;
  return text === undefined ? <button className="quiet" onClick={() => setText(turn.text)}>
    记下卡点或收获
  </button> : <div className="prep-keep">
    <label>卡点或收获
      <textarea autoFocus rows={3} maxLength={3000} value={text} onChange={e => setText(e.target.value)} />
    </label>
    <div className="prep-buttons">
      <button className="quiet" onClick={() => setText(undefined)}>取消</button>
      {text.length > 3000 && <span className="hint">请摘取要保留的部分，最多 3000 字。</span>}
      <button disabled={!text.trim() || text.length > 3000} onClick={async () => {
        if (await edit({ op: "memory", question_id: question.id, turn_id: turn.id, text: text.trim() })) {
          setText(undefined);
        }
      }}>保留这条经验</button>
    </div>
  </div>;
}

function MemoryEntry({ question, edit, memory }: Active & { memory: Memory }) {
  const source = question.turns.find(t => t.id === memory.turn_id);
  const [text, setText] = useState<string>();
  return <div className="prep-memory">
    <div>{memory.text}</div>
    {source && <details>
      <summary>查看出处</summary>
      <small>本题讨论 · {localTime(source.created_at)} · 我的原话</small>
      <div className="prep-quote">{source.text}</div>
    </details>}
    {memory.active && (text === undefined ? <div className="prep-buttons">
      <button className="quiet" onClick={() => setText(memory.text)}>纠正</button>
      <button className="quiet"
        onClick={() => edit({ op: "resolve", question_id: question.id, memory_id: memory.id })}>已解决，停用</button>
    </div> : <>
      <label>更正内容
        <textarea autoFocus rows={2} maxLength={3000} value={text} onChange={e => setText(e.target.value)} />
      </label>
      <div className="prep-buttons">
        <button className="quiet" onClick={() => setText(undefined)}>取消</button>
        <button disabled={!text.trim() || text.trim() === memory.text} onClick={() =>
          edit({ op: "correct", question_id: question.id, memory_id: memory.id, text: text.trim() })
        }>保存更正</button>
      </div>
    </>)}
  </div>;
}

function Experiences({ question, edit }: Active) {
  const active = question.memories.filter(m => m.active);
  const stopped = question.memories.filter(m => !m.active);
  if (!question.memories.length) return null;
  return <details className="prep-experiences">
    <summary>我记下的卡点和收获 · {active.length} 条可用</summary>
    {active.map(m => <MemoryEntry key={m.id} memory={m} question={question} edit={edit} />)}
    {!!stopped.length && <details>
      <summary>已停用的记录 · {stopped.length}</summary>
      {stopped.map(m => <MemoryEntry key={m.id} memory={m} question={question} edit={edit} />)}
    </details>}
  </details>;
}

export function QuestionDetails({ project, question: q, edit, onDirty, editor, children }:
  Active & DraftGuard & AnswerEditor & { project: Project; children: React.ReactNode }) {
  return <div className="prep-topic-details" key={q.id}>
    <div className="prep-topic-links">
      <Saved question={q} edit={edit} editor={editor} project={project} />
      <Basis project={project} question={q} showDepth />
    </div>
    {q.draft && <details key={q.draft.id} className="prep-topic-draft" data-draft={q.draft.id}>
      <summary>核对这题的草稿{q.draft.needs_review && " · 依据已变化"}</summary>
      <Draft project={project} question={q} edit={edit} draft={q.draft} onDirty={onDirty} />
    </details>}
    <Inference question={q} edit={edit} />
    {children}
    <Experiences question={q} edit={edit} />
  </div>;
}
