import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { useAgentMode, useOnlyLocal } from "./AgentMode";
import { errorMessage } from "./api";
import { localTime } from "./Drawer";
import type { PrepActions, Proposal } from "./Prep";
import { Adoption, ReviewChoices, type ReviewLibrary } from "./PrepMemory";
import { isPracticeQuestion } from "./prepPrompts";
import { sourceLabel, SourceText } from "./PrepProject";
import { ReadingText } from "./ReadingText";
import { automatic, PrepReference } from "./PrepReference";
import type { ReferenceChoice } from "./prepApi";
import { Keep } from "./PrepQuestion";
import { prep, type Action, type Preview, type Project, type Question, type ReviewInsight } from "./prepApi";
import { Companion, Icon } from "./ui";
import { FeedbackLinks } from "./Feedback";
import "./EntryChat.css";

type Props = PrepActions & {
  project: Project;
  choice: ReferenceChoice;
  choose: (choice:ReferenceChoice)=>void;
  question?: Question;
  reviewLibrary: ReviewLibrary;
  busy: boolean;
  dirty: boolean;
  prior: boolean;
  send: (item: Proposal) => void;
  initialMessage?: string;
  otherMessage?: string;
  recentLink?: {id:string; partial:boolean};
  dismissLink: () => void;
  focusTurn?: {id:string};
  seed?: {text:string};
  remember: (text:string) => void;
  delivered: () => void;
};

function Messages({ project, question, edit, focusTurn }: Props) {
  const onlyLocal = useOnlyLocal();
  const ref = useRef<HTMLDivElement>(null);
  const messages = question
    ? [...project.interview,...question.turns].sort((a,b)=>(a.ordinal??0)-(b.ordinal??0))
    : project.interview;
  const inQuestion = new Set(question?.turns.map(t=>t.id));
  const latestReply = messages.filter(t => t.role === "assistant").at(-1);
  const result = project.memory_result;
  useEffect(() => {
    const log = ref.current;
    if (!log) return;
    const match = focusTurn && Array.from(log.querySelectorAll<HTMLElement>("[data-turn]")).find(t=>t.dataset.turn===focusTurn.id);
    if (match) {
      match.scrollIntoView({block:"center"});
      match.focus({preventScroll:true});
    } else log.scrollTop = log.scrollHeight;
  }, [messages.length, focusTurn]);
  return <>
    {!messages.length && <div className="entry-chat-empty">
      <Companion className="intro-companion" size={82}/>
      <h3>{onlyLocal ? "备面笔记" : question ? "先说说你的思路" :
        isPracticeQuestion(project.name) ? "从这道题开始吧" :
        project.sources.some(s=>s.kind!=="topic" && !s.link_only && !s.unavailable) ?
          "想先聊哪一部分？" : "说说你想准备的场景，或贴一段材料。"}</h3>
    </div>}
    {messages.length > 0 && <div className="prep-thread entry-thread" role="log"
      aria-label={question ? "本题讨论" : "整体讨论"} ref={ref} tabIndex={0}>
      {messages.map((t,index) => {
        const memory = t.used_memory && question?.memories.find(m => m.id === t.used_memory);
        const previous = messages[index-1];
        const stamp = localTime(t.created_at);
        const day = new Date(t.created_at).toLocaleDateString();
        const newDay = day !== (previous ? new Date(previous.created_at) : new Date()).toLocaleDateString();
        const switchTopic = previous && inQuestion.has(t.id)!==inQuestion.has(previous.id);
        const divider = [newDay && day, switchTopic && (inQuestion.has(t.id) ? "开始练这道题" : "继续整体讨论")].filter(Boolean).join(" · ");
        return <Fragment key={t.id}>
        {divider && <div className="entry-divider">{divider}</div>}
        <article data-turn={t.id} tabIndex={-1} className={"prep-message " + t.role}>
          <div className="prep-speaker" title={stamp}>
            {t.role==="assistant" && <Companion className="message-companion"/>}
            <b>{t.role === "assistant" ? "InterviewGo" : t.style === "correction" ? "我的更正" :
              t.style === "try" ? "我的试答" : "我"}</b>
            <time dateTime={t.created_at}>{new Date(t.created_at).toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit"})}</time>
            {t === latestReply && <FeedbackLinks agent />}
          </div>
          {t.role==="assistant" && t.source_unavailable &&
            <div className="entry-old-source">当时参考的资料有变动</div>}
          <div className="prep-message-text">{t.role === "assistant" ? <ReadingText text={t.text} enumerate /> : t.text}</div>
          {question && inQuestion.has(t.id) && t.role === "user" && <Keep question={question} turn={t} edit={edit} />}
          {question && inQuestion.has(t.id) && t.role === "assistant" && <Adoption turn={t} question={question} />}
          {memory && <details>
            <summary>这次追问沿用的经验{!memory.active && "（已停用）"}</summary>
            <div className="prep-quote">{memory.text}</div>
          </details>}
        </article></Fragment>;
      })}
    </div>}
    {result && !!(result.added || result.changed || result.status !== "saved") && <p className="prep-result" role="status">
      {result.status === "no_change" ? "没有变更记忆，原话还在输入框里。" :
        result.status === "already_applied" ? "本次操作此前已生效，未重复发送。" :
          `本题已保留 ${result.added} 条新片段，更新 ${result.changed} 条旧记忆。`}
    </p>}
  </>;
}

// 本地预览只签当前文本、条目版本与模型。过期响应及用过的授权不能交给下一次发送。
function useLocalPreview(project: Project, message: string, choice:ReferenceChoice, question_id?: string, previous_answer_id?:string) {
  const mode = useAgentMode();
  const [attempt, setAttempt] = useState(0);
  // 删掉又输入相同的文字，或勾选经验后取消，都必须等待新范围。
  const scope = useMemo(()=>({project,message,choice,question_id,previous_answer_id,attempt,mode}),
    [project,message,choice,question_id,previous_answer_id,attempt,mode]);
  const [check, setCheck] = useState<{scope:typeof scope; range?:Preview; error?:string; consumed?:boolean}>();
  useEffect(() => {
    const {project, message, choice, question_id, previous_answer_id} = scope;
    if (!message) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const range = await prep.preview(project, { mode: "prep_chat", question_id, message, previous_answer_id, ...choice }, controller.signal);
        if (!controller.signal.aborted) setCheck({ scope, range });
      } catch (cause) {
        if (!controller.signal.aborted) setCheck({ scope,
          error: errorMessage(cause, "暂时无法核对本次内容，没有发送。") });
      }
    }, 180);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [scope]);
  const current = check?.scope === scope ? check : undefined;
  return {
    range: current?.range, error: current?.error, consumed: current?.consumed,
    refresh: () => { setCheck(undefined); setAttempt(n => n + 1); },
    consume: () => setCheck({scope, consumed:true}),
  };
}

