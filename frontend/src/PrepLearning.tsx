import { useEffect, useState } from "react";
import { useAgentMode, useOnlyLocal } from "./AgentMode";
import { errorMessage } from "./api";
import { AutoLearning } from "./AutoLearning";
import { localTime } from "./Drawer";
import type { PrepActions } from "./Prep";
import { Fragments, memoryLabels } from "./PrepMemory";
import { prep, type LearningEvidence, type LearningInsight, type LearningMode, type LearningPreview,
  type LearningResult, type LearningState, type LearningTask, type Project, type Question, type RetireInsight } from "./prepApi";
import "./PrepLearning.css";

export type LearningProposal = {
  learning: LearningTask;
  range: LearningPreview;
  complete: (project: Project, result?: LearningResult) => void;
};
export type LearningActions = {
  preview: (task: LearningTask, complete: LearningProposal["complete"]) => void;
  retire: (change: RetireInsight) => void;
};
type Context = { question: Question; locate: (turnId: string) => void };
const levelNames = { topic: "本题要点", pattern: "可能的规律", profile: "对我的理解" };
const tasks = {
  organize: {name:"整理新发言", purpose:"从本题发言中摘取经验，按你的更正更新记忆。原讨论保留。"},
  reflect: {name:"归纳新经验", purpose:"根据有效经验新增、修订或撤回助手归纳，保留每条归纳的原话依据。"},
  practice: {name:"用经验练这题", purpose:"只参考下列归纳和原话，不含未整理的新发言。本次不更新记忆。"},
};
const defaultGoal = "请根据本题经验给我一道具体追问。";

export function LearningConsent({ proposal, busy, revoking, cancel, send }: {
  proposal: LearningProposal; busy: boolean; revoking: boolean; cancel: () => void; send: () => void;
}) {
  const { learning, range } = proposal;
  const task = tasks[learning.mode];
  return <>
    <h2 id="prep-consent-title">{task.name}</h2>
    <div className="prep-consent-body">
      <p>{task.purpose}</p>
      {range.sources.map((source, i) => <div key={i} className="prep-source">
        <b>{source.kind}</b>
        <div className="prep-quote">{source.text}</div>
      </div>)}
    </div>
    <div className="prep-permission">
      <strong>{range.model} · {range.host}</strong>
      <p>本次最多调用 {range.max_calls} 次，输入 {range.characters} 字符，最多输出 {range.max_tokens} tokens。实际费用按平台计费。</p>
      {busy && <p>撤回后停止后续使用，已发出的请求仍可能计费。</p>}
    </div>
    <div className="prep-buttons">
      <button autoFocus disabled={revoking} onClick={cancel}>
        {revoking ? "正在撤回…" : busy ? "撤回本次授权" : "取消发送"}
      </button>
      <button className="primary" disabled={busy || revoking} onClick={send}>
        {busy ? "正在等待回复…" : "确认发送"}
      </button>
    </div>
  </>;
}

function Evidence({ items, label, question, locate }: Context & {items:LearningEvidence[]; label:string}) {
  if (!items.length) return null;
  return <details>
    <summary>{label} · {items.length} 条</summary>
    {items.map((item, i) => <div key={i} className="prep-citation">
      <b>{memoryLabels[item.kind]} · 我的原话</b> · {localTime(item.at)}
      <div>{item.text}</div>
      {question.turns.some(t => t.id === item.turn_id && t.role === "user") &&
        <button className="quiet" onClick={() => locate(item.turn_id)}>回到原话</button>}
    </div>)}
  </details>;
}

function Insight({ item, question, locate, retire }: Context & Pick<LearningActions,"retire"> & {item:LearningInsight}) {
  function change(action: RetireInsight["action"]) {
    if (action === "delete" && !window.confirm("删除这条助手归纳？删除后无法恢复，原始发言和经验片段保留。")) return;
    retire({question_id:question.id, id:item.id, insight_revision:item.revision, action});
  }
  return <article className="prep-memory">
    <div><b>助手归纳 · {levelNames[item.level]}</b><br/>{item.text}</div>
    <Evidence items={item.evidence} label="查看依据" question={question} locate={locate}/>
    <div className="prep-buttons">
      <button className="quiet" onClick={() => change("disable")}>停用归纳</button>
      <button className="quiet" onClick={() => change("delete")}>删除归纳</button>
    </div>
  </article>;
}

