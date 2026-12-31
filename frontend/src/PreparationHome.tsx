import { useEffect, useRef, useState, type ReactNode } from "react";
import { errorMessage, type FileItem } from "./api";
import { versionName } from "./Drawer";
import { Picker, type PickerOption } from "./Picker";
import { prep, type Recent } from "./prepApi";
import { PrepImport } from "./PrepImport";
import { Icon, Notice } from "./ui";
import { EntryRow, highlight, matches, normalize, sourceNames, useDirectory, type OpenEntry } from "./PrepDirectory";
import { isPracticeQuestion } from "./prepPrompts";
import "./PreparationHome.css";

interface PreparationPageProps {
  assistant?: ReactNode;
  startEntry?: boolean;
  onEntryStarted?: () => void;
  items: Recent[] | undefined;
  categories?: string[];
  resumes: FileItem[];
  resumeId?: string;
  onResumeUsed?: () => void;
  onUpload?: () => void;
  open: OpenEntry;
  changed: () => void;
  disabled: boolean;
  retry: () => void;
  error: boolean;
}

type Editor =
  | {kind:"group";previous?:string}
  | {kind:"entry";item?:Recent;group?:string}
  | {kind:"import";id:string};

type Controls = {
  close:()=>void;
  run:(job:()=>Promise<string|void>, initialMessage?:string)=>void;
  groupOptions:PickerOption[];
};

function EntryEditor({item,group,close,run,groupOptions}: Controls & {item?:Recent;group?:string}) {
  const [name, setName] = useState(item?.name ?? "");
  const [category, setGroup] = useState(item?.category ?? group ?? "");
  const [project, setText] = useState("");
  const next = category.trim() || "未分组";
  const valid = !!name.trim() && (!item || item.category !== next || item.name !== name.trim());
  return <form className="pi-panel" onSubmit={e=>{
    e.preventDefault();
    if (!valid) return;
    run(async ()=>{
      if (item) {
        await prep.organize(item,name.trim(),next);
      } else {
        const saved = await prep.add([{category:next,name:name.trim(),project:project.trim()}]);
        return saved.items[0].id;
      }
    }, !item && isPracticeQuestion(name) ? name.trim() : undefined);
  }}>
    <div className="pi-fields">
      <label>条目名称<input autoFocus maxLength={100} required value={name}
        placeholder="想准备什么？" onChange={e=>setName(e.target.value)} /></label>
      <label>分组<Picker label="分组" allowCustom maxLength={40} placeholder="未分组 · 可选或新建"
        options={groupOptions} value={category} onChange={setGroup} /></label>
    </div>
    {!item && <textarea aria-label="补充原文" rows={2} maxLength={8000}
      value={project} onChange={e=>setText(e.target.value)} placeholder="相关经历或原文（选填）" />}
    <div className="desk-actions">
      <button type="button" className="quiet" onClick={close}>取消</button>
      <button className="primary" disabled={!valid}>{item?"保存":"添加并开始"}</button>
    </div>
  </form>;
}

function GroupEditor({previous,close,run}:Omit<Controls,"groupOptions"> & {previous?:string}) {
  const [name, setName] = useState(previous ?? "");
  const valid = !!name.trim() && previous !== name.trim();
  return <form className="pi-panel pi-group-form" onSubmit={e=>{
    e.preventDefault();
    if (valid) run(async ()=>{await prep.category(name.trim(),previous);});
  }}>
    <input autoFocus aria-label="分组名称" value={name} onChange={e=>setName(e.target.value)}
      placeholder="分组名称" maxLength={40} required />
    <div className="desk-actions">
      <button type="button" className="quiet" onClick={close}>取消</button>
      <button disabled={!valid} className="primary">{previous?"保存":"添加分组"}</button>
    </div>
  </form>;
}

