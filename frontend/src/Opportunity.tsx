import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, errorMessage, request, type FileItem, type Job, type Profile } from "./api";
import { Comparison } from "./Comparison";
import { Drawer, localTime, versionName } from "./Drawer";
import { JobResumeChoice, actualResumeHint } from "./JobResumeChoice";
import { JobLink } from "./ImportPage";
import { moment, type Round } from "./interviewApi";
import { upcomingRounds, useDeskTime } from "./InterviewNudge";
import { Icon, Notice } from "./ui";
import { linkedToJob, mergeFiles, type Catalog, type Entry, type Linked } from "./libraryApi";
import { resumeHints } from "./resumeHints";
import "./Opportunity.css";

const stages = {
  saved: "待投", active: "待核对", draft: "申请草稿", submitted: "已投", unknown: "进度未知",
};
type Item = Omit<Job, "stage"> & {
  stage: keyof typeof stages; has_jd: boolean; resume_id: string | null;
  entry_url: string | null; started_at: string | null; source?: string;
};
type Description = { jd: string | null; jd_at: string | null; jd_url: string | null };
type Detail = Item & Description;
type Action = "start" | "draft" | "cancel" | "submit" | "resume" | "jd";
const endpoint = "/pipeline/";
const fallback = "没有收到结果。请先刷新工作台，核对是否已保存。";
const label = (item: Item) => item.company + " · " + item.title;

export function SavePosition({ close, saved }: { close: () => void; saved: (id: string) => void }) {
  const [company, setCompany] = useState("");
  const [title, setTitle] = useState("");
  const [url, setUrl] = useState("");
  const [jd, setJd] = useState("");
  const [keep, setKeep] = useState(false);
  const [choices, setChoices] = useState<Item[]>([]);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const [operation, setOperation] = useState(() => crypto.randomUUID());
  const checking = choices.length > 0;
  async function save() {
    if (busy || blocked) return;
    setBusy(true);
    setError("");
    try {
      const result = await request<{item: Item} | {choices: Item[]}>(endpoint + "save", "POST", {
        operation_id: operation, company: company.trim(), title: title.trim(),
        url: url.trim() || null, jd: keep ? jd : null, ...(checking ? {
          candidates: choices.map(({id, revision}) => ({id, revision})),
          decision: selected === "new" ? "new" : "existing",
          job_id: selected === "new" ? undefined : selected,
        } : {}),
      });
      if ("choices" in result) {
        setChoices(result.choices);
        setSelected("");
      } else saved(result.item.id);
    } catch (e) {
      setError(errorMessage(e, fallback));
      if (e instanceof ApiError && e.status === 409) reset();
      if (!(e instanceof ApiError) || e.status >= 500) setBlocked(true);
    } finally {
      setBusy(false);
    }
  }
  function reset() {
    setChoices([]);
    setSelected("");
    setOperation(crypto.randomUUID());
  }
  return <Drawer close={close} locked={busy} title={checking ? "核对相似岗位" : "收藏岗位"} subtitle="投递记录">
    <form onSubmit={e => { e.preventDefault(); void save(); }}>
      <fieldset disabled={busy || blocked}>
        {checking ? <>
          <p>你准备收藏「{company} · {title}」。选已有岗位只补充缺少的链接或原文，保留当前进度。</p>
          {choices.map(item => <div key={item.id} className="panel-block pick">
            <label><input name="existing" type="radio" checked={selected === item.id} onChange={() => setSelected(item.id)} />
              <strong>{label(item)}</strong><span className="badge">{stages[item.stage]}</span></label>
            <small>{item.applied_on} {item.source}</small><JobLink url={item.url} full />
          </div>)}
          <label className="panel-check"><input name="existing" type="radio" checked={selected === "new"}
            onChange={() => setSelected("new")} />这是另一个岗位或批次，另存为待投</label>
        </> : <>
          <label className="field">公司名称<input autoFocus required maxLength={120} value={company} onChange={e => setCompany(e.target.value)} /></label>
          <label className="field">岗位名称<input required maxLength={4300} value={title} onChange={e => setTitle(e.target.value)} /></label>
          <label className="field">招聘链接（选填）<input type="url" maxLength={4096} placeholder="https://" value={url} onChange={e => setUrl(e.target.value)} /></label>
          <label className="panel-check"><input type="checkbox" checked={keep} onChange={e => setKeep(e.target.checked)} />同时将岗位原文保存在本机</label>
          {keep && <label className="field">岗位原文<textarea required rows={8} maxLength={12000} value={jd} onChange={e => setJd(e.target.value)} /></label>}
        </>}
      </fieldset>
      {error && <Notice error>{error}</Notice>}
      <div className="panel-actions">
        <button type="button" disabled={busy} onClick={checking && !blocked ? reset : close}>{checking && !blocked ? "返回修改" : "取消"}</button>
        <button className="primary" disabled={busy || blocked || (checking ? !selected :
          !company.trim() || !title.trim() || (keep && !jd.trim()))}>{checking ? "确认选择" : "保存到待投"}</button>
      </div>
    </form>
  </Drawer>;
}

