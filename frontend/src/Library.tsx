import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, ApiError, errorMessage, parseAddress, request, type FileItem, type FileKind, type Job, type Profile } from "./api";
import { Drawer, localTime, versionName } from "./Drawer";
import { JobLink } from "./ImportPage";
import { emptyEntry, kinds, mergeFiles, type Catalog, type Entry, type Folder } from "./libraryApi";
import { Icon, Notice } from "./ui";
import { MarkdownFile } from "./MarkdownFile";
import { NoteOutline } from "./NoteOutline";
import { WebExtract } from "./WebExtract";
import { documentSection, LibraryRows, type Section } from "./LibraryRows";
import { Picker } from "./Picker";
import { positions } from "./RoundJobPicker";
import { resumeHints, resumeSeries } from "./resumeHints";
import "./Library.css";

type Props = {
  assistant?: ReactNode;
  startWeb?: boolean;
  onWebStarted?: () => void;
  browse?: Section;
  onBrowsed?: () => void;
  files: FileItem[]; jobs: Job[]; profile: Profile;
  first?: { id: string; revision?: number }; opened: () => void; refresh: () => void;
  disabled?: boolean; uploaded?: FileItem;
  onPrepare: (resumeId: string) => void;
  onUpload: (kind: FileKind, previousId?: string) => void;
};
type Suggestion = { folder: string | null; tags: string[]; related: string[]; reason: string };
const errText = "未收到保存结果，请先重新打开资料核对。";
const actions = {note:"新建笔记", web:"添加链接"};
const unique = (values: string[]) => Array.from(new Set(values));
export const splitTags = (value: string) => unique(value.split(/[,，]/).map(x => x.trim()).filter(Boolean));
const key = (value: string) => value.normalize("NFKC").toLowerCase().trim();

export function webTitle(raw: string | null) {
  if (!raw) return "";
  try {
    const url = new URL(raw);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return "";
    return (url.host + (url.pathname === "/" ? "" : url.pathname)).slice(0,255);
  } catch { return ""; }
}

export function saveEntry(entry:Entry, saveBody:boolean) {
  const { id, updated_at: _time, ...fields } = entry;
  return request<Entry>("/library/"+id,"PUT",{
    ...fields, keep_body:entry.kind==="web" && saveBody,
    body:entry.kind==="web" && !saveBody ? "" : entry.body,
  });
}

type LinkChoice = { id:string; name:string; detail?:string|null; keywords?:string|null };

function ChooseLinks({ choices, values, set }: { choices:LinkChoice[]; values:string[]; set:(ids:string[])=>void }) {
  const [query, search] = useState("");
  const [limit, show] = useState(80);
  const words = key(query).split(/\s+/);
  const options = !words[0] ? choices : choices.filter(c => {
    const text = key([c.name,c.detail,c.keywords].join(" "));
    return words.every(word=>text.includes(word));
  });
  return <div className="related-options">
    {(choices.length > 6 || query) && <input type="search" placeholder="搜索名称或日期" aria-label="查找关联项"
      value={query} onChange={e => {search(e.target.value);show(80);}}/>}
    {options.slice(0,limit).map(c => <label className="panel-check" key={c.id}>
      <input type="checkbox" checked={values.includes(c.id)}
        onChange={e=>set(e.target.checked ? [...values,c.id] : values.filter(id => id !== c.id))} />
      <span>{c.name}{c.detail && <small>{c.detail}</small>}</span>
    </label>)}
    {!options.length && <p>暂无匹配项</p>}
    {options.length > limit && <button type="button" className="quiet" onClick={()=>show(limit+80)}>显示更多</button>}
  </div>;
}

