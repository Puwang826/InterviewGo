import { Activity, useEffect, useId, useMemo, useRef, useState } from "react";
import { resumeHints } from "./resumeHints";
import {
  api, ApiError, errorMessage, parseAddress, type FileItem, type FileKind,
  type Job, type Profile, type RecentItem, type WorkspaceData,
} from "./api";
import { Icon, Notice } from "./ui";
import { DeskHeader, type Section } from "./DeskHeader";
import { DeskHistory, DeskImports, Today, TodayLabel, type DeskAssistant, type DeskAssistantProps, type ReadTarget } from "./DeskHome";
import { RecordLookup } from "./RecordLookup";
import { DailyControl } from "./DailyControl";
import { useAgentSettings, useOnlyLocal } from "./AgentMode";
import { AgentKnowledge, ImportSummary } from "./AgentAccess";
import { Interviews } from "./Interviews";
import { InterviewNudge } from "./InterviewNudge";
import { schedule, type Round } from "./interviewApi";
import { Stationery } from "./Stationery";
import { ImportPage, JobLink } from "./ImportPage";
import { JobList } from "./JobList";
import { JobResumeChoice, jobResumeName } from "./JobResumeChoice";
import { Library } from "./Library";
import { PendingApplications, Position, SavePosition } from "./Opportunity";
import { Pairing } from "./Pairing";
import { Prep } from "./Prep";
import { prep, type Recent, type ReferenceChoice } from "./prepApi";
import { PreparationPage } from "./PreparationHome";
import { Welcome, type WelcomeTarget } from "./Welcome";
import type { ReviewMode } from "./intakeApi";
import { FileQueue, type QueueItem, type SaveQueue } from "./FileQueue";
import "./Desk.css";
import "./OpenDesk.css";

type Task = NonNullable<WorkspaceData["task"]>;
type Run = (action: () => Promise<WorkspaceData>, success?: string) => Promise<boolean>;

const progress = { submitted: "已投", planned: "待投", unknown: "进度未知" };

interface OptionProps {
  job: Task["choices"][number] | NonNullable<Task["new_job"]>;
  chosen: string;
  select: (id: string) => void;
}

function JobOption({ job, chosen, select }: OptionProps) {
  const id = useId();
  const current = "id" in job ? job : null;
  const value = current?.id ?? "new";
  const status = current?.status ?? (current?.submitted ? "submitted" : "unknown");
  return (
    <div className="choice-option">
      <label>
        <input type="radio" name="choice" value={value} checked={chosen === value}
          aria-labelledby={job.url ? `${id} ${id}-link` : id}
          onChange={() => select(value)} />
        <span id={id} className="choice-details">
          <span className="choice-heading">
            {!current && <b>另记新批次</b>}
            <strong>{job.company} · {job.title}</strong>
            {current && <span className={"job-status " + status}>{progress[status]}</span>}
          </span>
          <small>
            {current ? current.source : "确认后新增一条已投记录"}
            {job.applied_on && <span>投递日期 {job.applied_on}</span>}
          </small>
        </span>
      </label>
      {job.url && <div id={`${id}-link`} className="choice-link"><JobLink url={job.url} full /></div>}
    </div>
  );
}

function JobChoices({ task, run, files }: { task: Task; run: Run; files: FileItem[] }) {
  const [chosen, select] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const valid = chosen === "new" ? !!task.new_job : task.choices.some(job => job.id === chosen);
  useEffect(() => { heading.current?.focus(); }, []);
  return (
    <div className="choices">
      <h3 ref={heading} tabIndex={-1} id="choice-title">{task.message}</h3>
      {task.resume_id && <p>本次选择的简历 · {jobResumeName(files, task.resume_id)}</p>}
      <p className="hint">
        选择已有岗位会保留原记录，待投或进度未知的岗位将更新为已投。
        {task.choices.length > 1 && "若仍无法区分，请先取消核对。"}
      </p>
      <div role="radiogroup" aria-labelledby="choice-title">
        {task.choices.map(job => <JobOption key={job.id} job={job} chosen={chosen} select={select} />)}
        {task.new_job && <JobOption job={task.new_job} chosen={chosen} select={select} />}
      </div>
      <div className="actions">
        <button type="button" onClick={() => run(() => api.cancel(task.id))}>取消核对</button>
        <button className="primary" type="button" disabled={!valid}
          onClick={() => run(() => api.choose(task.id, chosen))}>确认已投</button>
      </div>
    </div>
  );
}

type ManualDraft = { company: string; title: string; date: string; resumeId: string };

