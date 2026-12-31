import { useEffect, useRef, useState } from "react";
import { request, type WorkspaceData } from "./api";
import { useOnlyLocal } from "./AgentMode";
import type { SaveQueue } from "./FileQueue";
import type { Section } from "./LibraryRows";
import { WelcomeLink } from "./WelcomeLink";
import { WelcomeReview } from "./WelcomeReview";
import type { ReviewMode } from "./intakeApi";
import { acceptedFiles, prepareFile, type Category, type WelcomeFile } from "./welcomeFiles";
import { Companion, Header, Icon, Notice } from "./ui";
import { FeedbackLinks } from "./Feedback";
import "./Welcome.css";

export type WelcomeTarget = "job" | "entry" | "chat" | "excel" | "web" | "files" | "jobs" | "later"
  | "prep" | "control" | "knowledge";
type Props = {
  busy: boolean;
  disabled: boolean;
  hasJobs: boolean;
  start: (next: WelcomeTarget, browse?: Section, workbook?: File, entryId?: string, receipt?: string) => void;
  data?: WorkspaceData;
  assess?: boolean;
  mode: ReviewMode;
  onMode: (mode: ReviewMode) => void;
  batchId?: string;
  resumeExcel: (id: string) => void;
  prepare: (id: string) => void;
  settings: () => void;
  upload: SaveQueue;
  error?: string;
  refresh?: () => void;
};