export function PrepLearning({ project, question, edit, locate, preview, retire, reload }: Context & LearningActions & {
  project: Project; edit: PrepActions["edit"]; reload: () => void;
}) {
  const mode = useAgentMode();
  const onlyLocal = useOnlyLocal();
  const [open, setOpen] = useState(false);
  const [goal, setGoal] = useState("");
  const [attempt, retry] = useState(0);
  const [loaded, setLoaded] = useState<{project:Project; data?:LearningState; error?:string}>();
  const [outcome, setOutcome] = useState<{project:Project; result:LearningResult}>();
  // 手动纠正、删除或重读后，旧归纳和上次练习的依据都不再展示。
  const state = loaded?.project === project ? loaded : undefined;
  const result = outcome?.project === project ? outcome.result : undefined;
  const data = state?.data;
  useEffect(() => {
    setLoaded(undefined);
    if (!open) return;
    const controller = new AbortController();
    void prep.learning(project, question.id, controller.signal).then(data => {
      if (!controller.signal.aborted) setLoaded({project, data});
    }).catch(cause => {
      if (!controller.signal.aborted) setLoaded({project, error:errorMessage(cause, "暂时无法读取本题经验。")});
    });
    return () => controller.abort();
  }, [open, project, question.id, attempt]);

  function prepare(mode: LearningMode) {
    const task: LearningTask = {question_id:question.id, mode};
    if (mode === "practice") task.goal = goal.trim() || defaultGoal;
    preview(task, (saved, response) => {
      setOutcome(response && {project:saved, result:response});
      if (mode === "practice" && response) setGoal("");
    });
  }
  return <details className="prep-experiences prep-learning" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>本题经验</summary>
    {open && (mode === "auto" || mode === "custom") && <AutoLearning project={project} questionId={question.id} onReload={reload} />}
    {result && <div className="learning-result" role="status">
      <p>{result.message}</p>
      <Evidence items={result.evidence} label="本次采用的依据" question={question} locate={locate}/>
    </div>}
    {state?.error ? <p role="alert">{state.error} <button className="quiet" onClick={() => retry(n => n+1)}>重新读取</button></p> :
      !data ? <p role="status">正在读取…</p> : <>
        {!onlyLocal && (data.pending > 0 || data.changed > 0) && <div className="learning-actions">
          {data.pending > 0 && <button onClick={() => prepare("organize")}>整理新发言 · {data.pending} 条</button>}
          {data.changed > 0 && <button onClick={() => prepare("reflect")}>归纳新经验 · {data.changed} 条</button>}
        </div>}
        {!onlyLocal && !!data.insights.length && data.pending > 0 && <p className="hint">练习只用已有归纳。新发言涉及更正时，请先整理或直接修改原经验。</p>}
        {!onlyLocal && !!data.insights.length && <div className="learning-actions">
          <input aria-label="本次练习目标（选填）" maxLength={500} placeholder="练习目标（选填），如换个条件追问我"
            value={goal} onChange={e => setGoal(e.target.value)}/>
          <button onClick={() => prepare("practice")}>用经验练这题</button>
        </div>}
        {data.insights.map(item => <Insight key={item.id} item={item} question={question} locate={locate} retire={retire}/>)}
        {onlyLocal && !data.insights.length && !question.fragments?.length && <p className="hint">还没有本题经验。</p>}
        {!onlyLocal && !data.insights.length && !data.pending && !data.changed && <p className="hint">
          在下面聊这道题，有新发言后可以回来整理。
        </p>}
      </>}
    <Fragments question={question} edit={edit}/>
  </details>;
}