const referenceTypes = { material:"知识文档", resume:"简历 · 仅作参考", note:"笔记", web:"博文链接" };
const normalize = (s:string) => s.normalize("NFKC").trim().toLowerCase();

function JobReferences({ item, files, busy, linked }: {
  item: Detail; files: FileItem[]; busy: (value:boolean) => void; linked: (entries:Linked[]) => void;
}) {
  const [catalog, setCatalog] = useState<Catalog>();
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [revision, reload] = useState(0);
  const pending = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    const {signal} = controller;
    void request<Catalog>("/library", "GET", undefined, signal)
      .then(data => { if (!signal.aborted) setCatalog(data); })
      .catch(e => { if (!signal.aborted) setError(errorMessage(e, "暂时无法读取资料库。")); });
    return () => controller.abort();
  }, [revision]);
  const versions = useMemo(() => new Map(files.map(file => [file.id,file.version])), [files]);
  const choices = useMemo(() => {
    if (!catalog) return [];
    const folders = new Map(catalog.folders.map(f => [f.id,f.name]));
    const hints = resumeHints(files);
    return mergeFiles(catalog,files)
      .filter(e => e.id !== item.resume_id && !e.job_ids.includes(item.id))
      .map(entry => {
        const version = versions.get(entry.id);
        const title = version ? versionName(entry.title,version) : entry.title;
        const detail = [referenceTypes[entry.kind], folders.get(entry.folder_id ?? ""), ...entry.tags].filter(Boolean).join(" · ")
          + (hints.get(entry.id) ?? "");
        return {entry,title,detail};
      });
  }, [catalog,files,versions,item.id,item.resume_id]);
  const term = normalize(query);
  const matches = choices.filter(c => !term || normalize(c.title + " " + c.detail).includes(term));
  async function attach(entry:Entry) {
    if (pending.current) return;
    pending.current = true;
    busy(true);
    try {
      const result = await request<{entries:Linked[]}>("/library/" + encodeURIComponent(entry.id) + "/jobs", "POST", {
        job_id:item.id, revision:entry.revision,
      });
      linked(result.entries.map(e => {
        const version = versions.get(e.id);
        return version ? {...e,title:versionName(e.title,version)} : e;
      }));
    } catch (e) {
      setError(e instanceof ApiError && e.status === 409 ? "资料已更新，请刷新后重新选择。" : errorMessage(e,fallback));
    } finally {
      pending.current = false;
      busy(false);
    }
  }
  if (error) return <div role="alert" className="panel-row">
    <p>{error}</p>
    <button type="button" onClick={() => {setCatalog(undefined);setError("");reload(n=>n+1);}}>刷新资料</button>
  </div>;
  if (!catalog) return <p role="status">正在读取资料库…</p>;
  if (!choices.length) return <p>没有其他可关联的资料。</p>;
  return <>
    <input type="search" autoFocus aria-label="搜索资料库" placeholder="搜名称、版本、目录或标签"
      value={query} onChange={e => setQuery(e.target.value)} />
    <div className="job-reference-options">
      {matches.map(({entry,title,detail}) => <div key={entry.id}>
        <span>{title}<small>{detail}</small></span>
        <button type="button" aria-label={"关联 " + title} onClick={() => void attach(entry)}>关联</button>
      </div>)}
      {!matches.length && <p>没有匹配的资料。</p>}
    </div>
  </>;
}