function JobForm({ run, cancel, files, initial, suspend }: {
  run: Run; cancel: () => void; files: FileItem[]; initial?: ManualDraft;
  suspend: (draft?: ManualDraft) => void;
}) {
  const [company, setCompany] = useState(initial?.company ?? "");
  const [title, setTitle] = useState(initial?.title ?? "");
  const [date, setDate] = useState(initial?.date ?? "");
  const [resumeId, setResumeId] = useState(initial?.resumeId ?? "");
  useEffect(() => {
    function escape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing ||
          event.keyCode === 229 || document.querySelector("dialog:modal")) return;
      event.preventDefault();
      suspend(company.trim() || title.trim() || date || resumeId ? { company, title, date, resumeId } : undefined);
    }
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [company, title, date, resumeId, suspend]);
  return (
    <form className="record-form" onSubmit={async event => {
      event.preventDefault();
      const saved = await run(() => api.add(company.trim(), title.trim(), date || null, resumeId || undefined), "投递已记入本机。");
      if (saved) cancel();
    }}>
      <h3>手动记录已投岗位</h3>
      <p className="hint">岗位名称后可以粘贴招聘链接。日期不确定时可以留空。</p>
      <div className="fields">
        <label className="field">公司名称
          <input autoFocus value={company} required maxLength={120} onChange={event => setCompany(event.target.value)} />
        </label>
        <label className="field">岗位名称
          <input value={title} required maxLength={4300} onChange={event => setTitle(event.target.value)} />
        </label>
        <label className="field">投递日期
          <input type="date" value={date} onChange={event => setDate(event.target.value)} />
        </label>
        <JobResumeChoice files={files} value={resumeId} change={setResumeId} />
      </div>
      <div className="actions">
        <button type="button" onClick={cancel}>取消</button>
        <button className="primary" disabled={!title.trim() || !company.trim()}>保存投递</button>
      </div>
    </form>
  );
}

type Panel = {kind: "collect" | "pair" | "knowledge" | "control"} | {kind: "detail"; id: string; revision?: number};
type Notebook = {id:string; questionId?: string | null; materialId?:string; initialMessage?: string; revision?: number; lookup?: { message: string; requestId: string }};
const titles = {jobs:"投递记录", files:"资料库", prep:"备面笔记", interviews:"面试日历", history:"最近记录", home:"今日计划"};
type HomePage = "#day-plan" | "#imports" | "";

function currentSection(): Section {
  const fragment = location.hash.slice(1);
  if (fragment.startsWith("job=")) return "jobs";
  return fragment === "files" || fragment === "jobs" || fragment === "prep" ||
    fragment === "history" || fragment === "interviews" ? fragment : "home";
}

function address(section: Section, home: HomePage = "") {
  return location.pathname + location.search + (section === "home" ? home : "#" + section);
}

interface WorkspaceProps {
  profile: Profile;
  onSettings: () => void;
  assistant?: DeskAssistant;
  welcome?: boolean;
  onWelcome?: (open: boolean) => void;
}

