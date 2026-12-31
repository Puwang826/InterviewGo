import { useEffect, useState } from "react";
import { api, errorMessage, type FileItem } from "./api";
import { versionName } from "./Drawer";
import { resumeSeries } from "./resumeHints";
import { resumeOptions } from "./JobResumeChoice";
import { Picker, type PickerOption } from "./Picker";
import { prep, type Candidate, type Entry, type Recent, type Source } from "./prepApi";
import { Icon, Notice } from "./ui";

type Row = Candidate & {checked:boolean; overlaps?:string[]};
type Draft = {text:string; rows:Row[]; excerpt:string; versions:Record<string,number>};
type Props = {
  id:string;
  choose:(id:string)=>void;
  resumes:FileItem[];
  entries?:Recent[];
  groupOptions:PickerOption[];
  run:(job:()=>Promise<string|void>)=>void;
  open:(id:string)=>void;
  close:()=>void;
  tell:(message:string,id?:string)=>void;
};

const normalize = (s:string)=>s.normalize("NFKC").replace(/\s+/g," ").trim().toLowerCase();
const keyOf = (row: {category:string;name:string})=>JSON.stringify([normalize(row.category),normalize(row.name)]);

function Compare({target,version,text}:{target:Recent;version:FileItem;text:string}) {
  const [shown,show] = useState(false);
  const [previous,set] = useState<Source>();
  const [error,fail] = useState(false);
  async function toggle() {
    show(!shown);
    if (shown || previous) return;
    fail(false);
    try {
      const project = await prep.read(target.id);
      const source = project.sources.filter(s=>s.kind==="project" || s.kind==="resume_excerpt")
        .sort((a,b)=>(b.resume_version ?? 0)-(a.resume_version ?? 0))[0];
      if (!source || project.revision!==target.revision) fail(true);
      else set(source);
    } catch { fail(true); }
  }
  return <>
    <button className="quiet" type="button" aria-expanded={shown} onClick={toggle}>{shown?"收起对照":"对照原文"}</button>
    {shown && (error ? <p role="alert">请重新打开原条目核对。</p> : !previous ?
      <p role="status">正在读取旧版…</p> : <div className="pi-compare">
        <div><b>{previous.resume_label ?? target.resume_label}</b><p>{previous.text}</p></div>
        <div><b>{versionName(version.name,version.version)}</b><p>{text}</p></div>
      </div>)}
  </>;
}

function check(entries:Entry[],original:string) {
  const names = new Set<string>();
  if (entries.length>60) return "一次最多导入 60 条。";
  for (const entry of entries) {
    if (!entry.name || !entry.category) return "请补全已选的名称和分组。";
    if (entry.name.length>100 || entry.category.length>40) return "名称最多 100 字，分组最多 40 字。";
    if (!entry.project || entry.project.length>8000 || !original.includes(entry.project))
      return "请核对「"+entry.name+"」，保留不超过 8,000 字的连续简历原文。";
    const key = JSON.stringify([normalize(entry.category),normalize(entry.name)]);
    if (names.has(key)) return "已选条目中有同组同名的「"+entry.name+"」，请改名或取消重复选择。";
    names.add(key);
  }
}

