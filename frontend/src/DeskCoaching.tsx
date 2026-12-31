import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { errorMessage, request } from "./api";
import { Drawer, localTime } from "./Drawer";
import { Picker } from "./Picker";
import { memoryLabels } from "./PrepMemory";
import type { LearningPreview, LearningResult } from "./prepApi";
import { ReadingText } from "./ReadingText";
import "./DeskCoaching.css";

type Props = {
  goal: string; terms: string[]; onClose: () => void; onBusy: (busy:boolean) => void;
  openQuestion: (id:string, questionId:string) => void;
};
type Question = {project_id:string; name:string; revision:number; question_id:string; text:string};
type Session = {id:string; company:string; title:string; label:string; start:string; has_jd:boolean};
type Options = {questions:Question[]; sessions:Session[]};
type Action = {revision:number; question_id:string; goal:string; round_id:string|null; include_jd:boolean};
type Plan = {path:string; action:Action; range:LearningPreview & {pending:number; partial:boolean}};
type Answer = LearningResult & {session_quotes:string[]};
type Phase = "preview" | "run" | "revoke";

const sessionName = (s:Session, display=false) =>
  [s.company,s.title,s.label,display ? s.start.replace("T"," ") : s.start].filter(Boolean).join(" · ");
const revoke = ({path,range}:Plan) => request<{revoked:boolean}>(path + "/revoke", "POST",
  {token:range.token,request_id:range.request_id}).then(result => result.revoked === true, () => false);

function matches({action,range}:Plan, question:Question, session?:Session) {
  const [goal, original, ...other] = range.sources;
  const rounds = other.filter(s => s.kind === "目标面试");
  return range.token && range.request_id && range.model && range.host && range.max_calls === 2
    && range.max_tokens > 0 && range.max_tokens <= 2048 && range.characters > 0 && range.characters <= 48000
    && goal?.kind === "本次目标" && goal.text === action.goal
    && original?.kind === "原题" && original.text === question.text
    && (session ? rounds.length === 1 && rounds[0].text === sessionName(session) : !rounds.length)
    && other.filter(s => s.kind === "岗位描述").length === Number(action.include_jd);
}

function Scope({range}:Pick<Plan,"range">) {
  const [, , ...sources] = range.sources;
  return <>
    <p>记忆专员按目标和原题核对已有经验与归纳。备面专员只用目标、原题、选出的原话和你选的面试资料作答。</p>
    {(range.pending > 0 || range.partial) && <p className="coaching-warning">
      {range.pending > 0 && <>另有 {range.pending} 条发言待整理，未带入。</>}
      {range.partial && "只带入了部分经验。"}如有新的更正，请先回原题核对。
    </p>}
    <details className="coaching-evidence">
      <summary>查看要发送的经验和材料 · {sources.length} 条</summary>
      {sources.map((s,i) => <div key={i}><small>{s.kind}</small><p>{s.text}</p></div>)}
    </details>
    <div className="coaching-charge">
      <strong>{range.model} · {range.host}</strong>
      <p>协作另需最多 {range.max_calls} 次调用，合计输入不超过 {range.characters.toLocaleString()} 字符，
        每次最多输出 {range.max_tokens} tokens，按平台计费。</p>
    </div>
  </>;
}

function Reply({answer}:{answer:Answer}) {
  const count = answer.evidence.length + answer.session_quotes.length;
  return <>
    <div className="coaching-reply" role="status"><ReadingText text={answer.message} enumerate/></div>
    {count > 0 && <details className="coaching-evidence">
      <summary>这次用到的原话和面试资料 · {count} 条</summary>
      {answer.evidence.map((e,i) => <div key={i}>
        <small>{memoryLabels[e.kind]} · 我的原话 · {localTime(e.at)}</small>
        <p>{e.text}</p>
      </div>)}
      {answer.session_quotes.map((quote,i) => <div key={i}><small>面试资料引文</small><p>{quote}</p></div>)}
    </details>}
  </>;
}

