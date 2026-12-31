import { useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, type FileItem } from "./api";
import { prep, type Project, type Action, type Command, type Preview, type ReviewInsight, type ReferenceChoice, type SummaryChoice } from "./prepApi";
import { automatic, only } from "./PrepReference";
import { SummaryReference } from "./SummaryReference";
import { Materials, SourceText } from "./PrepProject";
import { Topics, QuestionDetails, useAnswerEdit } from "./PrepQuestion";
import { ReviewSource, UsageReceipt, useReviewLibrary } from "./PrepMemory";
import { isPracticeQuestion } from "./prepPrompts";
import { LearningConsent, PrepLearning, type LearningActions, type LearningProposal } from "./PrepLearning";
import { Icon, Notice } from "./ui";
import "./Prep.css";
import { EntryChat, PriorUnderstanding } from "./EntryChat";
import { EntryHistory } from "./EntryHistory";
import { Suggestions, Understanding } from "./PrepInsights";
import "./PrepDetail.css";

interface Props {
  isActive?: boolean;
  drafts: Map<string,string>;
  choices: ReadonlyMap<string,ReferenceChoice>;
  choose: (key:string,choice:ReferenceChoice)=>void;
  initialId?: string;
  initialQuestion?: string | null;
  initialMaterial?: string;
  initialMessage?: string;
  lookupRequest?: string;
  initialRevision?: number;
  files?: FileItem[];
  documentAdded: (file: FileItem) => void;
  close: () => void;
  changed: (project: Project) => void;
}
type ReviewSelection = { items: ReviewInsight[]; reset: () => void };
export type PrepActions = {
  edit: (command: Command, linkedExcerpt?: boolean) => Promise<boolean>;
  preview: (action: Action, after?: () => void, reviews?: ReviewSelection) => void;
};
export type Proposal = {
  action: Action; range: Preview; after?: () => void; resetReviews?: () => void;
  blocked?: () => void;
};
type Pending = Proposal | LearningProposal;
type Delivery = { controller: AbortController; item: Pending; revocation?: Promise<boolean> };
const tasks = {
  prep_chat: "继续对话", prep_interview: "继续对话", prep_checklist: "列出面试问题",
  prep_discuss: "继续聊这题", prep_answer: "整理本题草稿",
};
const discussionKinds = new Set(["user", "assistant", "unreviewed", "corrected_team", "corrected_personal"]);

// 只保留工作台内的输入与离开位置，不保存预览、授权或模型选项。null 代表条目整体。
const inputKey = (id:string, question?:string|null) => JSON.stringify([id, question ?? null]);
const positionKey = (id:string) => JSON.stringify([id]);

// 选择复盘和分析记忆共用可撤回的任务回执，只有后者能授权额外的分析调用。
const usesGrant = (action:Action) => !!(action.with_experience || action.review_ids?.length);
const canRevoke = (item:Pending) => "learning" in item || usesGrant(item.action) ||
  (!!item.range.timeout_seconds && !item.range.over_limit && !item.range.needs_selection);

function sameReviews(selected: ReviewInsight[] = [], preview: ReviewInsight[] = []) {
  if (!Array.isArray(preview) || preview.length !== selected.length) return false;
  return selected.every((item, i) => {
    const seen = preview[i];
    return seen?.id === item.id && seen.round_id === item.round_id && seen.source === item.source
      && seen.kind === item.kind && seen.text === item.text && seen.label === item.label
      && seen.created_at === item.created_at;
  });
}

function useModal(inline = false) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (inline) return;
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return ref;
}