export function Welcome({ busy, disabled, hasJobs, start, settings, upload, error, refresh,
  data, batchId, resumeExcel, prepare, mode, onMode, assess = false }: Props) {
  const onlyLocal = useOnlyLocal();
  const [bringing, setBringing] = useState(true);
  const [reviewPage, setReviewing] = useState<"direct" | "import" | null>(assess ? "direct" : null);
  const reviewing = onlyLocal ? null : reviewPage;
  const [addingLink, setAddingLink] = useState(false);
  const [savingLink, setSavingLink] = useState(false);
  const [link, setLink] = useState("");
  const [extra, setExtra] = useState({web:0, notes:0});
  const [rows, setRows] = useState<WelcomeFile[]>([]);
  const [saved, setSaved] = useState(0);
  const [progress, setProgress] = useState("");
  const [dragging, setDragging] = useState(false);
  const nextId = useRef(0);
  const input = useRef<HTMLInputElement>(null);
  const replacement = useRef<number | undefined>(undefined);
  const localBusy = !!progress || savingLink;
  const locked = busy || localBusy;
  const unavailable = disabled || locked;
  const batch = data?.imports.find(item => batchId ? item.id === batchId :
    !item.total || item.saved + (item.skipped ?? 0) < item.total);
  const unfinished = batch && (!batch.total || batch.saved + (batch.skipped ?? 0) < batch.total);

  // 工作台摘要已有文件和岗位。自建笔记及链接只取本机目录，不读正文。
  useEffect(() => {
    if (!bringing || reviewing || addingLink) return;
    const abort = new AbortController();
    void request<{items: {type:string}[]}>("/intake/catalog", "GET", undefined, abort.signal)
      .then(({items}) => {
        if (!abort.signal.aborted) setExtra({
          web: items.filter(item => item.type === "web").length,
          notes: items.filter(item => item.type === "note").length,
        });
      }).catch(() => { /* 本机目录暂时不可用时仍可添加文件。 */ });
    return () => abort.abort();
  }, [bringing, reviewing, addingLink]);

  const versions = data?.files.filter(file => file.kind === "resume").length ?? 0;
  const documents = (data?.files.length ?? 0) - versions + extra.notes;
  const jobs = data?.jobs.length ?? 0;
  const counts = [versions && versions + " 版简历", documents && documents + " 份文档",
    jobs && jobs + " 个岗位", extra.web && extra.web + " 条链接"].filter(Boolean).join("、");
  const workbook = rows.find(row => row.category === "excel" && !row.blocked);
  const pending = rows.filter(row => row.category !== "excel" && !row.blocked);
  const blocked = rows.some(row => row.blocked);
  const hasData = !!(counts || link || saved);
  const canContinue = !!data && !unavailable && !!(pending.length || workbook || hasData || onlyLocal);
  const action = workbook ? pending.length ? "保存并核对投递表" : "核对投递表"
    : pending.length ? blocked ? "保存可用文件" : onlyLocal ? "保存并进入书桌" : "保存并和助手聊聊"
    : onlyLocal ? "进入书桌" : blocked ? "用已保存的资料继续" : "和助手聊聊";

  function review(show:boolean) {
    setReviewing(show ? "import" : null);
    window.scrollTo(0, 0);
  }
  function choose(id?:number) {
    if (!input.current) return;
    replacement.current = id;
    input.current.multiple = id === undefined;
    input.current.click();
  }
  async function add(files: File[], replaceId?:number) {
    if (unavailable || !files.length) return;
    setProgress("正在本机分辨文件…");
    try {
      const added = await Promise.all(files.map(file => prepareFile(file, nextId.current++)));
      setRows(current => replaceId === undefined ? [...current, ...added]
        : current.map(row => row.id === replaceId ? added[0] : row));
    } finally {
      setProgress("");
    }
  }
  async function proceed(saveOnly = false) {
    if (!canContinue) return;
    let remaining = rows;
    if (pending.length) {
      setProgress("正在保存到本机…");
      let results: Awaited<ReturnType<SaveQueue>>;
      try {
        results = await upload(pending.map(({file, category}) =>
          ({file, kind: category === "resume" ? "resume" : "material"})), saved);
      } catch {
        results = [];
      }
      const rejected = new Map<number, WelcomeFile>();
      pending.forEach((row, index) => {
        const result = results[index];
        if (result !== null) rejected.set(row.id, result === undefined
          ? {...row, blocked:true, uncertain:true, error:"未收到保存结果，请先到资料库核对。"}
          : {...row, error:result});
      });
      // 已保存的文件和回执不明的文件都不能随重试再次提交。
      remaining = rows.filter(row => row.blocked || row.category === "excel" || rejected.has(row.id))
        .map(row => rejected.get(row.id) ?? row);
      setSaved(previous => previous + pending.length - rejected.size);
      setRows(remaining);
      setProgress("");
      if (rejected.size || saveOnly) return;
    }
    if (workbook) {
      setRows(remaining.filter(row => row.id !== workbook.id));
      start("excel", undefined, workbook.file);
    } else if (!pending.length || !remaining.length) {
      if (onlyLocal) {
        const receipt = pending.length ? "已在本机保存 " + pending.length + " 份文件。" : undefined;
        start("later", undefined, undefined, undefined, receipt);
      } else {
        review(true);
      }
    }
  }
  const scratch = [
    {target: "job", icon: "briefcase", label: hasJobs ? "记录一份投递" : "记录第一份投递",
      hint: "填公司和岗位，跟进面试进度"},
    {target: "entry", icon: "book", label: "开始备面", hint: "写下经历或想练的题目"},
    {target: "chat", icon: "chat", label: "和助手聊聊", hint: "说说你的计划，或问一个问题"},
  ] as const;

  return <>
  <div className="welcome" hidden={!!reviewing && !!data}>
    <Header>
      <FeedbackLinks />
      {!onlyLocal && <button className="quiet" disabled={locked} onClick={settings}>
        <Icon name="back" size={16} />返回模型设置
      </button>}
    </Header>
    <main className={"welcome-main" + (bringing ? " welcome-import" : "")}>
      <div className="intro-title">
        <h1>想从哪里开始？</h1>
        <Companion className="intro-companion" size={62} />
      </div>
      <div className="welcome-options" role="group" aria-label="选择起点">
        <button aria-pressed={bringing} disabled={locked} onClick={() => setBringing(true)}>导入已有资料</button>
        <button aria-pressed={!bringing} disabled={locked} onClick={() => setBringing(false)}>从头开始</button>
      </div>
      {!bringing && <div className="welcome-choices">
        {scratch.filter(item=>!onlyLocal || item.target!=="chat").map(({target, icon, label, hint}) =>
          <button key={target} aria-label={label} disabled={disabled} onClick={() => start(target)}>
            <span className="welcome-glyph" data-target={target}><Icon name={icon} size={21} /></span>
            <span className="welcome-label"><strong>{label}</strong><small>{hint}</small></span>
            <Icon name="right" size={16} />
          </button>
        )}
      </div>}
      {addingLink && <div hidden={!bringing}>
        <WelcomeLink disabled={disabled} onBusy={setSavingLink} cancel={()=>setAddingLink(false)}
          saved={entry => {
            setAddingLink(false);
            setLink(entry.title);
            window.scrollTo(0, 0);
          }}/>
      </div>}
      {bringing && !addingLink && <section className="welcome-drop" aria-label="一起导入" aria-busy={localBusy}
        onDragOver={event=>{
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          if (!unavailable) setDragging(true);
        }}
        onDragLeave={event=>{
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
        }}
        onDrop={event=>{
          event.preventDefault();
          setDragging(false);
          void add(Array.from(event.dataTransfer.files));
        }}>
        {onlyLocal ? <p className="welcome-intent">文件保存在本机。投递表可以先核对，再保存选中的记录。</p> : !reviewing && <>
          <p className="welcome-intent">导入后，我们一起聊聊近况，再由你决定让我记住什么。</p>
          <div className="welcome-depth" role="radiogroup" aria-label="了解程度">
            {(["quick","deep"] as const).map(value => <label key={value}>
              <input type="radio" name="welcome-depth" value={value} checked={mode===value}
                disabled={locked} onChange={()=>onMode(value)}/>
              {value==="quick" ? "快速了解" : "深入了解"}
            </label>)}
          </div>
        </>}
        <input type="file" ref={input} hidden multiple accept={acceptedFiles}
          onChange={e=>{
            void add(Array.from(e.target.files ?? []), replacement.current);
            e.target.value = "";
          }}/>
        <button className="welcome-picker" data-drag={dragging || undefined} data-small={!!rows.length || undefined}
          disabled={unavailable} onClick={()=>choose()} aria-label={rows.length ? "继续添加" : "选择文件"}>
          <Icon name={rows.length ? "plus" : "upload"} size={rows.length ? 18 : 23}/>
          {rows.length ? "继续添加文件或拖到这里" : <>
            <strong>选择文件，或拖到这里</strong>
            <span>简历、笔记、投递表可以一起放进来</span>
            <small>PDF、Word、Markdown、TXT、图片、XMind、.xlsx</small>
          </>}
        </button>
        <div className="welcome-drop-tools">
          <span role="status">{progress || (rows.length ? "已选 " + rows.length + " 份" : "")}</span>
          <button type="button" className="quiet" disabled={unavailable} onClick={()=>setAddingLink(true)}>
            <Icon name="link" size={15}/>添加链接
          </button>
        </div>
        {!!rows.length && <>
          <ul className="welcome-files" aria-label="待导入文件">
            {rows.map(row => <li key={row.id} data-error={!!row.error || undefined}>
              <div className="welcome-file">
                <Icon name={row.category === "excel" ? "table" : row.category === "resume" ? "resume" : "file"} size={17}/>
                <span title={row.file.name}>{row.file.name}</span>
                {row.blocked ? <small>{row.uncertain ? "待核对" : "未保存"}</small>
                  : <select aria-label={row.file.name + " 的分类"} title="调整分类" disabled={unavailable}
                    value={row.category} onChange={event=>{
                      const category = event.target.value as Category;
                      setRows(rows.map(item=>item.id === row.id ? {...item, category} : item));
                    }}>
                    {/\.xlsx$/i.test(row.file.name) ? <>
                      <option value="excel">投递表</option>
                      <option value="material">知识文档</option>
                    </> : <>
                      {!/\.xmind$/i.test(row.file.name) && <option value="resume">简历</option>}
                      <option value="note">笔记</option>
                      <option value="material">其他资料</option>
                    </>}
                  </select>}
                <button className="quiet" aria-label={"移除 " + row.file.name} title="移除" disabled={unavailable}
                  onClick={()=>setRows(rows.filter(item=>item.id!==row.id))}><Icon name="close" size={17}/></button>
              </div>
              {row.error && <div className="welcome-file-error" role="alert">
                <span>{row.error}</span>
                {row.uncertain ? <button className="quiet" disabled={locked}
                  onClick={()=>start("files",row.category === "resume" ? "resume" : "documents")}>去核对</button>
                  : <button className="quiet" disabled={unavailable} onClick={()=>choose(row.id)}>换文件</button>}
              </div>}
            </li>)}
          </ul>
          {!onlyLocal && pending.some(row=>/\.(png|jpg|jpeg|doc)$/i.test(row.file.name)) &&
            <small>图片和旧版 .doc 只保存原件。要让助手读正文，请换成可复制文字的 PDF 或 .docx。</small>}
        </>}
        {!!saved && <div className="welcome-progress" role="status">
          <Icon name="check" size={16}/><span>本次已保存 {saved} 份文件</span>
          <button className="quiet" disabled={locked} onClick={()=>start("files")}>查看资料库</button>
        </div>}
        {!!link && <div className="welcome-progress" role="status">
          <Icon name="check" size={16}/><span title={link}>已保存链接「{link}」</span>
        </div>}
        {batch && <div className="welcome-progress">
          <Icon name="table" size={16}/><span title={batch.name}>{batch.name}</span>
          <small>{batch.saved ? "已保存 " + batch.saved + " 行" : unfinished ? "待核对" : "已核对"}</small>
          {unfinished && <button className="quiet" disabled={unavailable} onClick={()=>resumeExcel(batch.id)}>继续核对</button>}
        </div>}
        {counts && <p className="welcome-total">本机已有{counts}。</p>}
      </section>}
      {error && <Notice error>{error}{refresh && <button onClick={refresh} disabled={busy}>刷新记录</button>}</Notice>}
      {(!bringing || !addingLink) && <footer>
        {bringing && pending.length && !workbook && !blocked
          ? <button className="quiet" disabled={!canContinue} onClick={()=>void proceed(true)}>只保存文件</button>
          : (!onlyLocal || !bringing || workbook || pending.length > 0) &&
            <button className="quiet" disabled={locked} onClick={() => start("later")}>稍后再说</button>}
        {bringing && (onlyLocal || pending.length > 0 || workbook || hasData) &&
          <button className="primary" disabled={!canContinue} onClick={()=>void proceed()}>
            {action}<Icon name="arrow" size={16}/>
          </button>}
      </footer>}
    </main>
  </div>
  {reviewing && data && <WelcomeReview data={data} start={start} prepare={prepare}
    mode={mode} onMode={reviewing==="direct" ? onMode : undefined}
    back={()=>review(false)} batchId={batchId}/>}
  </>;
}
