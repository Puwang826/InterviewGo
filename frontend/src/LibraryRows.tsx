import { Fragment, useEffect, useState } from "react";
import { api, errorMessage, request, type FileItem } from "./api";
import { localTime, versionName } from "./Drawer";
import { resumeSeries } from "./resumeHints";
import type { Entry, Folder, Kind } from "./libraryApi";
import { ReadingText } from "./ReadingText";
import { Picker } from "./Picker";
import { Icon } from "./ui";

export type Section = "resume"|"documents"|"web";
export function documentSection(kind:Kind):Section {
  return kind==="resume" || kind==="web" ? kind : "documents";
}

type Props = {
  items:Entry[];
  files:Map<string,FileItem>;
  folders:Folder[];
  filtered:boolean;
  disabled:boolean;
  ready:boolean;
  onMove:(item:Entry,folder:string)=>void;
  onUpload:(previousId:string)=>void;
  onPrepare:(resumeId:string)=>void;
  edit:(entry:Entry)=>void;
};

const byUpload = (a:FileItem,b:FileItem)=>
  b.created_at.localeCompare(a.created_at) || b.version - a.version || a.id.localeCompare(b.id);

// 分组依据使用后端给出的版本归属。过滤后仍以整组的上传时间判断最新。
function resumeGroups(items:Entry[],files:Map<string,FileItem>) {
  const shown = new Map(items.map(e=>[e.id,e]));
  const ordered = [...files.values()].filter(f=>f.kind==="resume").sort(byUpload);
  const groups = new Map<string,{latest:FileItem; rows:Entry[]}>();
  for (const file of ordered) {
    const id = resumeSeries(file);
    let group = groups.get(id);
    if (!group) {
      group = {latest:file,rows:[]};
      groups.set(id,group);
    }
    const item = shown.get(file.id);
    if (item) group.rows.push(item);
  }
  return [...groups.values()].filter(g=>g.rows.length);
}

function DocumentText({text}:{text:string}) {
  const [raw,showRaw] = useState(false);
  return <>
    <button type="button" className="desk-text" aria-pressed={raw} onClick={()=>showRaw(!raw)}>
      <Icon name={raw ? "book" : "file"} size={15}/>{raw ? "阅读视图" : "查看原文"}
    </button>
    {raw ? <p className="library-original" tabIndex={0}>{text}</p> : <ReadingText text={text}/>}
  </>;
}

function Preview({file}:{file:FileItem}) {
  const [text,write] = useState("");
  const [error,fail] = useState("");
  const [picture,image] = useState("");
  useEffect(()=>{
    const controller = new AbortController();
    const {signal} = controller;
    const id = encodeURIComponent(file.id);
    let reader:FileReader|undefined;
    async function read() {
      if (/\.(png|jpe?g)$/i.test(file.name)) {
        const response = await fetch(api.download(file.id),{cache:"no-store",redirect:"error",signal});
        if (!response.ok) throw new Error();
        const type=/\.png$/i.test(file.name) ? "image/png" : "image/jpeg";
        const data = await response.blob();
        if (signal.aborted) return;
        reader = new FileReader();
        reader.onload = ()=>{ if (!signal.aborted) image(String(reader?.result)); };
        reader.onerror = ()=>{ if (!signal.aborted) fail("请下载原件查看图片。"); };
        reader.readAsDataURL(data.slice(0,data.size,type));
      } else if (/\.doc$/i.test(file.name)) {
        fail("该格式请下载原件查看。");
      } else {
        const path = file.kind==="resume" ? "/prep/resume/"+id : "/library/"+id+"/text";
        const result = await request<{text:string}>(path,"GET",undefined,signal);
        if (!signal.aborted) write(result.text);
      }
    }
    void read().catch(e=>{
      if (!signal.aborted) fail(errorMessage(e,"未能打开，请下载原件查看。"));
    });
    return ()=>{controller.abort(); reader?.abort();};
  },[file.id,file.kind,file.name]);
  return <div role="region" aria-label={versionName(file.name,file.version)+" 预览"} className="library-preview">
    {error ? <p>{error}</p> : picture ? <img src={picture} alt={file.name} /> :
      text ? <><small>本机提取的文字</small>
        {file.kind==="material" && /\.(md|markdown)$/i.test(file.name)
          ? <DocumentText text={text}/> : <p>{text}</p>}</> : <p role="status">正在打开…</p>}
  </div>;
}

function linkHost(raw:string|null) {
  if (!raw) return "";
  try {
    const url = new URL(raw);
    if (["https:","http:"].includes(url.protocol) && !url.username && !url.password) return url.host;
  } catch { /* 旧收藏地址无效时，保留整理入口。 */ }
  return "";
}