function Consent({ project, revise, proposal, send, cancel, materialsOnly, busy, revoking }: {
  project: Project; revise: (choice:SummaryChoice)=>void;
  proposal: Pending; send: () => void; cancel: () => void; materialsOnly: () => void; busy: boolean;
  revoking: boolean;
}) {
  const ref = useModal();
  const modal = { ref, className:"prep-consent", "aria-labelledby":"prep-consent-title",
    onCancel:(e:React.SyntheticEvent) => { e.preventDefault(); e.stopPropagation(); if (!busy) cancel(); } };
  if ("learning" in proposal) return <dialog {...modal}>
    <LearningConsent proposal={proposal} busy={busy} revoking={revoking} cancel={cancel} send={send} />
  </dialog>;
  const { action, range } = proposal;
  const answer = action.mode === "prep_answer";
  const discussion = range.sources.some(s => discussionKinds.has(s.kind));
  const calls = range.max_calls ?? 1;
  const grant = usesGrant(action);
  const analyzing = !!range.experience?.length;
  const discussionChosen = !!range.summary_scope?.context && !!(range.questions?.length ||
    range.sources.some(s => !project.sources.some(t => t.id===s.id)));
  const resume = action.summarize && range.sources.find(s=>s.kind==="project");
  const resumeTitle = resume && (project.sources.find(s=>s.id===resume.id)?.resume_label ?? project.resume_label);
  return <dialog {...modal}>
    <h2 id="prep-consent-title">{action.summarize ? discussionChosen ? "梳理已有讨论和材料" : "梳理本次所选内容" : "确认发送范围"}</h2>
    <div className="prep-consent-body">
      {action.summarize ? <>
        <p>更新助手对「{range.name}」的理解，指出值得继续准备的地方。</p>
        <fieldset disabled={busy} className="pref-summary">
          <SummaryReference project={project} action={action} range={range} change={revise}/>
        </fieldset>
        <PriorUnderstanding range={range}/>
        {!!range.questions?.length && <details><summary>题目 · {range.questions.length}</summary>
          {range.questions.map((q,i)=><p key={i}>{q}</p>)}
        </details>}
      </> : <h3>{action.memory_only ? "只更新本题记忆" :
        tasks[action.mode] + (range.style ? " · " + range.style : "")}</h3>}
      {range.question && <p>{range.question}</p>}
      {range.goal && <p>本次目标 · {range.goal}</p>}
      {range.message && <div className="prep-quote">{range.message}</div>}
      {action.personalize && <p>允许按个人习惯调整本次练法。</p>}
      {analyzing && <>
        <h3>本题原话和片段</h3>
        {range.experience?.map(s => <SourceText key={s.id} source={s} />)}
        {range.prior_hypothesis && <div className="prep-prompt">
          <b>上次的助手推测 · 待核实</b><div>{range.prior_hypothesis}</div>
        </div>}
        {!action.memory_only && <>
          <h3>讨论回答</h3>
          <p>含以下材料和本题适用的片段。</p>
        </>}
      </>}
      {!!range.reviews?.length && <>
        <h3>面试复盘 · {range.reviews.length} 条</h3>
        <p>仅发送选中复盘的原话和类型，用于本题讨论。{!action.with_experience && "不分析或更新本题记忆。"}</p>
        {range.reviews.map(item => <div key={item.id} className="prep-prompt">
          <ReviewSource item={item} />
        </div>)}
      </>}
      {action.summarize ? <details>
        <summary>查看将发送的原文{resumeTitle && " · "+resumeTitle}</summary>
        {range.sources.map(s=><SourceText key={s.id} source={s} project={project}/>)}
      </details> : range.sources.map(s => s.kind === "memory"
        ? <div key={s.id} className="prep-prompt"><b>沿用这条经验 · 手写概括</b><div>{s.text}</div></div>
        : <SourceText key={s.id} source={s} project={project} />)}
    </div>
    {answer && !discussion && <p className="prep-scope-note" role="status">
      只用本题和条目材料起草，未带上先前讨论。
    </p>}
    {range.over_limit && !action.summarize && <Notice error>带上讨论后内容超出长度上限，未发送。可改用条目材料重新预览。</Notice>}
    {range.partial && <p className="prep-warning">历史较长，部分旧发言未带入。可展开上方各项核对。</p>}
    {action.with_experience && !analyzing && <p className="prep-scope-note">本次只生成讨论回答。</p>}
    <div className="prep-permission">
      <strong>{range.model} · {range.host}</strong>
      {range.prior_calls === 1 && <p>查找原题已调用 1 次。以下为继续本题的新增用量，合计最多 {calls + 1} 次。</p>}
      {analyzing && <p>{!action.memory_only && "可保留有出处的本题记忆。"}
        按明确要求更新或删除，保留原讨论。
        {range.hypothesis_allowed && "可保留一项待核实推测。"}
      </p>}
      <p>{calls > 1 ? "最多调用 2 次" : "调用 1 次"}，输入{grant ? "最多" : "约"} {range.characters} 字符，
        {calls > 1 && "合计"}最多输出 {range.max_tokens} tokens{range.timeout_seconds && `，单次最长 ${range.timeout_seconds} 秒`}，可能计费。</p>
      {busy && canRevoke(proposal) && <p>撤回后停止后续使用，已发出的请求仍可能计费。</p>}
    </div>
    <div className="prep-buttons">
      {answer && discussion && <button className="prep-materials-only" disabled={busy} onClick={materialsOnly}>
        只用条目材料起草
      </button>}
      <button autoFocus disabled={revoking || (busy && !canRevoke(proposal))} onClick={cancel}>
        {revoking ? "正在撤回…" : busy && canRevoke(proposal) ? "撤回本次授权" : "取消发送"}
      </button>
      <button disabled={busy || revoking || range.over_limit || range.needs_selection} className="primary" onClick={send}>
        {busy ? "正在等待回复…" : action.summarize ? "发送并梳理" : "确认发送"}
      </button>
    </div>
  </dialog>;
}