type Props = {
  id: string; close: () => void; profile: Profile; files: FileItem[]; refresh: () => void;
  initialRevision?: number;
  openEntry: (entry: Linked) => void;
  openLibrary: () => void;
  interviews?: () => void;
  rounds?: Round[];
};

export function Position({ id, initialRevision, close, profile, files, refresh, openEntry, openLibrary, interviews, rounds }: Props) {
  const [item, setItem] = useState<Detail>();
  const [view, setView] = useState<"overview" | "compare" | "jd" | "submit" | "resume">("overview");
  const [resume, setResume] = useState("");
  const [day, setDay] = useState("");
  const [jd, setJd] = useState("");
  const [source, setSource] = useState("");
  const [versions, setVersions] = useState<(Description & { revision: number })[]>();
  const [related, setRelated] = useState<Linked[] | null>();
  const [picking, setPicking] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [blocked, setBlocked] = useState(false);
  const [message, setMessage] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const resumes = files.filter(f => f.kind === "resume");
  const actual = resumes.find(f => f.id === item?.resume_id);
  const actualHint = actual && actualResumeHint(resumes,actual);
  const current = view === "overview";
  const now = useDeskTime();
  const next = useMemo(() => upcomingRounds(rounds, now).find(round => round.job_id === item?.id),
    [rounds, now, item?.id]);
  const reviewing = item?.stage === "active" || item?.stage === "draft";
  const back = () => { setView("overview"); setError(""); setVersions(undefined); };
  async function fetchDetail(revision?: number) {
    setError("");
    setVersions(undefined);
    try {
      const result = await request<Detail>(endpoint + id);
      if (revision !== undefined && revision !== result.revision) {
        setBlocked(true);
        setError("这条岗位已更新，请读取最新记录后核对。");
        return;
      }
      setItem(result);
      setBlocked(false);
      back();
    } catch (e) {
      setError(errorMessage(e, "读取岗位失败，请重新打开。"));
      setBlocked(true);
    }
  }
  useEffect(() => {
    void fetchDetail(initialRevision);
    void linkedToJob(id, files).then(setRelated).catch(() => setRelated(null));
  }, [id]);
  useEffect(() => { root.current?.closest("dialog")?.scrollTo(0, 0); }, [view]);
  async function change(action: Action, fields?: object) {
    if (!item || working || blocked) return;
    setWorking(true);
    setError("");
    setMessage("");
    try {
      await request(endpoint + id, "POST", {action, operation_id: crypto.randomUUID(), revision: item.revision, ...fields});
      refresh();
      await fetchDetail();
      setMessage(({start: "已记录开始申请，尚未计入已投。", draft: "已标为草稿，原站是否保留内容由网站决定。",
        cancel: "已回到待投清单。", resume: "已更新本次实际使用的版本。", submit: "已确认投递。",
        jd: "已在本机保存这版岗位原文。" })[action]);
    } catch (e) {
      setError(errorMessage(e, fallback));
      if (!(e instanceof ApiError) || [404, 409].includes(e.status) || e.status >= 500) setBlocked(true);
    } finally {
      setWorking(false);
    }
  }
  function start(next: typeof view) {
    setPicking(false);
    setError("");
    setMessage("");
    setView(next);
    setResume(item?.resume_id ?? "");
    setDay("");
    setJd(item?.jd ?? "");
    setSource(item?.jd_url ?? item?.url ?? "");
  }
  const readVersions = async () => {
    try {
      const response = await request<{versions: (Description & {revision: number})[]}>(endpoint + id + "/descriptions");
      setVersions(response.versions);
    } catch (e) { setError(errorMessage(e, "无法读取历史原文。")); }
  };
  return <Drawer title={item?.title ?? "岗位详情"} subtitle={item?.company} close={close} locked={working}>
    <div ref={root}>
      {!current && view !== "compare" && !blocked && <button className="quiet" disabled={working} onClick={back}><Icon name="back" />返回详情</button>}
      {error && <Notice error>{error}{blocked && <button onClick={() => { void fetchDetail(); refresh(); }}>读取最新记录</button>}</Notice>}
      {message && !error && <Notice>{message}</Notice>}
      {!item && !error && <p>正在读取岗位…</p>}
      {item && <fieldset disabled={working || blocked}>
        {current && <>
          <section className="panel-block progression">
            <div className="panel-row"><h3>{stages[item.stage]}</h3>{item.applied_on && <time>{item.applied_on}</time>}</div>
            {(next || interviews) && <div className="panel-row">
              {next && <strong>{next.label || "面试"} · <time dateTime={next.start}>{moment(next.start)}</time></strong>}
              {interviews && <button className="inline-doc" onClick={interviews}>面试安排与复盘<Icon name="right" /></button>}
            </div>}
            {item.started_at && reviewing && <small>开始记录于 {localTime(item.started_at)}</small>}
            {item.stage === "active" && <p>请核对申请是否已提交。</p>}
            {item.stage === "draft" && <p>请到原网站查看草稿能否继续填写。</p>}
            {item.url && <JobLink url={item.url} full />}
            {item.entry_url && item.entry_url !== item.url && <p>申请入口 <JobLink url={item.entry_url} full /></p>}
            {!item.submitted && <div className="panel-actions">
              {item.stage !== "active" && <button onClick={() => change("start", item.entry_url ? {entry_url:item.entry_url} : {})}>记录开始申请</button>}
              {item.stage !== "draft" && <button onClick={() => change("draft", item.entry_url ? {entry_url:item.entry_url} : {})}>标为申请草稿</button>}
              {reviewing && <button onClick={() => change("cancel")}>还没投，回到待投</button>}
              <button className="primary" onClick={() => start("submit")}>我已投递</button>
            </div>}
          </section>
          {item.submitted && <section className="panel-block">
            <div className="panel-row">
              <h3>实际投递的简历</h3>
              {!!resumes.length && <button onClick={() => start("resume")}>{item.resume_id ? "更改版本" : "关联版本"}</button>}
            </div>
            {actual ? <>
              <a className="job-actual" href={api.download(actual.id)} download={actual.name}>
                <Icon name="download" />{versionName(actual.name,actual.version)}
              </a>
              {actualHint && <small className="job-resume-hint">{actualHint}</small>}
            </> : <p>{item.resume_id ? "原版本暂不可用，已保留关联。" : "暂未记录。"}</p>}
          </section>}
          <section className="panel-block">
            <div className="panel-row"><h3>岗位描述</h3><button className="primary" onClick={() => start("compare")}>对照简历<Icon name="arrow" size={15} /></button></div>
            {item.jd ? <>
              <p className="raw-description">{item.jd}</p>
              <small>保留于 {item.jd_at && localTime(item.jd_at)}</small>
              {item.jd_url && item.jd_url !== item.url && item.jd_url !== item.entry_url &&
                <p>原文来源 <JobLink url={item.jd_url} full /></p>}
            </> : <p>对照简历时可以临时粘贴岗位原文。</p>}
            <div className="panel-actions">
              <button onClick={() => start("jd")}>{item.jd ? "保存新版本" : "添加岗位原文"}</button>
              {item.jd && <button onClick={() => versions ? setVersions(undefined) : readVersions()}>{versions ? "收起版本" : "查看历史版本"}</button>}
            </div>
            {versions?.map(v => <details key={v.revision}><summary>{v.jd_at && localTime(v.jd_at)}</summary>
              <JobLink url={v.jd_url} full /><p className="raw-description">{v.jd}</p></details>)}
          </section>
          <section className="panel-block job-materials" aria-label="关联资料">
            <div className="panel-row">
              <h3>关联资料</h3>
              <button type="button" disabled={related === undefined} aria-expanded={picking} onClick={() => setPicking(!picking)}>
                {picking ? "取消" : "从资料库关联"}
              </button>
              <button className="inline-doc" onClick={openLibrary}>去资料库<Icon name="right" size={16}/></button>
            </div>
            {picking ? <JobReferences item={item} files={files} busy={setWorking}
              linked={entries => {setRelated(entries);setPicking(false);}} /> : <>
              {related === null && <p>关联资料加载失败，请重新打开。</p>}
              {related?.map(entry => <button key={entry.id} className="inline-doc" onClick={() => openEntry(entry)}>
                <Icon name="folder" /><span>{entry.title}
                  {resumes.some(file => file.id === entry.id) && entry.id !== item.resume_id && <small> · 仅作参考</small>}
                </span><Icon name="right" />
              </button>)}
              {related?.length === 0 && <p>还没有为这个岗位关联参考资料。</p>}
            </>}
          </section>
        </>}
        {view === "compare" && <Comparison jobId={item.id} company={item.company} title={item.title} jd={item.jd ?? ""}
          resumes={resumes} profile={profile} onClose={back} onBusyChange={setWorking} />}
        {view === "jd" && <form onSubmit={e => { e.preventDefault(); void change("jd", {jd, jd_url: source.trim() || null}); }}>
          <label className="field">岗位原文<textarea autoFocus rows={14} value={jd} maxLength={12000} onChange={e => setJd(e.target.value)} /></label>
          <label className="field">原文来源（选填）<input type="url" maxLength={4096} value={source} onChange={e => setSource(e.target.value)} /></label>
          {item.jd && <p className="hint">保存后仍可查看旧版本。</p>}
          <div className="panel-actions"><button type="button" onClick={back}>取消</button>
            <button className="primary" disabled={!jd.trim()}>确认保留原文</button></div>
        </form>}
        {(view === "submit" || view === "resume") && <>
          <h3 className="panel-title">{view === "submit" ? "确认已向这个岗位提交申请" : "核对实际使用的版本"}</h3>
          <p>{label(item)}</p><JobLink url={item.url} full />
          {view === "submit" && <label className="field">投递日期（选填）<input type="date" value={day} onChange={e => setDay(e.target.value)} /></label>}
          <JobResumeChoice files={resumes} value={resume} change={setResume}/>
          {view === "resume" && resume !== (item.resume_id ?? "") && <p className="hint">
            {resume ? "只调整本次投递的关联，资料库原件保留。" : "保存后将解除本次关联，资料库原件保留。"}
          </p>}
          <div className="panel-actions"><button onClick={back}>取消</button>
            <button className="primary" disabled={view === "resume" && resume === (item.resume_id ?? "")}
              onClick={() => view === "submit" ? change("submit", {resume_id:resume || null, applied_on:day || null}) :
              change("resume", {resume_id:resume || null})}>{view === "submit" ? "确认已投" : "保存版本关联"}</button>
          </div>
        </>}
      </fieldset>}
    </div>
  </Drawer>;
}