export function LibraryRows({items,files,folders,filtered,disabled,ready,edit,onMove,onUpload,onPrepare}:Props) {
  const [expanded,toggle] = useState("");
  const [older,display] = useState<Set<string>>(new Set());
  const folderOptions = [{value:"",label:"未归类"},...folders.map(f=>({value:f.id,label:f.name}))];

  function row(e:Entry,latest?:FileItem) {
    const file = files.get(e.id);
    const resume = file?.kind==="resume";
    const current = latest?.id===e.id;
    const name = file ? versionName(e.title,file.version) : e.title;
    const canEdit = e.kind==="note" || e.kind==="material";
    const host = linkHost(e.url);
    const details = [e.kind==="note"?"笔记":host, localTime(file?.created_at ?? e.updated_at),
      file && Math.ceil(file.size/1024)+" KB", ...e.tags.map(t=>"#"+t),
      e.job_ids.length ? e.job_ids.length+" 个关联岗位" : ""].filter(Boolean).join(" · ");
    const active = expanded===e.id;
    const expand = ()=>toggle(active?"":e.id);
    return <article key={e.id} className={"library-item"+(resume&&!current?" library-past":"")}>
      <div className="library-line">
        <span className="library-mark">
          <Icon name={resume ? "resume" : e.kind==="web" ? "link" : e.kind==="note" ? "book" : "file"} size={20}/>
        </span>
        <div className="library-text">
          <div className="library-name">
            {host && e.url
              ? <a href={e.url} target="_blank" rel="noreferrer noopener">{e.title}<Icon name="external" size={14}/></a>
              : <button className="quiet" onClick={expand} aria-expanded={active}>
                  {e.title}<Icon name="chevron" size={14}/>
                </button>}
            {file && <span className="library-version">V{file.version}</span>}
            {current && <span className="library-current">最新</span>}
          </div>
          <small>{details}</small>
        </div>
        <div className="library-ops">
          {!!folders.length && <Picker label={"目录 · "+name} className="folder-picker" placeholder="搜索目录"
            value={e.folder_id ?? ""} disabled={disabled || !ready} onChange={id=>onMove(e,id)} options={folderOptions}/>}
          {e.kind==="web" && !!e.body && <button className="quiet" onClick={expand} aria-expanded={active}>摘录</button>}
          {file && <a href={api.download(e.id)} download={file.name} title={"下载 · "+name} aria-label={"下载 · "+name}>
            <Icon name="download" size={16}/>
          </a>}
          <button className="quiet" disabled={disabled || !ready} aria-label={canEdit?"编辑":"整理 · "+name}
            title={(canEdit?"编辑":"整理")+" · "+name} onClick={()=>edit(e)}>
            <Icon name="edit" size={16}/>{canEdit?"编辑":"整理"}
          </button>
          {current && <button className="quiet" disabled={disabled} onClick={()=>onUpload(e.id)}>上传新版</button>}
          {resume && <button className="library-use" disabled={disabled} onClick={()=>onPrepare(e.id)}>用这版备面<Icon name="arrow" size={14}/></button>}
        </div>
      </div>
      {active && (file ? <Preview key={file.id} file={file}/> :
        <div className="library-preview">
          {e.kind==="note" && e.body ? <DocumentText text={e.body}/> : <p>{e.body || "还没有正文。"}</p>}
        </div>)}
    </article>;
  }

  return items[0]?.kind==="resume" ? resumeGroups(items,files).map(({latest,rows})=>{
    const id = resumeSeries(latest);
    const open = filtered || older.has(id);
    return <section key={id} className="library-series" aria-label={"简历 · "+latest.name}>
      {rows[0].id!==latest.id && <small>所属简历 · {latest.name} · 最新 V{latest.version}</small>}
      {/* 筛选可能把旧版移到首行。保持同层按原件编号复用，不重复读取预览。 */}
      {(open ? rows : rows.slice(0,1)).map((entry,index)=><Fragment key={entry.id}>
        {row(entry,latest)}
        {index===0 && rows.length>1 && !filtered && <button className="quiet library-history" aria-expanded={open} onClick={()=>{
          const next = new Set(older);
          if (open) next.delete(id); else next.add(id);
          display(next);
        }}><Icon name="chevron" size={14}/>{open?"收起旧版":"历史版本 · "+(rows.length-1)}</button>}
      </Fragment>)}
    </section>;
  }) : <div className="library-docs">{items.map(e=>row(e))}</div>;
}