function EntryEditor({ initial, entries, folders, jobs, files, profile, close, saved, editMarkdown, reload }:
  Pick<Props,"jobs"|"files"|"profile"> & {initial: Entry; entries: Entry[]; folders: Folder[];
  close:()=>void; saved:()=>void; editMarkdown:(text:string)=>void;
  reload:(catalog:Catalog,item:Entry)=>void }) {
  const [entry, setEntry] = useState(initial);
  const [tags, setTags] = useState(initial.tags.join("，"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saveBody, setSaveBody] = useState(!!initial.body);
  const [history, setHistory] = useState<Entry[]>();
  const [needsCheck, setNeedsCheck] = useState(false);
  const [latest, setLatest] = useState<{catalog:Catalog;row:Entry}>();
  const [suggestion, setSuggestion] = useState<Suggestion>();
  const [excerpt, setExcerpt] = useState("");
  const [sendFolders, setSendFolders] = useState(false);
  const [selected, select] = useState<string[]>([]);
  const [organizing, setOrganizing] = useState(false);
  const file = files.find(f => f.id === entry.id);
  const link = entry.kind === "web";
  const name = link ? webTitle(entry.url) : "";
  const canSave = !busy && !needsCheck && (link ? !!name && (!saveBody || !!entry.body.trim()) : !!entry.title.trim());
  const roles = useMemo(()=>positions(jobs).map(({job,detail})=>({
    id:job.id, name:job.company+" · "+job.title, detail, keywords:job.url,
  })),[jobs]);
  const related = useMemo(()=>{
    const versions = new Map(files.map(f=>[f.id,f]));
    const folderNames = new Map(folders.map(f=>[f.id,f.name]));
    const hints = resumeHints(files);
    return entries.filter(e => e.id !== entry.id).map(e => {
      const original = versions.get(e.id);
      // 仅 name 参与用户批准的目录建议。目录、版本组提示和日期只在本机区分候选。
      const name = original ? versionName(e.title, original.version) : e.title;
      const detail = [kinds[e.kind],e.folder_id && folderNames.get(e.folder_id),!original && "V"+e.revision,
        hints.get(e.id)?.replace(/^ · /,"") || localTime(original?.created_at ?? e.updated_at)].filter(Boolean).join(" · ");
      return {id:e.id,name,detail};
    });
  },[entries,files,folders,entry.id]);
  const names = related.filter(c=>selected.includes(c.id)).map(c=>c.name);
  const update = (fields: Partial<Entry>) => { setEntry(current=>({...current,...fields})); setError(""); };
  const visibleTitle = file ? versionName(file.name,file.version) : initial.revision ? kinds[entry.kind] : actions[entry.kind as "web"|"note"];
  const dirty = tags !== initial.tags.join("，") || JSON.stringify(entry) !== JSON.stringify(initial) ||
    (link && saveBody !== !!initial.body);
  const cancel = () => { if (!dirty || window.confirm("关闭后将放弃本次未保存的改动，确认关闭？")) close(); };
  const scope = JSON.stringify([entry.title,excerpt,sendFolders,sendFolders ? folders : [],selected,names,profile.revision]);
  useEffect(()=>setSuggestion(undefined),[scope]);
  useEffect(()=>{
    if(!dirty) return;
    function warn(e:BeforeUnloadEvent) { e.preventDefault(); }
    window.addEventListener("beforeunload",warn);
    return ()=>window.removeEventListener("beforeunload",warn);
  },[dirty]);

  async function readCurrent() {
    setBusy(true);
    try {
      const catalog=await request<Catalog>("/library");
      const row=catalog.entries.find(e=>e.id===entry.id);
      if(!row || row.revision===entry.revision) {
        setNeedsCheck(false);setError("");setLatest(undefined);
      } else {setLatest({catalog,row});setError("");}
    } catch(e) {setError(errorMessage(e,"暂时无法读取，当前输入仍保留。"));}
    finally {setBusy(false);}
  }

  async function save() {
    if (!canSave) return;
    setBusy(true); setError("");
    try {
      await saveEntry({...entry,title:entry.title.trim() || name,url:entry.url?.trim() ?? null,tags:splitTags(tags)}, saveBody);
      saved();
    } catch(e) {
      setError(errorMessage(e,errText));
      if (!(e instanceof ApiError) || e.status===409 || e.status>=500) setNeedsCheck(true);
    }
    finally { setBusy(false); }
  }
  async function suggest() {
    setBusy(true); setError(""); setSuggestion(undefined);
    try {
      setSuggestion(await request<Suggestion>("/library/organize", "POST", {
        request_id:crypto.randomUUID(), confirm:true, model_revision:profile.revision,
        title:entry.title.trim(), text:excerpt, folders:sendFolders ? folders.map(f=>f.name) : [], related:names
      }));
    } catch(e) { setError(errorMessage(e, "没有收到整理建议，可能已计费。请核对用量后再决定是否继续。")); }
    finally { setBusy(false); }
  }
  async function seeHistory() {
    try {
      setHistory((await request<{versions:Entry[]}>("/library/"+entry.id+"/history")).versions);
    } catch(e) { setError(errorMessage(e,"未能读取历史版本。")); }
  }

  return <Drawer close={cancel} locked={busy} title={visibleTitle}>
    {error && <Notice error>{error}</Notice>}
    <fieldset disabled={busy}>
      {needsCheck && <section className="panel-block">
        <h3>先核对这份资料的最新内容</h3>
        <p>已保留你的输入。请先对照，避免重复添加或覆盖其他修改。</p>
        <button onClick={readCurrent}>读取本机最新版本</button>
        {latest && <>
          <strong>{latest.row.title} · {file?"资料说明修订 "+latest.row.revision:"V"+latest.row.revision}</strong>
          <p>{latest.row.tags.join(" · ")}　{localTime(latest.row.updated_at)}</p>
          <JobLink url={latest.row.url} full/>
          <p className="raw-description">{latest.row.body}</p>
          <button onClick={()=>reload(latest.catalog,latest.row)}>放弃当前输入，查看最新修改</button>
        </>}
      </section>}
      {file ? <div className="panel-row">
        <small>原件 · {Math.ceil(file.size/1024)} KB · {localTime(file.created_at)}</small>
        <a href={api.download(file.id)} download={file.name}><Icon name="download" />下载原件</a>
      </div> : <>
        {link && <label className="field">网页链接<input autoFocus type="url" maxLength={4096} placeholder="https://" value={entry.url ?? ""}
          onChange={e=>update({url:e.target.value})}/></label>}
        <label className="field">标题{link && "（选填）"}<input autoFocus={!link} maxLength={255} placeholder={name}
          value={entry.title} onChange={e=>update({title:e.target.value})}/></label>
        {link && <>
          {!!entry.url && !name && <p role="alert">请检查网页地址，需以 http 或 https 开头。</p>}
          <label className="panel-check"><input type="checkbox" checked={saveBody} onChange={e=>setSaveBody(e.target.checked)} />
            同时保存粘贴的摘录</label>
          {initial.body && !saveBody && <p>保存后当前版本仅留链接与分类。原摘录仍在历史版本中。</p>}
        </>}
        {(!link || saveBody) && <label className="field">{link ? "网页摘录" : "笔记内容"}
          <textarea rows={9} maxLength={48000} value={entry.body} onChange={e=>update({body:e.target.value})} />
        </label>}
        {entry.revision>1 && <button className="quiet" onClick={() => history ? setHistory(undefined) : seeHistory()}>
          {history?"收起历史版本":"查看历史版本"}</button>}
        {history?.map(v=><details key={v.revision}><summary>V{v.revision} · {v.title} · {localTime(v.updated_at)}</summary>
          {v.url && <JobLink url={v.url} full/>}<p className="raw-description">{v.body}</p>
          <button onClick={()=>{update({title:v.title,url:v.url,body:v.body});setSaveBody(!!v.body);setHistory(undefined);}}>带回标题和内容，继续核对</button>
        </details>)}
      </>}
      <label className="field">目录
        <Picker label="目录" className="folder-picker" placeholder="搜索目录" value={entry.folder_id ?? ""} disabled={busy}
          onChange={id=>update({folder_id:id || null})}
          options={[{value:"",label:"未归类"},...folders.map(f=>({value:f.id,label:f.name}))]}/>
      </label>
      <label className="field">标签<input value={tags} maxLength={620} placeholder="多个标签用逗号分隔" onChange={e=>setTags(e.target.value)}/></label>
      {file && entry.revision>1 && <>
        <button className="quiet" onClick={()=>history ? setHistory(undefined) : seeHistory()}>
          {history?"收起资料说明历史":"查看资料说明历史"}
        </button>
        {history?.map(v=><details key={v.revision}>
          <summary>资料说明修订 {v.revision} · {localTime(v.updated_at)}</summary>
          <p>{folders.find(f=>f.id===v.folder_id)?.name ?? "未归类"} · {v.tags.join("、") || "无标签"}</p>
          <p>关联 {v.job_ids.length} 个岗位、{v.related.length} 份资料</p>
        </details>)}
      </>}
      <details className="library-more"><summary>关联与工具{entry.related.length+entry.job_ids.length>0 && " · 已关联 "+(entry.related.length+entry.job_ids.length)+" 项"}</summary>
        {link && <WebExtract key={entry.url} profile={profile} pending={setBusy} />}
        {entry.kind==="note" && <>
          <NoteOutline profile={profile} body={entry.body} apply={body=>update({body})} pending={setBusy} />
          {!!entry.body && <button className="quiet" onClick={()=>editMarkdown(entry.body)}>与外部 Markdown 对照</button>}
        </>}
        <details><summary>关联岗位 · {entry.job_ids.length}</summary>
          <ChooseLinks values={entry.job_ids} set={job_ids=>update({job_ids})} choices={roles} />
        </details>
        <details><summary>关联其他资料 · {entry.related.length}</summary>
          <ChooseLinks choices={related} values={entry.related} set={related=>update({related})}/>
        </details>
      </details>
      <details open={organizing} onToggle={e=>setOrganizing(e.currentTarget.open)}><summary>让助手建议目录、标签和关联</summary>
        <p>仅发送标题「{entry.title || "尚未填写"}」、你填写的摘录和下方选中的名称。不会自动读取网页或原文件。</p>
        <label className="field">本次参考摘录（选填）<textarea rows={3} maxLength={6000} value={excerpt} onChange={e=>setExcerpt(e.target.value)} /></label>
        {folders.length>0 && <label className="panel-check"><input type="checkbox" checked={sendFolders} disabled={folders.length>40} onChange={e=>setSendFolders(e.target.checked)}/>
          允许从现有目录中建议分类 · {folders.map(f=>f.name).join("、")}</label>}
        {related.length>0 && <details><summary>允许比较的资料名称 · {selected.length}</summary>
          <ChooseLinks choices={related} values={selected} set={select}/>
        </details>}
        <p className="hint">由 {parseAddress(profile.base_url)?.host} 的 {profile.model} 处理。预计数十秒，调用 1 次，输出最多 768 tokens，可能计费，实际费用以平台为准。</p>
        <button disabled={!entry.title.trim() || selected.length>30 || unique(names).length !== names.length} onClick={suggest}>{busy ? "正在处理…" : "同意并生成一次建议"}</button>
        {selected.length>30 && <p>请最多选择 30 项。</p>}
        {unique(names).length !== names.length && <p>有相同名称的资料，请每个名称只选一项。</p>}
        {suggestion && <div className="panel-block"><strong>整理建议</strong>
          <p>{[suggestion.folder, ...suggestion.tags, ...suggestion.related].filter(Boolean).join(" · ")}</p>
          <p>{suggestion.reason}</p>
          <button onClick={()=>{
            update({folder_id:folders.find(f=>f.name===suggestion.folder)?.id ?? entry.folder_id,
              related:unique([...entry.related, ...related.filter(c=>selected.includes(c.id)&&suggestion.related.includes(c.name)).map(c=>c.id)])});
            setTags(unique([...splitTags(tags),...suggestion.tags]).join("，"));setSuggestion(undefined);
          }}>带入编辑，暂不保存</button>
        </div>}
      </details>
      <div className="panel-actions">
        <button onClick={cancel}>取消</button>
        <button className="primary" onClick={save} disabled={!canSave}>{busy?"处理中…":"保存"}</button>
      </div>
    </fieldset>
  </Drawer>;
}

const sections = {resume:"简历", documents:"知识文档", web:"博文链接"} as const;
const sectionIcons = {resume:"resume", documents:"file", web:"link"} as const;
const emptyDescriptions = {
  resume:"上传简历后，可以选任一版本开始备面。",
  documents:"上传面试资料，或把学到的内容写成笔记。",
  web:"粘贴链接，把想回看的文章放在一起。",
};
const placeholder = {resume:"本地查找简历或版本", documents:"本地查找文档、笔记或标签", web:"本地查找标题、链接或标签"};

export function Library({files,jobs,profile,first,opened,refresh,onPrepare,onUpload,uploaded,disabled,
  assistant,startWeb,onWebStarted,browse,onBrowsed}:Props) {
  const [catalog,setCatalog] = useState<Catalog>({scope:"",entries:[],folders:[]});
  const [entry,edit] = useState<Entry>();
  const [markdown,setMarkdown] = useState<string>();
  const [section,pick] = useState<Section>("resume");
  const [folder,setFolder] = useState("");
  const [query,search] = useState("");
  const [adding,setAdding] = useState(false);
  const [folderName,rename] = useState("");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const serial = useRef(0);
  const consumed = useRef(false);
  const lastUpload = useRef<string | undefined>(undefined);
  const entries = useMemo(()=>mergeFiles(catalog,files),[catalog,files]);
  const versions = useMemo(()=>new Map(files.map(f=>[f.id,f])),[files]);
  const resumeCount = useMemo(()=>new Set(files.filter(f=>f.kind==="resume").map(resumeSeries)).size,[files]);
  const groups = useMemo(()=>{
    const result: Record<Section,Entry[]> = {resume:[],documents:[],web:[]};
    for (const item of entries) result[documentSection(item.kind)].push(item);
    return result;
  },[entries]);
  const folders = catalog.folders;
  const needle = key(query);
  const visible = groups[section].filter(e=>{
    if (folder && (e.folder_id ?? "_")!==folder) return false;
    if (!needle) return true;
    const file = versions.get(e.id);
    return key([e.title,e.url,...e.tags,e.body,file && "V"+file.version,file?.created_at.slice(0,10)].join(" ")).includes(needle);
  });
  const locked = !!disabled || busy;

  function clear() {setFolder("");search("");setAdding(false);rename("");}
  function change(next:Section) {clear();pick(next);}
  function create(type:"web"|"note") {edit(emptyEntry(type,folder && folder!=="_" ? folder : null));}
  async function load() {
    const token = ++serial.current;
    try {
      const next = await request<Catalog>("/library");
      if (token !== serial.current) return;
      setCatalog(next);
      return next;
    } catch(e) {
      if (token === serial.current) setError(errorMessage(e,"无法读取资料库，请刷新。"));
    }
  }
  useEffect(()=>{
    if (!first && consumed.current) {
      consumed.current=false;
      return ()=>{ ++serial.current; };
    }
    setError("");
    void load().then(next=>{
      if (!next || !first) return;
      const selected = mergeFiles(next,files).find(e=>e.id===first.id);
      if (!selected || (first.revision !== undefined && selected.revision !== first.revision)) {
        setError("这份资料已变化，请重新选择。");
      } else {
        change(documentSection(selected.kind)); edit(selected);
      }
      consumed.current=true;
      opened();
    });
    return ()=>{ ++serial.current; };
  },[files,first]);
  useEffect(()=>{
    // 切回资料页时 Activity 会恢复 effect，不应重复切换分类或清除查找条件。
    if (uploaded && uploaded.id!==lastUpload.current) change(documentSection(uploaded.kind));
    lastUpload.current=uploaded?.id;
  },[uploaded?.id]);
  useEffect(()=>{
    if (!startWeb) return;
    change("web");
    edit(emptyEntry("web",null));
    onWebStarted?.();
  },[startWeb]);
  useEffect(()=>{
    if (!browse) return;
    change(browse);
    onBrowsed?.();
  },[browse]);

  async function addFolder() {
    if (!folderName.trim() || locked) return;
    setBusy(true);setError("");
    try {
      await request<Folder>("/library/folders","POST",{name:folderName.trim()});
      setAdding(false);rename("");await load();
    } catch(e) {setError(errorMessage(e,errText));}
    finally {setBusy(false);}
  }
  async function move(item:Entry,target:string) {
    if (locked || !catalog.scope) return;
    setBusy(true);setError("");
    try {
      await saveEntry({...item,folder_id:target || null},!!item.body);
      await load();refresh();
    } catch(e) {
      setError(errorMessage(e,errText));
      if (e instanceof ApiError && e.status===409) await load();
    } finally {setBusy(false);}
  }

  return <div className="library">
    <header className="desk-heading">
      <h1>资料库</h1>
      <div className="desk-actions">
        {section==="resume" && <button className="primary" disabled={locked}
          onClick={()=>onUpload("resume")}><Icon name="upload" size={16} />上传简历</button>}
        {section==="documents" && <>
          <button className="quiet" disabled={locked} onClick={()=>create("note")}>新建笔记</button>
          <button className="primary" disabled={locked} onClick={()=>onUpload("material")}><Icon name="upload" size={16} />上传文档</button>
        </>}
        {section==="web" && <button className="primary" disabled={locked}
          onClick={()=>create("web")}><Icon name="plus" />添加链接</button>}
      </div>
    </header>
    <div hidden={adding || !!entry || markdown!==undefined}>{assistant}</div>
    {error && <Notice error>{error}<button className="quiet" onClick={()=>{setError("");void load();}}>刷新</button></Notice>}
    <div className="library-tools">
      <nav className="library-tabs" aria-label="资料类型">
        {(Object.keys(sections) as Section[]).map(id=><button key={id} aria-pressed={id===section}
          onClick={()=>change(id)}><Icon name={sectionIcons[id]} size={16}/>{sections[id]}
          {!!groups[id].length && <span aria-hidden>
            {id==="resume" ? resumeCount+" 份"+(groups.resume.length>resumeCount?" · 共 "+groups.resume.length+" 版":"") : groups[id].length}
          </span>}
        </button>)}
      </nav>
      <div className="library-filter">
        {!!(groups[section].length || query) && <label className="desk-search">
          <Icon name="search" size={16}/>
          <input type="search" placeholder={placeholder[section]} aria-label="搜索资料" value={query} onChange={e=>search(e.target.value)}/>
        </label>}
        {!!(folders.length || folder) && <Picker label="按目录查看" className="folder-picker" placeholder="搜索目录"
          value={folder} onChange={setFolder} options={[
            {value:"",label:"全部目录"},{value:"_",label:"未归类"},
            ...folders.map(f=>({value:f.id,label:f.name})),
          ]}/>}
        <button className="quiet" onClick={()=>setAdding(!adding)} aria-expanded={adding}>
          <Icon name="folder" size={16}/>新建目录
        </button>
      </div>
    </div>
    {adding && <form className="library-folder" onSubmit={e=>{e.preventDefault();void addFolder();}}>
      <input autoFocus aria-label="新目录名称" placeholder="目录名称" maxLength={40} value={folderName} onChange={e=>rename(e.target.value)} />
      <button disabled={locked || !folderName.trim()}>创建</button>
      <button type="button" className="quiet" onClick={()=>setAdding(false)}>取消</button>
    </form>}
    {visible.length ? <LibraryRows key={section} items={visible} files={versions} folders={folders}
      edit={edit} onMove={move} disabled={locked} ready={!!catalog.scope}
      filtered={!!(folder || needle)} onPrepare={onPrepare} onUpload={id=>onUpload("resume",id)}/>
    : <div className="library-empty">
        <span className="desk-empty-art"><Icon name={folder || needle ? "search" : sectionIcons[section]} size={27}/></span>
        {folder || needle ? <>
          <p>没有符合条件的资料。</p><button className="quiet" onClick={clear}>清除筛选</button>
        </> : <>
          <h2>还没有{sections[section]}</h2>
          <p>{emptyDescriptions[section]}</p>
        </>}
      </div>}
    {section==="documents" && <button className="desk-text library-more" disabled={locked || !catalog.scope}
      onClick={()=>setMarkdown("")}><Icon name="file" size={15}/>外部 Markdown</button>}
    {entry && <EntryEditor key={entry.id+"-"+entry.revision} initial={entry} entries={entries} folders={folders} files={files} jobs={jobs}
      profile={profile} close={()=>{edit(undefined);void load();}} editMarkdown={setMarkdown}
      reload={(current,row)=>{setCatalog(current);edit(row);}}
      saved={()=>{edit(undefined);clear();void load();refresh();}}/>}
    {markdown!==undefined && catalog.scope && <MarkdownFile key={catalog.scope} scope={catalog.scope}
      initialText={markdown} close={()=>setMarkdown(undefined)} />}
  </div>;
}