export function DeskCoaching({goal, terms, onClose, onBusy, openQuestion}:Props) {
  const [options, setOptions] = useState<Options>();
  const [attempt, reload] = useState(0);
  const [error, setError] = useState("");
  const [questionId, selectQuestion] = useState("");
  const [roundId, selectRound] = useState("");
  const [jd, includeJd] = useState(false);
  const [phase, setPhase] = useState<Phase>();
  const [preview, setPreview] = useState<Plan>();
  const [finished, finish] = useState<{answer?:Answer}>();
  const grant = useRef<Plan | undefined>(undefined);
  const active = useRef<AbortController | undefined>(undefined);
  const report = useRef(onBusy);
  useLayoutEffect(() => { report.current = onBusy; }, [onBusy]);
  useLayoutEffect(() => () => {
    if (active.current) {
      active.current.abort();
      report.current(false);
    }
    if (grant.current) void revoke(grant.current);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void request<Options>("/prep/coaching/options", "GET", undefined, controller.signal).then(data => {
      if (!controller.signal.aborted) setOptions(data);
    }).catch(cause => {
      if (!controller.signal.aborted) setError(errorMessage(cause,"暂时无法读取本机题目和面试。"));
    });
    return () => controller.abort();
  }, [attempt]);

  useEffect(() => {
    if (phase !== "run" && phase !== "revoke") return;
    const warn = (e:BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [phase]);

  const question = options?.questions.find(q => q.question_id === questionId);
  const session = options?.sessions.find(s => s.id === roundId);
  const questions = (options?.questions ?? []).map(q => ({
    value:q.question_id, label:q.text, detail:q.name,
    score:terms.filter(word => q.text.includes(word) || q.name.includes(word)).length,
  })).sort((a,b) => b.score - a.score);
  const rounds = (options?.sessions ?? []).map(s => ({
    value:s.id, label:[s.company,s.title].filter(Boolean).join(" · "),
    detail:s.start.replace("T"," ") + " · " + s.label,
    selectedLabel:[s.company,s.label,s.start.replace("T"," ")].join(" · "),
  }));

  function begin(next:Phase) {
    active.current?.abort();
    const current = active.current = new AbortController();
    setError("");
    setPhase(next);
    report.current(true);
    return current.signal;
  }
  function end(signal:AbortSignal) {
    if (signal.aborted) return;
    active.current = undefined;
    setPhase(undefined);
    report.current(false);
  }

  async function prepare() {
    if (!question || active.current || grant.current || finished) return;
    const signal = begin("preview");
    const path = "/prep/" + encodeURIComponent(question.project_id);
    const action = {revision:question.revision, question_id:question.question_id, goal,
      round_id:session?.id ?? null, include_jd:!!session?.has_jd && jd};
    try {
      // 本机预览即使迟到也要取得令牌撤回，不能让它成为下次确认的范围。
      const range = await request<Plan["range"]>(path + "/coaching/preview", "POST", action);
      const plan = {path,action,range};
      if (signal.aborted || !matches(plan,question,session)) {
        void revoke(plan);
        throw new Error();
      }
      grant.current = plan;
      setPreview(plan);
    } catch (cause) {
      if (!signal.aborted) setError(errorMessage(cause,"本机预览与所选范围不符，未发起协作。请重新读取。"));
    } finally { end(signal); }
  }

  async function send() {
    if (active.current || !preview || grant.current !== preview || finished) return;
    const signal = begin("run");
    const {path,action,range} = preview;
    try {
      const reply = await request<{last_experience_request:string;learning_result:Answer}>(
        path + "/coaching/run", "POST", {...action,token:range.token,request_id:range.request_id,confirm:true}, signal);
      if (signal.aborted) return;
      const answer = reply.learning_result;
      if (reply.last_experience_request !== range.request_id || !answer?.message ||
          !Array.isArray(answer.evidence) || !Array.isArray(answer.session_quotes)) throw new Error();
      finish({answer});
    } catch (cause) {
      if (signal.aborted) return;
      void revoke(preview);
      finish({});
      setError(errorMessage(cause,"没有收到可核对的答复。") + " 可能已计费，请回原题核对用量，未自动重发。");
    } finally {
      if (!signal.aborted) {
        grant.current = undefined;
        setPreview(undefined);
        end(signal);
      }
    }
  }

  async function leave(to:"close"|"edit"|"question") {
    if (phase === "revoke") return;
    const plan = grant.current;
    if (plan) {
      const sent = phase === "run";
      const signal = begin("revoke");
      grant.current = undefined;
      const ok = await revoke(plan);
      if (signal.aborted) return;
      end(signal);
      setPreview(undefined);
      if (sent) finish({});
      if (!ok) {
        setError(sent ? "未确认撤回，请回原题核对结果和用量，避免重复发送。" : "已关闭预览，未发起协作。无法确认本机是否已撤销预览。");
        return;
      }
      if (sent && to !== "close") setError("已撤回协作授权，已发出的请求仍可能计费。");
    }
    if (to === "edit") return;
    onClose();
    if (to === "question" && question) openQuestion(question.project_id,question.question_id);
  }

  return createPortal(<Drawer paper title="结合本题经验准备" close={() => void leave("close")} locked={phase === "revoke"}>
    <div className="desk-coaching">
      <div className="coaching-goal"><small>这次想练</small><p>{goal}</p></div>
      {error && <p role="alert">{error} {!finished && <button className="quiet" type="button" onClick={() => {
        setError(""); setOptions(undefined); selectQuestion(""); selectRound(""); includeJd(false); reload(n => n+1);
      }}>重新读取</button>}</p>}
      {!options ? !error && <p role="status">正在查找本机题目…</p>
        : !questions.length ? <p>还没有可用的本题经验。可以先到备面打开原题，在「本题经验」里整理发言。</p>
        : preview || finished ? <>
          <div className="coaching-subject">
            <small>{question?.name}</small>
            <strong>{question?.text}</strong>
            {session && <p>{sessionName(session,true)}{jd && " · 含岗位描述"}</p>}
          </div>
          {preview && <Scope range={preview.range}/>}
          {finished?.answer && <Reply answer={finished.answer}/>}
        </> : <>
          <div className="coaching-field"><strong>要练哪道题？</strong>
            <Picker label="选择原题" placeholder="搜条目名或题目" options={questions}
              value={questionId} disabled={!!phase} onChange={id => {selectQuestion(id);setError("");}}/>
            {question && <p>{question.name} · {question.text}</p>}
          </div>
          {!!rounds.length && <div className="coaching-field"><strong>结合一场面试 <small>选填</small></strong>
            <Picker label="选择面试场次" placeholder="不带面试资料" value={roundId} disabled={!!phase}
              options={[{value:"",label:"不带面试资料"},...rounds]}
              onChange={id => {selectRound(id);includeJd(false);setError("");}}/>
            {session?.has_jd && <label><input type="checkbox" checked={jd} disabled={!!phase}
              onChange={e => includeJd(e.target.checked)}/>带上这份岗位描述</label>}
          </div>}
          <p className="coaching-note">选择和预览只查本机，确认后再调用模型。</p>
        </>}
      {phase && <p role="status">{phase === "preview" ? "正在核对本机资料…" : phase === "run"
        ? "正在协作。关闭会撤回授权，已发出的请求仍可能计费。" : "正在撤回授权…"}</p>}
      <div className="coaching-actions">
        {question && !phase && <button type="button" className="quiet" onClick={() => void leave("question")}>回原题</button>}
        {preview ? phase === "run" || phase === "revoke"
          ? <button type="button" disabled={phase === "revoke"} onClick={() => void leave("edit")}>撤回授权</button>
          : <>
            <button type="button" onClick={() => void leave("edit")}>调整范围</button>
            <button type="button" className="primary" onClick={send}>确认发送</button>
          </>
        : finished || !questions.length ? <button type="button" onClick={onClose}>关闭</button>
        : <button type="button" className="primary" onClick={prepare} disabled={!question || !!phase}>预览发送范围</button>}
      </div>
    </div>
  </Drawer>, document.body);
}