export function PrepImport({id,choose,resumes,entries,groupOptions,open,close,tell,run}:Props) {
  // 仅保留在这次导入的组件内。切页会重新运行 effect，但原件和编辑状态仍按版本独立。
  const [drafts, save] = useState(()=>new Map<string,Draft>());
  const version = resumes.find(file=>file.id===id);
  const draft = version && drafts.get(id);
  const source = draft?.text;
  const rows = draft?.rows ?? [];
  const excerpt = draft?.excerpt ?? "";
  const needsRead = !!version && !draft;
  const [failure, fail] = useState<{id:string;message:string}>();
  const error = failure?.id===id ? failure.message : "";
  const [attempt,retry] = useState(0);
  useEffect(()=>{
    if (!needsRead) return;
    const controller = new AbortController();
    const {signal} = controller;
    fail(undefined);
    void prep.candidates(id,signal).then(data=>{
      if (signal.aborted) return;
      save(current=>new Map(current).set(id,{
        text:data.text, rows:data.items.map((item,i)=>({...item,checked:false,overlaps:data.overlaps?.[i]})),
        excerpt:"",versions:data.latest_versions ?? {},
      }));
    }).catch(e=>{
      if (!signal.aborted) fail({id,message:errorMessage(e,"未能读取这版简历。可返回手动添加。")});
    });
    return ()=>controller.abort();
  },[id,needsRead,attempt]);
  const names = new Map<string,Recent[]>();
  for (const entry of entries ?? []) {
    const key = keyOf(entry);
    if (!names.has(key)) names.set(key,[]);
    names.get(key)!.push(entry);
  }
  const plans = rows.map(row=>{
    const same = names.get(keyOf(row)) ?? [];
    const target = same.length===1 ? same[0] : undefined;
    const prior = target && resumes.find(f=>f.id===target.resume_id);
    const reusable = !!(prior && target && version && resumeSeries(prior)===resumeSeries(version)
      && (draft?.versions[target.id] ?? prior.version)<version.version);
    const reuse = reusable && row.reuse_id===target?.id && row.reuse_revision===target?.revision;
    const skip = !!(same.length || row.reuse_id) && !reuse;
    const related = entries?.filter(entry=>row.overlaps?.includes(entry.id) && !same.includes(entry)) ?? [];
    return {row,same,target,reusable,reuse,skip,related};
  });
  const chosen:Entry[] = plans.flatMap(({row,skip,reuse})=>row.checked && !row.existing_id && !skip ? [{
    name:row.name.trim(),category:row.category.trim(),project:row.project.trim(),
    ...(reuse ? {reuse_id:row.reuse_id,reuse_revision:row.reuse_revision} : {}),
  }] : []);
  const warning = check(chosen,source ?? "");
  function amend(change:(current:Draft)=>Draft) {
    save(current=>{
      const found = current.get(id);
      return found ? new Map(current).set(id,change(found)) : current;
    });
  }
  function update(index:number,changes:Partial<Row>) {
    amend(current=>({...current, rows:current.rows.map((item,i)=>i===index?
      {...item,reuse_id:undefined,reuse_revision:undefined,
        overlaps:changes.project===undefined ? item.overlaps : undefined,...changes}:item)}));
  }
  function addExcerpt() {
    if (!excerpt || excerpt.length>8000) return;
    const name=excerpt.split("\n",1)[0].slice(0,100);
    amend(current=>({...current,excerpt:"",
      rows:[{name,category:"未分组",project:excerpt,existing_id:null,checked:true},...current.rows],
    }));
  }
  const versions = resumeOptions(resumes,resumes[0]?.id);
  if (!version) versions.unshift({value:id,label:"找不到这版简历，请另选",disabled:true});
  return <section className="pi-panel pi-import" aria-label="从简历导入">
    <div className="pi-line">
      <label>简历版本
        <Picker label="简历版本" value={id} onChange={choose} options={versions} placeholder="查找简历或版本" />
      </label>
      {version && <a className="pi-download" href={api.download(version.id)} download={version.name}>
        <Icon name="download" size={16}/>下载原件
      </a>}
      <button className="quiet" onClick={close}>取消</button>
    </div>
    {needsRead && (error ? <Notice error>{error}<button onClick={()=>retry(n=>n+1)}>重读</button></Notice>
      : <p role="status">正在本机读取简历…</p>)}
    {source!==undefined && <>
      <details key={id} open={!rows.length || undefined} className="pi-excerpt">
        <summary>查看这版简历原文</summary>
        <textarea aria-label="简历全文" readOnly spellCheck={false} rows={7}
          value={source} onSelect={e=>{
            const box = e.currentTarget;
            const selected = box.value.slice(box.selectionStart,box.selectionEnd).trim();
            amend(current=>({...current, excerpt:selected}));
          }}/>
        <div className="pi-line">
          <small>{excerpt.length>8000?"请将选段缩短到 8,000 字以内。":excerpt?"已选 "+excerpt.length+" 字":"拖选一段原文，即可添加条目"}</small>
          <button onClick={addExcerpt} disabled={!excerpt || excerpt.length>8000}>加入选段</button>
        </div>
      </details>
      {!!rows.length && <>
        <div className="pi-import-header"><b>选择想准备的内容</b><small>名称和分组可改</small></div>
        <div key={id} className="pi-options">
          {plans.map(({row,same,target,reusable,reuse,skip,related},i)=>{
            const existing = row.existing_id;
            const saved = existing && entries?.find(e=>e.id===existing);
            return existing
              ? <div className="pi-exists" key={existing+"-"+i}>
                  <span>{saved ? saved.category+" · "+saved.name : row.category+" · "+row.name}</span>
                  <button type="button" className="quiet" onClick={()=>open(existing)}>已有条目<Icon name="right" size={14}/></button>
                </div>
              : <div className={"pi-choice"+(row.checked && !skip?" pi-checked":"")} key={rows.length-i}>
                  <div className="pi-fields">
                    <label className="pi-choose">
                      <input type="checkbox" checked={row.checked && !skip} disabled={skip}
                        title={skip?"请先选择沿用或改名另建":undefined} aria-label={"导入 "+(row.name||"未命名")}
                        onChange={e=>update(i,{checked:e.target.checked})}/>
                    </label>
                    <input aria-label={"条目名称 "+(i+1)} maxLength={100} value={row.name}
                      onChange={e=>update(i,{name:e.target.value,checked:true})} placeholder="条目名称"/>
                    <Picker label={"分组 "+(i+1)} allowCustom maxLength={40} options={groupOptions} value={row.category}
                      onChange={category=>update(i,{category,checked:true})} placeholder="分组" />
                  </div>
                  <details>
                    <summary>{row.project.trim().replace(/\s+/g," ").slice(0,150) || "核对原文"}</summary>
                    <textarea aria-label={"原文 "+(i+1)} rows={4} maxLength={8000} value={row.project}
                      onChange={e=>update(i,{project:e.target.value,checked:true})}/>
                    {row.checked && !source.includes(row.project.trim()) && <p>需要保留这版简历中的连续原文。</p>}
                  </details>
                  {!!related.length && <div className="pi-duplicate">
                    <span>这版简历的部分原文已用于备面</span>
                    {related.map(e=><button key={e.id} type="button" className="quiet"
                      onClick={()=>open(e.id)}>查看已有准备 · {e.name}</button>)}
                  </div>}
                  {!!same.length && <div className="pi-duplicate">
                    <span>{reuse ? "将追加这版原文，保留旧版和讨论" : reusable ? "同组已有这项准备，默认跳过" : "同组已有同名条目，可改名另建"}</span>
                    {same.map(entry=><button className="quiet" type="button" key={entry.id} onClick={()=>open(entry.id)}>
                      打开原条目{same.length>1 && " · "+(entry.resume_label || entry.name)}
                    </button>)}
                    {reusable && target && version && <>
                      <Compare key={target.id+target.revision} target={target} version={version} text={row.project}/>
                      <button className="pi-reuse" type="button" aria-pressed={reuse} onClick={()=>update(i,reuse ?
                        {checked:false} : {checked:true,reuse_id:target.id,reuse_revision:target.revision})}>
                        {reuse ? "取消沿用" : "沿用已有准备"}
                      </button>
                    </>}
                  </div>}
                </div>;
          })}
        </div>
      </>}
      {warning && <p role="alert" className="pi-draft">{warning}</p>}
      {!!rows.length && <div className="desk-actions">
        <button className="primary" disabled={!entries || !chosen.length || !!warning}
          onClick={()=>run(async ()=>{
            const {items} = await prep.add(chosen,id);
            if (chosen.length===1 && items.length===1) return items[0].id;
            const added = items.filter(item=>item.created).length;
            const reused = items.filter(item=>!item.created);
            tell([added && "已添加 "+added+" 条",reused.length && "沿用已有 "+reused.length+" 条"].filter(Boolean).join("，"),
              reused.length===1 ? reused[0].id : undefined);
          })}>导入所选 · {chosen.length}</button>
      </div>}
    </>}
  </section>;
}