export function PriorUnderstanding({range}:{range:Preview}) {
  return range.understanding && <details>
    <summary>之前的理解与建议{range.understanding.resolved?.length ? " · 含已解决的追问" : ""}</summary>
    {range.understanding.facts.map((item,i)=><p key={i}>{item.corrected && <b>本人更正 · </b>}{item.text}</p>)}
    {range.understanding.suggestions.map((item,i)=><p key={i}>{item.text} · {item.reason} {item.next}</p>)}
    {range.understanding.resolved?.map((item,i)=><p key={i}><b>已解决 · </b>{item.text} · {item.reason} {item.next}</p>)}
  </details>;
}

function Scope({ range, prior, project }: { range: Preview; prior: boolean; project: Project }) {
  return <details className="entry-scope">
    <summary>
      查看发送内容
      {range.max_tokens > 4096 && ` · 最多输出 ${range.max_tokens} tokens，可能计费`}
      {prior && "（查找讨论已用 1 次）"}
    </summary>
    <p>{range.host} / {range.model} · 调用 1 次，可能计费</p>
    <p>约 {range.characters} 字符 · 最多输出 {range.max_tokens} tokens{range.timeout_seconds && ` · 最长 ${range.timeout_seconds} 秒`}</p>
    <p>{range.category} · {range.name}{range.question && " · " + range.question}</p>
    {range.previous_answer && <details className="prep-source">
      <summary>这道题已确认的回答 · 仅供对照</summary>
      <div className="prep-quote">{range.previous_answer}</div>
    </details>}
    <p>助手可结合这次对话更新左侧的理解和练习建议。</p>
    <PriorUnderstanding range={range}/>
    {!!range.questions?.length && <details><summary>已有题目 · {range.questions.length}</summary>
      {range.questions.map((q, i) => <p key={i}>{q}</p>)}
    </details>}
    {range.sources.map(s => <SourceText key={s.id} source={s} project={project} />)}
  </details>;
}