export function Prep({ drafts, choices, choose, initialId, initialQuestion, initialMaterial, initialMessage, lookupRequest, initialRevision, isActive = true, files = [], documentAdded, close, changed }: Props) {
  const dialog = useModal(true);
  const [project, setProject] = useState<Project>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [proposal, setProposal] = useState<Pending>();
  const [draftDirty, setDraftDirty] = useState(false);
  const answerEditor = useAnswerEdit();
  const [focusTurn, setFocusTurn] = useState<{id:string}>();
  const [seed,setSeed] = useState<{text:string;key:string}>();
  const [recentLink,setRecentLink] = useState<{id:string; partial:boolean}>();
  const left = useRef<HTMLElement>(null);
  const [otherMessage, setOtherMessage] = useState<string>();
  const [lookup, setLookup] = useState(lookupRequest);
  const [revoking, setRevoking] = useState(false);
  const [lastRequest, setLastRequest] = useState<string>();
  const delivery = useRef<Delivery | undefined>(undefined);
  const locked = useRef(false);
  // 省略时沿用上次位置，显式 null 回整体讨论，字符串只读定位原题。打开不改进度。
  const [viewing, setViewing] = useState<string | null>();
  const current = project?.questions.find(q => q.id === (viewing === undefined ? project.current_id : viewing));
  const reviewLibrary = useReviewLibrary(isActive && (!!current || isPracticeQuestion(project?.name ?? "")), !!current);

  useEffect(() => {
    if (project && initialQuestion !== undefined && (current?.id ?? null) !== initialQuestion) {
      setOtherMessage(undefined);
      setLookup(undefined);
    }
  }, [project, current?.id, initialQuestion]);

  useEffect(() => {
    if (!draftDirty && !answerEditor.dirty && !busy) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [draftDirty, answerEditor.dirty, busy]);

  function canLeave() {
    if ((draftDirty || answerEditor.dirty) && !window.confirm("回答还没保存。放弃手动修改并离开？")) return false;
    answerEditor.set(undefined);
    return true;
  }

  function goToChat() {
    dialog.current?.querySelector(".entry-conversation")?.scrollIntoView({block:"nearest"});
  }

  function jump(selector:string) {
    const section=left.current?.querySelector<HTMLElement>(selector);
    if (!section) return;
    section.scrollIntoView({block:"start"});
    section.tabIndex = -1;
    section.focus({preventScroll:true});
  }

  function locate(id:string) {
    const target=project?.questions.find(q=>q.turns.some(t=>t.id===id));
    if (current?.id!==target?.id && !canLeave()) return;
    setSeed(undefined);
    setViewing(target?.id ?? null);
    setFocusTurn({id});
    requestAnimationFrame(goToChat);
  }

  function practice(next:string, sources:string[]) {
    if (!project || !canLeave()) return;
    const openQuestion=project.questions.find(q=>q.text===next);
    const target = openQuestion ?? project.questions.find(q=>q.turns.some(t=>sources.includes(t.id)));
    const key = inputKey(project.id,target?.id);
    if (drafts.get(key)?.trim() && !window.confirm("用这道练习题替换还没发送的文字？")) return;
    setViewing(target?.id ?? null);
    setSeed({key,text:openQuestion ? "这道题让我先试答，你来追问。" : "我想练这道题：「"+next+"」"});
    setFocusTurn(undefined);
    requestAnimationFrame(goToChat);
  }

  function back() {
    if (locked.current || proposal || !canLeave()) return;
    if (project) {
      const position = positionKey(project.id);
      if (drafts.has(inputKey(project.id,current?.id))) drafts.set(position,current?.id ?? "");
      else drafts.delete(position);
    }
    close();
  }

  async function perform(label: string, action: () => Promise<void>, fallback: string) {
    if (locked.current) return false;
    locked.current = true;
    setBusy(label);
    setError("");
    try {
      await action();
      return true;
    } catch (cause) {
      const message = errorMessage(cause, fallback);
      setError(cause instanceof ApiError && cause.status === 409 && cause.code !== "reference_changed_before_send"
        ? message + " 请先重新读取，核对最新记录。" : message);
      dialog.current?.scrollTo(0, 0);
      return false;
    } finally {
      setBusy("");
      locked.current = false;
    }
  }

  function load(id: string, revision?: number) {
    void perform("正在读取…", async () => {
      const saved = await prep.read(id);
      if (revision !== undefined && revision !== saved.revision) {
        setError("这条记录已更新，请重新读取后核对。");
        return;
      }
      const reloading = project?.id === saved.id;
      let target = reloading ? current?.id ?? null : initialQuestion;
      if (target === undefined) {
        const last = drafts.get(positionKey(saved.id));
        if (last !== undefined && drafts.has(inputKey(saved.id,last || null)) &&
            (!last || saved.questions.some(q=>q.id===last))) target = last || null;
      }
      if (target && !saved.questions.some(q => q.id === target)) {
        setError("这道题已不在当前条目中，请返回备面页重新选择。");
        return;
      }
      if (!reloading && initialMessage && target === initialQuestion) {
        const key = inputKey(saved.id,target);
        const unsent = drafts.get(key);
        if (!unsent) drafts.set(key,initialMessage);
        else if (unsent!==initialMessage) setOtherMessage(initialMessage);
      }
      setViewing(target);
      setRecentLink(undefined);
      setProject(saved);
      setLastRequest(saved.last_experience_request);
      dialog.current?.scrollTo(0, 0);
    }, "无法读取条目，请检查本机服务。");
  }
  useEffect(() => { if (initialId) load(initialId, initialRevision); }, [initialId]);

  // 目录内点选只定位，不写入当前题，也不改变本次参考范围。
  useEffect(() => {
    if (!project || (!initialMaterial && !initialQuestion)) return;
    if (initialMaterial && !project.sources.some(s=>s.id===initialMaterial)) {
      setError("这份资料的关联已变化，请返回备面页重新查找。");
      return;
    }
    const frame = requestAnimationFrame(()=>{
      if (initialMaterial) jump(".pm-linked-target");
      else goToChat();
    });
    return ()=>cancelAnimationFrame(frame);
  }, [project?.id, initialMaterial, initialQuestion]);

  function update(saved: Project, keepView = false) {
    setViewing(keepView ? current?.id ?? null : undefined);
    setProject(saved);
    changed(saved);
  }

  // 只记本次成功关联的本机编号。切换条目、重开或移除后，不从库里猜哪份是刚添加的。
  function offerLink(saved:Project, partial:boolean) {
    const linked = saved.sources.find(s=>s.kind==="reference" && !s.unavailable && !s.link_only &&
      s.text.trim() && !project?.sources.some(previous=>previous.id===s.id));
    setRecentLink(linked && {id:linked.id,partial});
  }

  async function edit(command: Command, linkedExcerpt = false) {
    if (!project) return false;
    if ((command.op === "question" || command.op === "select") && !canLeave()) return false;
    if (command.op==="confirm" && answerEditor.value) {
      setError("请先保存或取消对已确认回答的修改。");
      return false;
    }
    if (command.op === "select" && current && command.question_id === current.id) {
      dialog.current?.querySelector<HTMLTextAreaElement>(".entry-input textarea")?.focus();
      return true;
    }
    return perform("正在保存…", async () => {
      const saved = await prep.edit(project, command);
      if (command.op==="link") offerLink(saved,linkedExcerpt);
      if (command.op==="remove" && command.source_id===recentLink?.id) setRecentLink(undefined);
      update(saved, ["fragment", "withdraw", "amend", "remove", "link", "supplement", "revise_fact", "dismiss", "restore_tip", "revise_answer"].includes(command.op));
      if (command.op === "select") {
        setSeed(undefined);
        setFocusTurn(undefined);
        requestAnimationFrame(goToChat);
      }
    }, "没有收到保存结果，请重新读取并核对。");
  }

  async function addDocument(file:File, fingerprint:string, text:string, operationId:string, partial:boolean) {
    if (!project) return false;
    return perform("正在保存并关联…", async () => {
      const saved = await prep.linkDocument(project, file, fingerprint, text, operationId);
      documentAdded(saved.file);
      offerLink(saved.project,partial);
      update(saved.project, true);
    }, "未收到确认结果，请先重读条目核对资料。");
  }

  function preview(action: Action, after?: () => void, reviews?: ReviewSelection) {
    if (!project) return;
    const task = {...action};
    if (reviews) task.review_ids = reviews.items.map(item => item.id);
    if (lookup && initialQuestion && usesGrant(task) && action.question_id === initialQuestion) task.lookup_request_id = lookup;
    void perform("正在核对发送范围…", async () => {
      let range: Preview;
      try {
        range = await prep.preview(project, task);
        if (!sameReviews(reviews?.items, range.reviews)) {
          if (usesGrant(task)) await prep.revoke(project, range);
          throw new ApiError("复盘经验与勾选时不一致，未发送，请重新选择。", 409);
        }
      } catch (cause) {
        reviews?.reset();
        if (action.summarize) setProposal(undefined);
        if (task.lookup_request_id && cause instanceof ApiError && cause.status === 409) setLookup(undefined);
        throw cause;
      }
      if (usesGrant(task) && (!Array.isArray(range.experience) ||
          (!task.with_experience && range.experience.length!==0) ||
          range.max_calls !== (action.memory_only ? 1 : range.experience.length ? 2 : 1))) {
        await prep.revoke(project, range);
        throw new Error();
      }
      setProposal({ action: task, range, after, resetReviews: reviews?.reset });
    }, "未能生成本机预览，没有发送。");
  }

  const previewLearning: LearningActions["preview"] = (learning, complete) => {
    if (!project || current?.id !== learning.question_id) return;
    void perform("正在核对本题范围…", async () => {
      const range = await prep.previewLearning(project, learning);
      if (range.max_calls !== 1 || !Array.isArray(range.sources) || !range.sources.length) {
        await prep.revoke(project, range);
        throw new Error();
      }
      setProposal({ learning, range, complete });
    }, "无法核对本题范围，没有发送。");
  };

  const retireInsight: LearningActions["retire"] = change => {
    if (!project || current?.id !== change.question_id) return;
    void perform("正在更新本题归纳…", async () => {
      update(await prep.retireInsight(project, change), true);
    }, "没有收到更新结果，请重新读取并核对。");
  };

  function materialsOnly() {
    if (!proposal || "learning" in proposal || locked.current) return;
    // 先撤下旧范围，新预览失败时也不能按旧授权发送讨论。
    setProposal(undefined);
    preview({ ...proposal.action, materials_only: true }, proposal.after);
  }

  function cancel() {
    const active = delivery.current;
    const item = active?.item ?? proposal;
    if (!project || !item || revoking) return;
    if (!canRevoke(item)) {
      if (!locked.current) setProposal(undefined);
      return;
    }
    if (active) {
      if (active.revocation) return;
      setRevoking(true);
      // 本机停止接收迟到内容。服务端是否真正撤权以单独的回执为准。
      active.revocation = prep.revoke(project, item.range).then(r => r.revoked === true, () => false);
      active.controller.abort();
    } else {
      void perform("正在撤回预览…", async () => {
        setProposal(undefined);
        if (!(await prep.revoke(project, item.range)).revoked) throw new Error();
      }, "已关闭预览，无法确认服务端是否撤回。本次没有发送。");
    }
  }

  function send(item: Pending) {
    if (!project || locked.current) return;
    if ("learning" in item ? current?.id !== item.learning.question_id :
        item.range.over_limit || item.range.needs_selection) return;
    const { range } = item;
    const lookupUsed = "action" in item && item.action.lookup_request_id;
    const wait = "action" in item && item.range.timeout_seconds;
    void perform("正在等待回复…" + (wait ? ` 最长 ${wait} 秒` : ""), async () => {
      const active: Delivery = { controller: new AbortController(), item };
      if (canRevoke(item)) {
        delivery.current = active;
        setLastRequest(range.request_id);
      }
      // 预览只用一次。即使未收到回执，也不允许再次提交同一预览。
      try {
        if ("learning" in item) {
          const {learning_result, ...saved} = await prep.runLearning(project, item.learning, item.range, active.controller.signal);
          if (active.revocation) return;
          if (saved.id !== project.id || saved.last_experience_request !== item.range.request_id) throw new Error();
          update(saved, true);
          item.complete(saved, learning_result);
          return;
        }
        const {action, range, after} = item;
        const saved = await prep.run(project, action, range, active.controller.signal);
        if (active.revocation) return;
        if (saved.id !== project.id) throw new Error();
        if (usesGrant(action) && !saved.memory_result) throw new Error();
        update(saved, action.mode === "prep_discuss" || !!action.summarize);
        if (action.mode==="prep_chat" || action.mode==="prep_discuss") setRecentLink(undefined);
        if (action.summarize) left.current?.scrollTo(0,0);
        else {
          setSeed(undefined);
          setFocusTurn(undefined);
          if (action.question_id === (initialQuestion ?? undefined)) setLookup(undefined);
        }
        if (saved.memory_result?.status !== "no_change") after?.();
      } catch (cause) {
        if ("action" in item && cause instanceof ApiError && cause.status === 409 && cause.code === "reference_changed_before_send") {
          item.blocked?.();
        }
        if (lookupUsed && cause instanceof ApiError && cause.status === 409) setLookup(undefined);
        if (!active.revocation) throw cause;
      } finally {
        if ("action" in item) item.resetReviews?.();
        if (active.revocation) {
          const revoked = await active.revocation;
          if (lookupUsed) setLookup(undefined);
          setError((revoked ? "已撤回本次授权。" : "无法确认撤回，请重新读取本题核对。") +
            "已发出的请求可能计费，请先核对用量。");
          dialog.current?.scrollTo(0, 0);
        }
        delivery.current = undefined;
        setRevoking(false);
        setProposal(undefined);
      }
    }, "没有收到本次结果，可能已计费。没有自动重发，请先核对平台用量和本机记录。");
  }

  const threadKey = inputKey(project?.id ?? "",current?.id);
  const choice = choices.get(threadKey) ?? automatic;
  function chooseOnly(id:string, excerpt?:string) {
    choose(threadKey, only(id, excerpt));
    requestAnimationFrame(()=>{
      goToChat();
      dialog.current?.querySelector<HTMLTextAreaElement>(".entry-input textarea")?.focus({preventScroll:true});
    });
  }
  const hasUnderstanding = !!project?.understanding?.facts?.length;
  const continued = project && (project.interview.length > 0 || project.questions.some(q=>q.turns.length));
  const materials = project && <Materials key="materials" project={project} edit={edit}
    files={files} only={chooseOnly} addDocument={addDocument} initialMaterial={initialMaterial} />;
  const broad = project?.category.includes("项目") ? "聊整个项目" : "聊整体情况";
  const [showName,setShowName] = useState(false);
  const [expandedQuestion,setExpandedQuestion] = useState<string>();
  return <dialog open className="prep prep-detail" ref={dialog} aria-label="备面"
    onCancel={e => { e.preventDefault(); back(); }}>
    <header className="prep-header">
      <div>
        <button className="quiet" disabled={!!busy} onClick={back}><Icon name="back" size={16} />返回</button>
        <span className="entry-breadcrumb">备面 <Icon name="right" size={13}/> {project?.category ?? "正在读取"}</span>
        <div className="entry-header-tools">
          {project && lastRequest && <details className="prep-usage">
            <summary>用量</summary>
            <UsageReceipt key={lastRequest} id={lastRequest} project={project} />
          </details>}
          {!!project?.questions.length && <button className="quiet entry-jump" aria-label="跳到问题和我的回答" onClick={()=>jump(".prep-topics")}>
            <Icon name="book" size={16}/>问题 <span>{project.questions.length}</span>
          </button>}
          {project && (hasUnderstanding || project.sources.length>2) && <button className="quiet entry-jump" aria-label="跳到资料与补充"
            onClick={()=>jump(".prep-mats")}><Icon name="folder" size={16}/>资料</button>}
          {project && <EntryHistory project={project} locate={locate}/>}
          {project && <button className="quiet entry-mobile" onClick={goToChat}>到对话</button>}
        </div>
      </div>
    </header>
    <div className="prep-body">
      {error && <Notice error>
        <span>{error}</span>
        {(project || initialId) && <button disabled={!!busy} onClick={() => { if (canLeave()) load(project?.id ?? initialId!); }}>
          重新读取
        </button>}
      </Notice>}
      {busy && !proposal && <p role="status" className="prep-loading">{busy}
        {delivery.current && <button type="button" className="quiet" disabled={revoking} onClick={cancel}>
          {revoking ? "正在撤回…" : "撤回本次授权"}
        </button>}
      </p>}
      <fieldset disabled={!!busy} aria-busy={!!busy}>
        {!initialId && <button onClick={back}>返回选择备面条目</button>}
        {project && <>
          <aside ref={left} className="entry-summary" aria-label="条目现状">
            <h1>{project.name.length>36 && !showName ? project.name.slice(0,34)+"…" : project.name}
              {project.name.length>36 && <button className="quiet read-rest" onClick={()=>setShowName(!showName)}>
                {showName ? "收起" : "全名"}
              </button>}
            </h1>
            {!hasUnderstanding && !continued && materials}
            <Understanding project={project} edit={edit} preview={action=>preview(choice.added_reference_id ? action : {...action,...choice})} locate={locate}
              limited={choice.source_ids!==undefined && !choice.include_context}/>
            {!hasUnderstanding && continued && materials}
            <Suggestions project={project} edit={edit} locate={locate} practice={practice}/>
            <Topics project={project} edit={edit} current={current?.id} editor={answerEditor} />
            {hasUnderstanding && materials}
          </aside>
          <section className="entry-conversation" aria-label="备面对话">
            {(current || project.interview.length>0) && <div className="entry-focus">
              <div className="entry-current">
                <h2>{current ? current.text.length > 72 && expandedQuestion !== current.id ? current.text.slice(0,68)+"…" : current.text
                  : "继续聊"}
                  {current && current.text.length>72 && <button className="quiet read-rest"
                    onClick={()=>setExpandedQuestion(expandedQuestion === current.id ? undefined : current.id)}>
                    {expandedQuestion === current.id ? "收起" : "展开题目"}
                  </button>}
                </h2>
                {current && <button className="quiet"
                  onClick={() => { if (canLeave()) { setViewing(null);setFocusTurn(undefined);setSeed(undefined); } }}>
                  <Icon name="back" size={15} />{broad}
                </button>}
              </div>
              {current && <QuestionDetails project={project} question={current} edit={edit} onDirty={setDraftDirty} editor={answerEditor}>
                <PrepLearning key={threadKey} project={project} question={current} edit={edit}
                  reload={()=>{ if (canLeave()) load(project.id); }}
                  locate={locate} preview={previewLearning} retire={retireInsight} />
              </QuestionDetails>}
            </div>}
            <EntryChat key={threadKey} project={project} question={current} reviewLibrary={reviewLibrary}
              recentLink={recentLink} dismissLink={()=>setRecentLink(undefined)}
              choice={choice} choose={next=>choose(threadKey,next)}
              edit={edit} preview={preview} send={send} busy={!!busy} dirty={draftDirty}
              prior={!!lookup} focusTurn={focusTurn} seed={seed?.key===threadKey ? seed : undefined}
              remember={text=>{
                if (seed?.key===threadKey) setSeed(undefined);
                if (text) drafts.set(threadKey,text);
                else drafts.delete(threadKey);
              }}
              initialMessage={drafts.get(threadKey)}
              otherMessage={(initialQuestion ?? null)===(current?.id ?? null) ? otherMessage : undefined}
              delivered={() => setOtherMessage(undefined)} />
          </section>
        </>}
      </fieldset>
    </div>
    {proposal && project && <Consent key={"action" in proposal && proposal.action.summarize?"summary":proposal.range.request_id}
      project={project} revise={next=>preview({mode:"prep_chat",summarize:true,...next})}
      proposal={proposal} busy={!!busy} send={() => send(proposal)}
      revoking={revoking} materialsOnly={materialsOnly} cancel={cancel} />}
  </dialog>;
}