export function PendingApplications({ jobs, onOpen, disabled }: { jobs: Job[]; onOpen: (id: string) => void; disabled: boolean }) {
  const pending = jobs.filter(job => job.stage === "active");
  const drafts = jobs.filter(job => job.stage === "draft");
  if (!pending.length && !drafts.length) return null;
  if (pending.length + drafts.length === 1) {
    const job = pending[0] ?? drafts[0];
    return <button className="pending-applications desk-text" disabled={disabled} onClick={()=>onOpen(job.id)}>
      <Icon name={pending.length ? "clock" : "edit"} size={16}/>
      <span>{job.company} · {job.title}</span>
      <strong>{pending.length ? "核对是否已投" : "继续申请"}</strong>
      <Icon name="right" size={15}/>
    </button>;
  }
  const summary = [
    pending.length && pending.length+" 条申请待核对",
    drafts.length && drafts.length+" 份申请草稿",
  ].filter(Boolean).join(" · ");
  return <details className="pending-applications">
    <summary>{summary}</summary>
    <p>确认已投前，这些申请都算待投。</p>
    {[...pending, ...drafts].map(job => <button key={job.id} disabled={disabled} onClick={() => onOpen(job.id)}>
      <strong>{job.company} · {job.title}</strong>
      <small>{job.url}</small><span>{job.stage === "draft" ? "草稿" : "核对结果"} <Icon name="right" size={14}/></span>
    </button>)}
  </details>;
}