export function Workspace({ profile, onSettings, assistant: Assistant = RecordLookup, welcome, onWelcome }: WorkspaceProps) {
  const onlyLocal = useOnlyLocal();
  const settings = useAgentSettings()?.settings;
  const [data, setData] = useState<WorkspaceData>();
  const [pending, setPending] = useState(true);
  const [notice, setNotice] = useState<{ message: string; error?: boolean; refresh?: boolean; assess?: boolean }>();
  const [section, setSection] = useState(currentSection);
  const [link, setLink] = useState(location.hash);
  const [panel, setPanel] = useState<Panel>();
  const [grantEpoch, refreshGrant] = useState(0);
  const [notebook, setNotebook] = useState<Notebook>();
  const [arranging, arrange] = useState(false);
  const overview = link === "#day-plan" || link === "#imports" ? link : "";
  const title = overview === "#imports" ? "导入资料" : titles[section];
  const [rounds, setRounds] = useState<Round[]>();
  const [calendarView, setView] = useState<DeskAssistantProps["calendarView"]>();
  const [calendarTarget, setTarget] = useState<Parameters<NonNullable<DeskAssistantProps["onCalendar"]>>[0]>();
  const opened = section !== "home" || !!overview;
  const studying = section === "prep" && !!notebook;
  const [reviewActive, setReviewActive] = useState(false);
  const [showDeskChat, setShowDeskChat] = useState(false);
  const reviewing = section === "interviews" && reviewActive;
  useEffect(() => { if (!reviewing) setShowDeskChat(false); }, [reviewing]);
  useEffect(() => {
    setNotice(old => old && !old.error && !old.refresh && old.message.includes("已保存") ? undefined : old);
  }, [section, overview]);
  const page = useRef<HTMLElement>(null);
  const offsets = useRef(new Map<Section | HomePage,number>());
  const [projects, setProjects] = useState<Recent[]>();
  const [categories, setCategories] = useState<string[]>([]);
  const [prepResume, setPrepResume] = useState<string>();
  const [recent, setRecent] = useState<RecentItem[]>();
  const [readError, setReadError] = useState(false);
  const [reload, setReload] = useState(0);
  const [hiddenJob, dismissJob] = useState<string>();
  const [openEntry, setOpenEntry] = useState<{ id: string; revision?: number }>();
  const [importing, setImporting] = useState<{ id?: string; file?: File }>();
  const [welcomeBatch, setWelcomeBatch] = useState<string>();
  const [assessExisting, setAssessExisting] = useState(false);
  const [reviewMode, setReviewMode] = useState<ReviewMode>("quick");
  const [batchSummary, setBatchSummary] = useState<string>();
  const [fileSummary, setFileSummary] = useState<string>();
  const [fileQueue, setFileQueue] = useState<{kind: FileKind; files: File[]}>();
  const [startWeb, setStartWeb] = useState(false);
  const [browseLibrary, setBrowseLibrary] = useState<"web"|"documents"|"resume">();
  const [startEntry, setStartEntry] = useState(false);
  const previousResume = useRef<string | undefined>(undefined);
  const prepDrafts = useRef(new Map<string,string>());
  const [prepChoices, setPrepChoices] = useState(()=>new Map<string, ReferenceChoice>());
  const [interviewJob, setInterviewJob] = useState<string>();
  const [editor, setEditor] = useState<"new" | Job>();
  const [manualDraft, keepManual] = useState<ManualDraft>();
  const addAction = useRef<HTMLButtonElement>(null);
  const [text, setText] = useState("");
  const [drafts, setDrafts] = useState<Partial<Record<Section, string>>>({});
  const [sending, setSending] = useState(false);
  const [looking, setLooking] = useState(false);
  const [hideTask, setHideTask] = useState(false);
  const active = useRef(false);
  const generation = useRef(0);
  const returning = useRef(false);
  const sent = useRef<{ id: string; input: string; section: Section } | null>(null);
  const task = data?.task;
  const latestJob = task?.job && data?.jobs.find(job => job.id === task.job?.id);
  const target = parseAddress(profile.base_url);
  const needsKey = onlyLocal || (!profile.has_key && !target?.local);
  const editing = editor && editor !== "new" ? editor : undefined;
  const busy = pending || looking || !!notice?.refresh || (!!editing && section==="jobs");

  function navigate(next: Section, home: HomePage = "") {
    arrange(false);
    if (location.hash !== (next === "home" ? home : "#" + next)) {
      history.pushState(null, "", address(next, home));
    }
    setSection(next);
    setLink(home);
    window.scrollTo(0, 0);
  }

  useEffect(() => {
    function follow() {
      if (importing || panel || looking || document.querySelector("dialog:modal")) {
        // 保护正在核对的表单及预览，浏览器回退不能把它们切到其他页面之下。
        history.replaceState(null, "", address(section, overview));
        return;
      }
      arrange(false);
      setSection(currentSection());
      setLink(location.hash);
    }
    window.addEventListener("popstate", follow);
    window.addEventListener("hashchange", follow);
    return () => {
      window.removeEventListener("popstate", follow);
      window.removeEventListener("hashchange", follow);
    };
  }, [editor, importing, panel, section, overview, looking]);

  useEffect(()=>{
    const area=page.current;
    if (!area || !opened || studying) return;
    const key=overview || section;
    area.scrollTop=offsets.current.get(key) ?? 0;
    const keep=()=>offsets.current.set(key,area.scrollTop);
    area.addEventListener("scroll",keep);
    return ()=>area.removeEventListener("scroll",keep);
  },[section,overview,opened,studying]);

  function today() { navigate("home", "#day-plan"); }
  function showImports() { navigate("home", "#imports"); }

  function prepare(target: Notebook) {
    setNotebook(target);
    navigate("prep");
  }

  async function run(action: () => Promise<WorkspaceData>, success?: string, assess = false) {
    if (active.current) return false;
    generation.current++;
    active.current = true;
    setPending(true);
    setNotice(undefined);
    try {
      const result = await action();
      setData(result);
      // 手动补记也可能需要选岗。进入核对时尚未新增或修改记录。
      const needsChoice = result.task?.status === "waiting" && result.task.id !== task?.id;
      if (success && !needsChoice) {
        setHideTask(true);
        setNotice({ message: success, assess });
      } else if (action !== api.workspace || (sent.current && result.task?.id === sent.current.id)) {
        setHideTask(false);
        const attempt = sent.current;
        if (attempt && result.task?.id === attempt.id && result.task.status === "completed") {
          if (attempt.section === "home") {
            setText(current => current.trim() === attempt.input ? "" : current);
          } else {
            setDrafts(current => current[attempt.section]?.trim() === attempt.input
              ? {...current,[attempt.section]:""} : current);
          }
          sent.current = null;
        }
      }
      return true;
    } catch (cause) {
      const reading = action === api.workspace;
      setNotice({
        message: errorMessage(cause, reading ? "无法读取工作台，请检查本机服务。" : "没有收到结果，请刷新核对后再继续。"),
        error: true,
        refresh: reading || !(cause instanceof ApiError) || [404, 409].includes(cause.status) || cause.status >= 500,
      });
      return false;
    } finally {
      setPending(false);
      active.current = false;
    }
  }

  useEffect(() => { void run(api.workspace); }, []);

  useEffect(() => {
    if (!data || welcome || importing || section === "interviews") return;
    let current = true;
    void schedule().then(value => { if (current) setRounds(value.rounds); })
      .catch(()=>{ if(current) setRounds(undefined); });
    return ()=>{ current=false; };
  }, [data, welcome, importing, section]);

  // 桌宠只交接本机记录的标识。打开详情不会保存、提交或调用模型。
  useEffect(() => {
    if (!data || panel || importing || editor || welcome) return;
    if (link === "#browser") setPanel({ kind: "pair" });
    else if (link.startsWith("#job=")) {
      const target = data.jobs.find(job => job.id === link.slice(5));
      if (target) setPanel({ kind: "detail", id: target.id });
      else setNotice({ message: "没有找到这条岗位，请刷新后核对。", error: true });
    } else return;
    setLink("");
    history.replaceState(null, "", address(section));
  }, [data, panel, importing, editor, section, link, welcome]);

  useEffect(() => {
    if (!data || panel || importing || section === "files" || section === "jobs" || section === "interviews") return;
    let live = true;
    setReadError(false);
    // 只有备面页会取上次发言摘录。首页和最近记录只用本机只读摘要。
    const read = section === "prep"
      ? prep.recent().then(({ items, categories }) => {
        if (live) { setProjects(items); setCategories(categories ?? []); }
      })
      : api.recent().then(({ items }) => { if (live) setRecent(items); });
    read.catch(() => {
      if (live) {
        setReadError(true);
        if (section === "prep") setProjects(undefined);
        else setRecent(undefined);
      }
    });
    return () => { live = false; };
  }, [data, panel, importing, section, reload]);

  useEffect(() => {
    const away = !!panel || !!editor || !!importing;
    let current = true;
    // 只读同步不占用操作锁。系统选择文件时 focus 可能早于 change，不能挡住随后上传。
    const sync = async () => {
      if (away || active.current || notice?.error) return;
      const seq = ++generation.current;
      try {
        const next = await api.workspace();
        if (current && seq === generation.current) setData(next);
      } catch {
        if (current && seq === generation.current)
          setNotice({ message: "暂时无法同步其他页面的进度，请刷新记录。", error: true, refresh: true });
      }
    };
    if (returning.current && !away) void sync();
    returning.current = away;
    window.addEventListener("focus", sync);
    return () => { current = false; window.removeEventListener("focus", sync); };
  }, [panel, editor, importing, notice?.error, section]);

  function showJob(id: string) { setPanel({ kind: "detail", id }); }
  function openRecent(item: ReadTarget, lookup?: { message: string; requestId: string }) {
    const revision = item.revision ?? undefined;
    if (item.kind === "file") {
      setOpenEntry({ id: item.id, revision });
      navigate("files");
    } else if (item.kind === "job") {
      setPanel({ kind: "detail", id: item.id, revision });
    } else if (item.kind === "project" || (item.kind === "question" && item.question_id)) {
      prepare({id: item.id, questionId: item.question_id, revision, lookup});
    }
  }
  function refresh() { void run(api.workspace); }

  function addJob() {
    setNotice(undefined);
    setEditor(current => current ?? "new");
    requestAnimationFrame(()=>page.current?.querySelector(".record-form")?.scrollIntoView({block:"nearest"}));
  }

  function suspendNew(draft?: ManualDraft) {
    if (active.current) return;
    keepManual(draft);
    setEditor(undefined);
    if (draft && !notice?.error) setNotice({message: "已收起，回到「继续新增投递」可接着填。刷新或关闭工作台后不保留。"});
    requestAnimationFrame(() => addAction.current?.focus());
  }

  async function uploadFiles(items: QueueItem[], saved: number, previousId?: string) {
    if (!data || busy || active.current || (previousId && items.length !== 1)) {
      return items.map(() => "请等当前操作结束后再保存。");
    }
    const results: Awaited<ReturnType<SaveQueue>> = [];
    let latest = data;
    const total = saved + items.length;
    let addedId: string | undefined;
    await run(async () => {
      for (const {file, kind} of items) {
        if (file.size > 20 * 1024 * 1024) {
          results.push("文件超过 20 MiB，请另选较小的文件。");
          continue;
        }
        try {
          // 一次只提交一份。只有从指定简历的「上传新版」进入时才续接版本。
          const next = await api.upload(kind, file, previousId);
          if (total === 1) {
            const added = next.files.filter(f => f.kind === kind && f.name === file.name &&
              !latest.files.some(old => old.id === f.id));
            if (added.length === 1) addedId = added[0].id;
          }
          latest = next;
          results.push(null);
        } catch (cause) {
          if (cause instanceof ApiError && [400,404,409,413,415,422].includes(cause.status)) {
            results.push(cause.message);
            continue;
          }
          results.push(undefined);
          while (results.length < items.length) results.push("尚未提交。");
          break;
        }
      }
      return latest;
    });
    if (!welcome && results.length === items.length && results.every(result => result === null)) {
      setFileQueue(undefined);
      if (section === "prep" && items[0].kind === "resume" && addedId) {
        setPrepResume(addedId);
      } else {
        setFileSummary(addedId);
        navigate("files");
        if (total > 1) setNotice({message: "已将 " + total + " 份文件按分类保存到资料库。", assess:true});
      }
    }
    return results;
  }

  async function send(message: string, revision: number) {
    const input = message.trim();
    if (!input || active.current || sending || needsKey || task?.status === "waiting" || task?.status === "running") return false;
    setSending(true);
    setHideTask(true);
    const id = crypto.randomUUID();
    sent.current = { id, input, section };
    try {
      const accepted = await run(() => api.submit(id, input, revision));
      if (accepted) navigate("jobs");
      return accepted;
    } finally { setSending(false); }
  }

  function closeEditor(snapshot?: WorkspaceData, message?: string) {
    setEditor(undefined);
    if (snapshot) setData(snapshot);
    if (message) {
      setHideTask(true);
      setNotice({ message });
    }
  }

  const changedAfterSubmission = task?.status === "completed" && task.job && task.job.revision !== latestJob?.revision;
  const showOutcome = task && !hideTask && !changedAfterSubmission && task.status !== "waiting" && task.status !== "running";
  const draft = data?.imports.find(item => !item.total || item.saved + (item.skipped ?? 0) < item.total);
  const hasJobs = !!data?.jobs.length;
  const submitted = data?.jobs.filter(job => job.submitted) ?? [];

  function pickup(kind:FileKind,previousId?:string) {
    previousResume.current = kind==="resume" ? previousId : undefined;
    const input = document.getElementById(kind+"-file") as HTMLInputElement | null;
    if (!input) return;
    input.multiple = !previousId && section !== "prep";
    input.click();
  }
  async function picked(kind:FileKind, files:File[], previousId?:string) {
    if (!files.length) return;
    if (files.length > 1 && !previousId) {
      setFileQueue({kind, files});
      setFileSummary(undefined);
      setNotice(undefined);
      navigate("files");
      return;
    }
    const [error] = await uploadFiles([{kind, file:files[0]}], 0, previousId);
    if (error !== null) setNotice({
      message:error || "未收到保存结果，请先刷新资料库核对。",
      error:true, refresh:!error,
    });
  }
  const startImport = () => { setImporting({}); window.scrollTo(0, 0); };
  function assessMaterials(batch?: string) {
    if (!onWelcome) return;
    setPanel(undefined);
    setWelcomeBatch(batch);
    setAssessExisting(true);
    setReviewMode("quick");
    setNotice(undefined);
    onWelcome(true);
    window.scrollTo(0, 0);
  }
  function leaveWelcome(receipt?: string, keepMode = false) {
    onWelcome?.(false);
    if (!keepMode) setReviewMode("quick");
    // 保存概况、整理备面、授权查阅是分别完成的操作。只同步真实结果。
    refreshGrant(n => n + 1);
    void run(api.workspace).then(ok => {
      if (ok && receipt) setNotice({message:receipt});
    });
  }
  function returnFromImport(id?: string) {
    setImporting(undefined);
    if (welcome) {
      if (id) setWelcomeBatch(id);
      window.scrollTo(0, 0);
    } else {
      setBatchSummary(id);
      navigate("jobs");
    }
    void run(api.workspace);
  }
  function prepareResume(id: string) {
    if (!data?.files.some(f => f.id === id && f.kind === "resume")) {
      setNotice({error:true, message:"找不到这版简历，请刷新记录后重新选择。", refresh:true});
      return;
    }
    leaveWelcome();
    setNotebook(undefined);
    setStartEntry(false);
    setPrepResume(id);
    navigate("prep");
  }
  function start(target: WelcomeTarget, browse?: "web"|"documents"|"resume", workbook?: File, entryId?: string, receipt?: string) {
    if (target === "excel") {
      setImporting({file:workbook});
      window.scrollTo(0, 0);
      return;
    }
    // 从资料库核对原件后重开引导，仍沿用本次选择。
    leaveWelcome(receipt, target === "files");
    if (target === "jobs") {
      const batch = data?.imports.find(item => item.id === welcomeBatch && item.saved > 0);
      setBatchSummary(batch?.id);
      navigate("jobs");
    } else if (target === "job") {
      navigate("jobs");
      addJob();
    } else if (target === "entry" || target === "prep") {
      setNotebook(target === "prep" && entryId ? {id:entryId} : undefined);
      setPrepResume(undefined);
      setStartEntry(target === "entry");
      navigate("prep");
    } else if (target === "control" || target === "knowledge") {
      navigate("home");
      setPanel({kind:target});
    } else if (target === "files") {
      setFileSummary(undefined);
      setBrowseLibrary(browse);
      navigate("files");
    } else if (target === "web") {
      setFileSummary(undefined);
      setStartWeb(true);
      navigate("files");
    } else if (target === "chat") {
      navigate("home");
      requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(".desk-prompt textarea")?.focus());
    } else {
      navigate("home");
    }
  }
  const retry = () => setReload(value => value + 1);
  const waiting = task?.status === "waiting" || task?.status === "running";
  const activity = {
    hints: useMemo(() => resumeHints(data?.files ?? []), [data?.files]),
    items: recent, error: readError, retry, open: openRecent, disabled: busy,
    draft, resumeImport: () => setImporting({ id: draft?.id }),
  };
  // 输入仅保留在对应入口的内存里。页间切换不转发原话，也不继承操作授权。
  const importedFile = data?.files.find(f=>f.id===fileSummary);
  const lastPrep = recent?.find(item=>item.kind==="project" || item.kind==="question");
  const projectCovers = lastPrep ? [{ name:lastPrep.kind==="project" ? lastPrep.title : lastPrep.subtitle, updated_at:lastPrep.at }] : projects;
  const openCalendar: NonNullable<DeskAssistantProps["onCalendar"]> = target => {
    setInterviewJob(undefined);
    setView({ day:target.date, week:target.week ?? true, id:target.id });
    setTarget(target);
    navigate("interviews");
  };
  const assistant = section !== "history" && !studying && !overview && !arranging ? (
    <Assistant entry={section === "files" ? "library" : section}
      onControl={() => setPanel({kind:"control"})} grantEpoch={grantEpoch}
      disabled={busy || (!!editor && section==="jobs")} onBusy={setLooking} open={openRecent}
      calendarView={section==="interviews" ? calendarView : undefined}
      onCalendar={openCalendar}
      input={section === "home" ? text : drafts[section] ?? ""}
      onInput={value => {
        if (section === "home") { setText(value); setHideTask(true); }
        else setDrafts(previous => ({...previous, [section]: value}));
      }}
      navigate={destination => {
        if (destination === "day-plan") today();
        else navigate(destination);
      }}
      record={{model:profile.model, host:needsKey ? "" : target?.host ?? profile.base_url,
        revision:profile.revision, disabled:sending || !!waiting || !!editor, submit:send}} />
  ) : undefined;

  return <>
    {importing && data && (
      <ImportPage initialId={importing.id} initialFile={importing.file} history={data.imports} profile={profile}
        onAssess={!onlyLocal && !welcome && onWelcome ? id=>{
          setImporting(undefined);
          assessMaterials(id);
          refresh();
        } : undefined}
        fromWelcome={welcome} onBack={returnFromImport} />
    )}
    {welcome && <div hidden={!!importing}>
      <Welcome busy={pending} disabled={busy || !data} start={start} assess={assessExisting}
        mode={reviewMode} onMode={setReviewMode}
        hasJobs={hasJobs} settings={onSettings} upload={uploadFiles}
        data={data} batchId={welcomeBatch} prepare={prepareResume}
        resumeExcel={id=>{setImporting({id}); window.scrollTo(0, 0);}}
        error={notice?.error ? notice.message : undefined}
        refresh={notice?.refresh ? refresh : undefined} />
    </div>}
    <div className={"desk open-desk"+(opened?" desk-open":"")+(studying?" desk-study":"")} hidden={!!importing || welcome}>
      <DeskHeader section={section} navigate={navigate} onSettings={onSettings}
        arranging={arranging} arrange={()=>{if (overview) navigate("home"); arrange(value=>!value);}}
        overview={today} onImport={showImports}
        onWelcome={onWelcome && (() => {
          if (!notice?.refresh) setNotice(undefined);
          setWelcomeBatch(undefined);
          setAssessExisting(false);
          onWelcome(true);
          window.scrollTo(0, 0);
        })}
        onKnowledge={() => setPanel({kind:"knowledge"})}
        onControl={() => setPanel({kind:"control"})}
        onPair={() => setPanel({kind:"pair"})} refresh={refresh} disabled={pending || looking} />
      {data && !overview && <Stationery section={section} jobs={data.jobs} files={data.files}
        projects={projectCovers} rounds={rounds} navigate={navigate}
        arranging={arranging} finish={()=>arrange(false)} disabled={pending || looking}/>}
      {(["resume", "material"] as const).map(kind => (
        <input key={kind} type="file" id={kind + "-file"} hidden
          accept=".pdf,.doc,.docx,.md,.txt,.png,.jpg,.jpeg" onChange={event => {
            void picked(kind, Array.from(event.target.files ?? []),previousResume.current);
            previousResume.current = undefined;
            event.target.value = "";
          }} />
      ))}
      <main className={"desk-paper paper-"+section} hidden={!opened} aria-label={title}>
        <header className="paper-top">
          <strong>{title}</strong>
          {overview === "#day-plan" && <TodayLabel />}
          <button className="quiet" disabled={looking} onClick={()=>navigate("home")}>收起 <Icon name="close" size={16}/></button>
        </header>
        <section ref={page} className={"desk-page page-" + section}>
        {notice && (
          <Notice error={notice.error}>
            <span>{notice.message}</span>
            {notice.assess && !onlyLocal && onWelcome && <button className="quiet" disabled={busy}
              onClick={()=>assessMaterials()}>评估已有资料</button>}
            {notice.refresh
              ? <button onClick={refresh} disabled={pending}>刷新记录</button>
              : <button className="quiet" aria-label="关闭通知" onClick={() => setNotice(undefined)}>
                  <Icon name="close" size={16} />
                </button>}
          </Notice>
        )}
        {!data && pending && <p role="status">正在打开工作台…</p>}
        {data && <>
          {overview === "#imports" && <DeskImports disabled={busy} pick={pickup} excel={startImport}
            web={()=>start("web")} draft={draft} resumeImport={activity.resumeImport} />}
          <Activity mode={overview === "#day-plan" ? "visible" : "hidden"}>
            <Today {...activity} jobs={data.jobs} rounds={rounds} onCalendar={openCalendar} pending={waiting} goJobs={() => navigate("jobs")}
              showJob={showJob} hiddenJob={hiddenJob} dismiss={dismissJob} />
          </Activity>
          {section === "history" && <DeskHistory {...activity} />}
          <Activity mode={section==="interviews"?"visible":"hidden"}>
            <Interviews jobs={data.jobs} jobId={interviewJob} onReviewActive={setReviewActive}
              files={data.files} showJob={showJob} onJobsChanged={refresh}
              deskTarget={calendarTarget} onView={setView} onSchedule={setRounds}
              showAll={() => setInterviewJob(undefined)} />
          </Activity>
          <Activity mode={section === "prep" && !notebook ? "visible" : "hidden"}>
            <PreparationPage items={projects} categories={categories}
              startEntry={startEntry} onEntryStarted={() => setStartEntry(false)}
              resumes={data.files.filter(f=>f.kind==="resume")} resumeId={prepResume}
              onUpload={()=>pickup("resume")} onResumeUsed={()=>setPrepResume(undefined)}
              changed={retry} error={readError}
              retry={retry} disabled={busy} open={(id,target) => prepare({id, ...target})} />
          </Activity>
          <Activity mode={section === "files" ? "visible" : "hidden"}>
            <section className="desk-files">
              {importedFile && <Notice>
                <span>{importedFile.kind==="resume" ? "简历" : "知识文档"} · {importedFile.name} · V{importedFile.version}</span>
                <button onClick={()=>{setOpenEntry({id:importedFile.id});setFileSummary(undefined);}}>核对并整理</button>
                {!onlyLocal && onWelcome && <button className="quiet" disabled={busy}
                  onClick={()=>{setFileSummary(undefined);assessMaterials();}}>评估已有资料</button>}
                <button className="quiet" onClick={()=>setFileSummary(undefined)}>跳过</button>
              </Notice>}
              {fileQueue && <FileQueue initial={fileQueue.files} kind={fileQueue.kind}
                openLibrary={()=>{setFileQueue(undefined);refresh();}}
                save={uploadFiles} busy={busy} cancel={()=>setFileQueue(undefined)}/>}
              <Library files={data.files} jobs={data.jobs} profile={profile}
                browse={browseLibrary} onBrowsed={()=>setBrowseLibrary(undefined)}
                startWeb={startWeb} onWebStarted={() => setStartWeb(false)}
                uploaded={importedFile} disabled={busy || !!fileQueue} onUpload={pickup}
                onPrepare={id=>{setFileSummary(undefined);setNotebook(undefined);navigate("prep");setPrepResume(id);}}
                refresh={() => void run(api.workspace, "已保存资料。", true)} first={openEntry}
                opened={() => setOpenEntry(undefined)} />
            </section>
          </Activity>
          <Activity mode={section === "jobs" ? "visible" : "hidden"}>
            <section className="desk-jobs">
              <div className="desk-heading">
                <div className="job-heading">
                  <h1>投递记录</h1>
                  {!!submitted.length && <p className="job-overview">
                    已投递 <strong>{submitted.length}</strong> 个岗位，涉及 <strong>{new Set(submitted.map(job => job.company.normalize("NFKC").trim().toLowerCase())).size}</strong> 家公司
                  </p>}
                </div>
                <div className="desk-actions">
                  <button disabled={busy || !!editor} aria-label="投递表" onClick={startImport}>
                    <Icon name="table" size={16} />导入投递表
                  </button>
                  <button disabled={busy || !!editor} onClick={() => setPanel({kind:"collect"})}>
                    <Icon name="bookmark" size={16} />收藏岗位
                  </button>
                  <button className="primary" ref={addAction} disabled={busy || !!editor} onClick={addJob}>
                    <Icon name="plus" size={16} />{manualDraft && !editor ? "继续新增投递" : "新增投递"}
                  </button>
                </div>
              </div>
              {task?.status === "running" && (
                <Notice>{task.message || "正在处理上一条记录。"}<button disabled={pending || !!editing} onClick={() => run(api.workspace)}>查看结果</button></Notice>
              )}
              {showOutcome && (
                <Notice error={["failed", "conflict", "needs_input"].includes(task.status)}>
                  <span>{task.message}{latestJob && <strong> {latestJob.company} · {latestJob.title}</strong>}</span>
                  <button className="quiet" aria-label="关闭提示" onClick={() => setHideTask(true)}><Icon name="close" /></button>
                </Notice>
              )}
              <fieldset disabled={busy}>
                {task?.status === "waiting" && <JobChoices key={task.id} task={task} run={run} files={data.files} />}
              </fieldset>
              {batchSummary && <ImportSummary batchId={batchSummary} refresh={refresh} close={()=>setBatchSummary(undefined)} />}
              <PendingApplications jobs={data.jobs} onOpen={showJob} disabled={busy || !!editor} />
              {draft && (
                <div className="import-draft">
                  <div className="row-title">
                    <strong>导入草稿</strong>
                    <small>{draft.name}{draft.sheet && ` · ${draft.sheet}`} · {draft.total
                      ? `还有 ${draft.total - draft.saved - (draft.skipped ?? 0)} 行未处理` : "待预览"}</small>
                  </div>
                  <button disabled={busy} onClick={() => setImporting({ id: draft.id })}>
                    继续核对<Icon name="arrow" size={16} />
                  </button>
                </div>
              )}
              {editor === "new" && (
                <fieldset disabled={busy}>
                  <JobForm run={run} files={data.files} initial={manualDraft} suspend={suspendNew}
                    cancel={() => { keepManual(undefined); setEditor(undefined); }} />
                </fieldset>
              )}
              {hasJobs && <JobList jobs={data.jobs} rounds={rounds} files={data.files} disabled={busy || !!editor} editing={editing}
                onOpen={job => showJob(job.id)}
                onExport={message => setNotice({ message })}
                onEdit={job => { setNotice(undefined); setEditor(job); }} onClose={closeEditor} />}
              {!data.jobs.length && !editor && <p className="empty">还没有投递记录。添加后，可以在这里查看和编辑投递信息。</p>}
              {data.leads.length > 0 && (
                <section className="import-leads">
                  <h3>公司线索 · {data.leads.length}</h3>
                  <p className="hint">尚无明确岗位，不计入投递数。</p>
                  <ul>
                    {data.leads.map(lead => (
                      <li key={lead.id}>
                        <strong>{lead.company}</strong>
                        <JobLink url={lead.url} />
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </section>
          </Activity>
          {notebook && <div className="desk-notebook" hidden={!studying}>
            <Prep key={JSON.stringify([notebook.id,notebook.questionId,notebook.materialId,notebook.lookup?.requestId])}
      drafts={prepDrafts.current} initialId={notebook.id} initialQuestion={notebook.questionId}
      initialMaterial={notebook.materialId}
      choices={prepChoices} choose={(key, choice) => setPrepChoices(previous => {
        const automatic = choice.source_ids === undefined && !choice.added_reference_id;
        if (automatic && !previous.has(key)) return previous;
        const next = new Map(previous);
        if (automatic) next.delete(key); else next.set(key, choice);
        return next;
      })}
      initialRevision={notebook.revision} initialMessage={notebook.lookup?.message ?? notebook.initialMessage}
      isActive={studying} lookupRequest={notebook.lookup?.requestId}
      files={data.files}
      documentAdded={file=>setData(current=>!current || current.files.some(f=>f.id===file.id)
        ? current : {...current, files:[file, ...current.files]})}
      changed={retry} close={()=>{setNotebook(undefined);retry();}} />
          </div>}
        </>}
        </section>
      </main>
      <div className="desk-prompt" hidden={!assistant}>
        {!opened && notice && <Notice error={notice.error}>{notice.message}
          {notice.refresh ? <button onClick={refresh}>刷新记录</button> :
            <button className="quiet" onClick={()=>setNotice(undefined)}>关闭</button>}</Notice>}
        {reviewing && <button className="quiet review-toggle" aria-expanded={showDeskChat}
          onClick={()=>setShowDeskChat(open=>!open)}>
          <Icon name="chat" size={15}/>{showDeskChat ? "收起书桌助手" : drafts.interviews ? "继续书桌对话" : "问书桌助手"}
        </button>}
        <div style={{display:reviewing && !showDeskChat ? "none" : "contents"}}>{assistant}</div>
        {!opened && !text && !arranging && <InterviewNudge rounds={rounds} onCalendar={openCalendar}
          disabled={busy} last={lastPrep} resume={openRecent}/>}
      </div>
      {!opened && !arranging && data && <footer className="desk-foot desk-shortcuts">
        <button disabled={looking} onClick={today}><Icon name="calendar" size={15} />今日计划</button>
        <button disabled={looking} onClick={showImports}><Icon name="upload" size={15} />导入资料</button>
        {draft && <button disabled={busy} onClick={activity.resumeImport} title={draft.name}>继续核对</button>}
      </footer>}
    </div>
    {panel?.kind === "pair" && <Pairing close={() => setPanel(undefined)} />}
    {panel?.kind === "control" && <DailyControl key={settings?.agent_mode+"-"+settings?.permission_revision+"-"+profile.revision}
      onKnowledge={()=>setPanel({kind:"knowledge"})} onClose={()=>setPanel(undefined)}
      onChange={()=>refreshGrant(n=>n+1)} />}
    {panel?.kind === "knowledge" && <AgentKnowledge onControl={()=>setPanel({kind:"control"})} close={()=>setPanel(undefined)}
      onAssess={!onlyLocal ? onWelcome && (() => assessMaterials()) : undefined}
      openQuestion={(id,questionId)=>{setPanel(undefined);prepare({id,questionId});}} />}
    {panel?.kind === "collect" && <SavePosition close={() => setPanel(undefined)}
      saved={id => { refresh(); showJob(id); }} />}
    {data && panel?.kind === "detail" && <Position key={panel.id} id={panel.id} profile={profile} rounds={rounds}
      openLibrary={() => {setPanel(undefined);navigate("files");}}
      initialRevision={panel.revision} files={data.files} refresh={refresh} close={() => setPanel(undefined)}
      interviews={() => {setPanel(undefined);navigate("interviews");setInterviewJob(panel.id);}}
      openEntry={entry => {setOpenEntry({id:entry.id});navigate("files");setPanel(undefined);}} />}
  </>;
}