export function PreparationPage({items,open,disabled,retry,error,categories,resumes,resumeId,onResumeUsed,
  onUpload,changed,assistant,startEntry,onEntryStarted}:PreparationPageProps) {
  const [editor, edit] = useState<Editor>();
  const [busy, wait] = useState(false);
  const [problem, fail] = useState("");
  const [saved, tell] = useState("");
  const [continued, resume] = useState<string>();
  const [query, search] = useState("");
  const [group, filterGroup] = useState("");
  const lock = useRef(false);
  const files = resumes.slice().sort((a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at) || b.version-a.version);
  const latest = files[0];
  const groups = new Map<string,Recent[]>();
  for (const name of categories ?? []) groups.set(name,[]);
  for (const entry of items ?? []) {
    const name = entry.category || "未分组";
    if (!groups.has(name)) groups.set(name,[]);
    groups.get(name)!.push(entry);
  }
  const selected = groups.has(group) ? group : "";
  const needle = normalize(query);
  const names = sourceNames(files);
  const directory = useDirectory(items,selected,!!needle);
  const visible = Array.from(groups)
    .filter(([name])=>!selected || selected===name)
    .map(([name,rows])=>({
      name,
      entries: rows.flatMap(item=>{
        const original = names.get(item.resume_id ?? "");
        const latest = names.get(item.latest_resume_id ?? "");
        const source = original && latest ? {
          short:"默认 V"+latest.version+" · 最初 V"+original.version+" · "+latest.shortName,
          full:"默认 "+latest.full+"，最初 "+original.full,
        } : original;
        const hits = matches(item,needle,directory.titles.get(item.id));
        return !needle || hits.length || [name,item.name,item.resume_label,source?.full]
          .some(text=>text && normalize(text).includes(needle)) ? [{item,hits,source}] : [];
      })
    })).filter(row=>!needle || row.entries.length);
  function clearFilter() {
    filterGroup("");
    search("");
  }
  function change(target?:Editor) {
    fail(""); tell("");
    edit(target);
  }
  useEffect(()=>{
    if (!resumeId) return;
    if (resumes.some(f=>f.id===resumeId)) change({kind:"import",id:resumeId});
    else fail("找不到这版简历，请重新选择。");
    onResumeUsed?.();
  },[resumeId]);
  useEffect(()=>{
    if (!startEntry) return;
    clearFilter();
    change({kind:"entry"});
    onEntryStarted?.();
  },[startEntry]);
  async function run(job:()=>Promise<string|void>, initialMessage?:string) {
    if (lock.current || disabled) return;
    lock.current = true;
    wait(true); fail(""); tell("");
    try {
      const id = await job();
      edit(undefined);
      clearFilter();
      changed();
      if (id) open(id, initialMessage ? {initialMessage} : undefined);
    } catch (e) {
      fail(errorMessage(e,"未收到保存结果，请刷新后核对。"));
    } finally { lock.current = false; wait(false); }
  }
  const groupOptions = Array.from(groups.keys(),name=>({value:name,label:name}));
  const controls = {run,close:()=>change(),groupOptions};
  const add = editor?.kind==="entry" && !editor.item && !editor.group;
  const editorError = problem && <Notice error>{problem}</Notice>;
  const waiting = busy || disabled;
  const blank = !error && !groups.size && !!items;
  const actions = !editor && <div className="desk-actions">
    <button disabled={waiting} onClick={()=>change({kind:"entry"})}>
      <Icon name="plus" size={16}/>手动添加
    </button>
    {(latest || onUpload) && <button className="primary" disabled={waiting}
      onClick={()=> latest ? change({kind:"import",id:latest.id}) : onUpload?.()}>
      <Icon name={latest ? "resume" : "upload"} size={16}/>{latest?"从简历导入":"上传简历"}
    </button>}
  </div>;
  return <section className="prep-index" aria-label="备面">
    <div className="desk-heading">
      <h1>备面</h1>
      {!blank && actions}
    </div>
    <div hidden={!!editor}>{assistant}</div>
    {error && <Notice error>暂时无法读取备面记录。<button disabled={waiting} onClick={retry}>重新读取</button></Notice>}
    {!error && !items && <p role="status">正在读取…</p>}
    {saved && <p className="pi-status" role="status">{saved}
      {continued && <button className="quiet" onClick={()=>open(continued)}>继续准备 <Icon name="right" size={14}/></button>}
    </p>}
    {!editor && editorError}
    <fieldset disabled={waiting} aria-busy={busy}>
      {editor?.kind==="import" && <>
        <PrepImport {...controls} resumes={files} id={editor.id} choose={id=>change({kind:"import",id})}
          entries={items} open={open} tell={(message,id)=>{tell(message);resume(id);}} />
        {editorError}
      </>}
      {editor?.kind==="group" && !editor.previous && <>
        <GroupEditor {...controls} />{editorError}
      </>}
      {add && <><EntryEditor {...controls} group={selected || undefined}/>{editorError}</>}
      {blank && !editor && <div className="prep-index-empty">
        <span className="desk-empty-art"><Icon name="compass" size={28}/></span>
        <h2>你想先准备哪一项？</h2>
        <p>{latest?"最新简历 · "+versionName(latest.name,latest.version):"从一段经历或一个想练习的话题开始。"}</p>
        {actions}
        <button className="quiet" onClick={()=>change({kind:"group"})}>新建分组</button>
      </div>}
      {!editor && !!groups.size && <>
        <fieldset className="pi-filter">
          <label className="desk-search">
            <Icon name="search" size={16}/>
            <input type="search" aria-label="搜索备面条目" placeholder="本地查找条目、问题、资料名或简历"
              value={query} onChange={e=>search(e.target.value)}/>
          </label>
          {groups.size>1 && <Picker label="按分组查看" value={selected} onChange={filterGroup}
            placeholder="查找分组" options={[{value:"",label:"全部分组"},...groupOptions]} />}
          <button className="quiet" onClick={()=>change({kind:"group"})}>
            <Icon name="folder" size={16}/>新建分组
          </button>
        </fieldset>
        {directory.loading && <p role="status">正在查找问题和资料名…</p>}
        {directory.failed && <Notice error>部分问题或资料名未加载。<button onClick={()=>{retry();directory.retry();}}>刷新目录</button></Notice>}
        {!visible.length && !directory.loading && !directory.failed && <div className="prep-index-empty">
          <p>没有符合条件的条目。</p>
          <button className="quiet" onClick={clearFilter}>清除筛选</button>
        </div>}
      </>}
      {editor?.kind!=="import" && visible.map(({name,entries})=><section key={name} className="pi-group">
        {editor?.kind==="group" && editor.previous===name
          ? <><GroupEditor previous={name} {...controls}/>{editorError}</>
          : <div className="pi-line pi-group-title">
              <h2>{highlight(name,needle)}</h2>
              <small>{entries.length}</small>
              {!editor && <>
                <button className="quiet pi-icon" onClick={()=>change({kind:"group",previous:name})}
                  aria-label={"重命名分组 · "+name} title="重命名分组"><Icon name="edit" size={14}/></button>
                {!selected && <button className="quiet pi-add" onClick={()=>change({kind:"entry",group:name})}
                  title="添加到这个分组" aria-label={"添加到 · "+name}><Icon name="plus" size={17}/></button>}
              </>}
          </div>}
        {editor?.kind==="entry" && editor.group===name && <>
          <EntryEditor group={name} {...controls}/>{editorError}
        </>}
        {entries.map(({item,hits,source})=>editor?.kind==="entry" && editor.item?.id===item.id
          ? <div key={item.id}><EntryEditor {...controls} item={editor.item}/>{editorError}</div>
          : <EntryRow key={item.id} item={item} open={open} disabled={!!editor} needle={needle} source={source} hits={hits}
            edit={()=>change({kind:"entry",item})}/>)}
      </section>)}
    </fieldset>
  </section>;
}