export function EntryChat(props: Props) {
  const { project, question: q, initialMessage, preview, send, busy, dirty, prior, choice, choose } = props;
  const onlyLocal = useOnlyLocal();
  const [input, setInput] = useState(initialMessage ?? "");
  const composer = useRef<HTMLTextAreaElement>(null);
  useEffect(()=>{
    if (!props.seed) return;
    setInput(props.seed.text);
    props.remember(props.seed.text);
    composer.current?.focus();
  },[props.seed]);
  const [experience, setExperience] = useState(false);
  const [personalize, setPersonalize] = useState(false);
  const [infer, setInfer] = useState(false);
  const [manual, setManual] = useState<string>();
  const [selection, setSelection] = useState<{ question: Question; items: ReviewInsight[] }>();
  const selected = q && selection?.question === q ? selection.items : undefined;
  const manualNote = q?.memories.find(m => m.active);
  const manualActive = !!manualNote && manualNote.id === manual;
  const message = input.trim();
  const custom = choice.source_ids !== undefined || !!choice.added_reference_id;
  const [needsRead, waitForRead] = useState<Project>();
  const blocked = needsRead === project;
  const extended = !custom && !!q && (experience || manualActive || !!selected?.length);
  const reviewCount = selected?.length ?? 0;
  const discussion = !extended ? undefined : [
    reviewCount ? "面试复盘 "+reviewCount+" 条" : "",
    experience ? "本题记忆分析与讨论" : manualActive ? "按手写卡点追问" : "仅供本题讨论",
    experience ? "最多调用 2 次" : "调用 1 次",
  ].filter(Boolean).join(" · ");
  const [carry, setCarry] = useState<string>();
  const answer = !extended && (choice.source_ids===undefined || choice.include_context) &&
    project.sources.some(s=>s.kind==="resume_excerpt") ? q?.answers[0] : undefined;
  const previous = answer?.id===carry ? carry : undefined;
  useEffect(()=>{ setCarry(undefined); },[choice]);
  const explicit = choice.added_reference_id ? [choice.added_reference_id] : choice.source_ids;
  const stale = explicit?.some(id=>!project.sources.some(s=>s.id===id && !s.unavailable));
  const check = useLocalPreview(project, onlyLocal || extended || dirty || stale || blocked ? "" : message, choice, q?.id, previous);
  const linked = props.recentLink && !custom && !extended && !previous && !dirty && !blocked
    ? project.sources.find(s=>s.id===props.recentLink?.id && !s.unavailable && !s.link_only &&
        !check.range?.sources.some(sent=>sent.id===s.id)) : undefined;
  const allowed = check.range && !check.range.over_limit && !check.range.needs_selection;
  const ready = !dirty && !busy && !blocked && !!message && (extended ? message.length <= 3000 : !!allowed);
  const options = useRef<HTMLDetailsElement>(null);

  function clearExtras() {
    setCarry(undefined);
    setExperience(false);
    setPersonalize(false);
    setInfer(false);
    setManual(undefined);
    setSelection(undefined);
    if (options.current) options.current.open = false;
  }
  // 只用某份材料时不叠加之前的经验授权，恢复自动也不能恢复授权。
  useEffect(()=>{ if (custom) clearExtras(); },[custom]);

  function clear() {
    setInput("");
    props.remember("");
    choose(automatic);
    clearExtras();
  }

  function delivered() {
    props.delivered();
    clear();
  }

  function submit(memoryOnly = false) {
    if (!ready) return;
    if (q && extended) {
      const action: Action = manualActive
        ? {mode:"prep_discuss", question_id:q.id, message, style:"followup", use_memory:true}
        : {mode:"prep_discuss", question_id:q.id, message, style:"together", with_experience:experience,
          memory_only:memoryOnly, personalize:!memoryOnly && personalize, allow_hypothesis:!memoryOnly && infer};
      preview(action, delivered, !memoryOnly && selected?.length ?
        {items:selected, reset:()=>setSelection(undefined)} : undefined);
    } else if (check.range) {
      check.consume();
      const range = check.range;
      send({action:{mode:"prep_chat", question_id:q?.id, previous_answer_id:previous, message,...choice}, range, after:delivered,
        blocked: () => {
          waitForRead(project);
          // 自动点名的材料失效时也锁定原选择，重新读取不能回落到其他材料。
          if (!custom) {
            const ids = range.sources.filter(s=>s.kind==="reference").map(s=>s.id);
            if (ids.length) choose({source_ids:ids,include_context:false});
          }
        }});
    }
  }

  if (onlyLocal) return <section className="entry-chat" aria-label="本机备面笔记">
    <Messages {...props} />
    <div className="entry-compose">
      <div className="entry-input">
        <textarea ref={composer} rows={2} aria-label="补充条目资料" value={input} maxLength={8000} disabled={busy}
          placeholder={`给「${project.name}」补充资料…`}
          onChange={e=>{setInput(e.target.value);props.remember(e.target.value);}}/>
        <button type="button" className="primary" disabled={busy || dirty || !message} onClick={async()=>{
          if (await props.edit({op:"supplement", kind:"supplement", text:message})) clear();
        }}>保存为条目补充</button>
      </div>
    </div>
  </section>;

  return <section className="entry-chat" aria-label="和助手聊聊">
    <Messages {...props} />
    <div className="entry-compose">
      {linked && <div className="entry-linked">
        <span>刚关联</span>
        <strong title={sourceLabel(linked)}>{sourceLabel(linked)}</strong>
        <button type="button" className="quiet" onClick={()=>{
          // 关联记录的正文就是本人核对的范围。按编号取用，不回读整份文件。
          choose({added_reference_id:linked.id});
          props.dismissLink();
          composer.current?.focus();
        }}>{props.recentLink?.partial ? "带上选段" : "带上这份"}</button>
        <button type="button" className="quiet" onClick={props.dismissLink} aria-label="收起刚关联的资料">
          <Icon name="close" size={15}/>
        </button>
      </div>}
      {props.otherMessage && <details className="entry-handoff">
        <summary>保留了未发送的文字，查看这次带来的提问</summary>
        <p>{props.otherMessage}</p>
      </details>}
      <div className="entry-input">
        <textarea ref={composer} aria-label="本次消息" rows={2} value={input} maxLength={8000}
          placeholder={q ? "直接试答、追问，或让我整理这道题的回答…" :
            project.interview.length ? "接着聊，或告诉我你现在想练什么…" : "帮我看看，面试官最可能追问哪一点？"}
          onChange={e => {setInput(e.target.value);props.remember(e.target.value);}}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
              e.preventDefault();
              if (ready) submit();
            }
          }} />
        <div className="entry-input-actions">
          {!!input && <button type="button" className="quiet" aria-label="清空本次消息"
            onClick={()=>{clear();composer.current?.focus();}}>清空</button>}
          <button type="button" className="primary" disabled={!ready} onClick={() => submit()}>
            {extended ? "核对并发送" : "发送"}<Icon name="send" size={16} />
          </button>
        </div>
      </div>
      <div className="entry-controls">
      {!blocked && <PrepReference project={project} value={choice} change={choose} range={check.range}
        discussion={discussion} reviewSource={selected?.[0]?.label}/>}
      {!blocked && !custom && !manualActive && !previous && <ReviewChoices
        library={props.reviewLibrary} question={q?.text ?? project.name} selected={selected}
        change={items=>setSelection(q && items?.length ? {question:q,items} : undefined)}
        remaining={(extended ? 3000 : 8000) - input.length - (input ? 2 : 0)}
        quote={text=>{
          const next = input ? input + "\n\n" + text : text;
          setInput(next);
          props.remember(next);
          composer.current?.focus();
        }} />}
      {answer && !blocked && !stale && (previous || !check.range || check.range.question) &&
        <button className="quiet" type="button" aria-pressed={!!previous} onClick={()=>setCarry(previous ? undefined : answer.id)}>
          {previous ? "移除本次回答对照" : "带上已确认的回答"}
        </button>}
      {busy || blocked ? null :
        dirty ? <p>先核对草稿的修改，再继续发送。</p> :
        extended ? message.length>3000 ? <p>结合经验时请将本次消息控制在 3000 字以内。</p> : null :
        check.range ? allowed ? <Scope range={check.range} prior={prior} project={project}/> : null :
        check.error || check.consumed ? <p role={check.error ? "alert" : undefined}>{check.error} <button className="quiet" onClick={check.refresh}>重新核对范围</button></p> :
        message && !stale ? <span role="status" className="entry-checking">正在核对发送内容…</span> : null}
      </div>
    </div>
    {q && !custom && <details className="prep-options entry-more" ref={options}>
      <summary>本题记忆{experience || manualActive ? " · 已选" : ""}</summary>
      {!!q.turns.length && !q.draft && !extended && !message && <button type="button" className="quiet"
        disabled={dirty} onClick={() => preview({mode:"prep_answer", question_id:q.id, materials_only:true})}>
        只用材料起草这题的回答
      </button>}
      {q.fragments !== undefined && <>
        <label><input type="checkbox" checked={experience}
          onChange={e => { setExperience(e.target.checked); setManual(undefined);
            setPersonalize(false); setInfer(false); }} />
          结合本题原话分析和更新记忆</label>
        {experience && <>
          <label><input type="checkbox" checked={personalize} onChange={e => setPersonalize(e.target.checked)} />
            按我的习惯调整练法</label>
          {(!q.hypothesis || q.hypothesis.status === "active") && <label>
            <input type="checkbox" checked={infer} onChange={e => setInfer(e.target.checked)} />
            允许从多条发言归纳一项待核实的推测</label>}
          {!reviewCount && !!q.fragments?.some(f => f.active) && <button type="button" className="quiet"
            disabled={!ready} onClick={() => submit(true)}>只更新记忆</button>}
        </>}
      </>}
      {manualNote && <label><input type="checkbox" checked={manualActive} disabled={!!reviewCount} onChange={e => {
        setManual(e.target.checked ? manualNote.id : undefined);
        setExperience(false); setSelection(undefined); setPersonalize(false); setInfer(false);
      }} />按手写卡点追问 · {manualNote.text}</label>}
    </details>}
  </section>;
}
