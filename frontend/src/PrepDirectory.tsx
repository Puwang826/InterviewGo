import { useEffect, useState } from "react";
import type { FileItem } from "./api";
import { localTime } from "./Drawer";
import { prep, type DirectoryTarget, type DirectoryTitles, type Recent } from "./prepApi";
import { resumeHints } from "./resumeHints";
import { Icon } from "./ui";

export const normalize = (s:string) => s.normalize("NFKC").toLowerCase().trim();
export type OpenEntry = (id:string, target?:DirectoryTarget & {initialMessage?:string}) => void;

// 按工作台会话和条目修订号复用。键入下一字不查库，不缓存正文或搜索词。
export function useDirectory(items:Recent[]|undefined, group:string, active:boolean) {
  const [titles, setTitles] = useState(new Map<string,DirectoryTitles>());
  const [failed, fail] = useState(false);
  const [attempt, retry] = useState(0);
  const pending = active ? items?.filter(row=>
    (!group || group===(row.category || "未分组")) && titles.get(row.id)?.revision!==row.revision
  ) ?? [] : [];
  useEffect(()=>{
    if (!pending.length) return;
    const controller = new AbortController();
    fail(false);
    async function load() {
      const batch = [];
      for (let i=0;i<pending.length;i+=200) {
        const requested = pending.slice(i,i+200);
        const result = await prep.directory(requested.map(p=>p.id),controller.signal);
        if (controller.signal.aborted) return;
        if (result.items.length!==requested.length ||
          requested.some((p,j)=>p.id!==result.items[j].id || p.revision!==result.items[j].revision)) {
          fail(true);
          return;
        }
        batch.push(...result.items);
      }
      const next = new Map(titles);
      for (const row of batch) next.set(row.id,row);
      setTitles(next);
    }
    load().catch(()=>{ if (!controller.signal.aborted) fail(true); });
    return ()=>controller.abort();
  },[items,group,active,attempt]);
  return {titles, loading:pending.length>0 && !failed, failed:pending.length>0 && failed,
    retry:()=>retry(n=>n+1)};
}

// 完整来源放进可展开的时间行。短名相同才加上传日期或同日次序，保留原版号。
export function sourceNames(files:FileItem[]) {
  const hints = resumeHints(files);
  const names = new Map<string, {short:string; full:string; shortName:string; version:number}>();
  const seen = new Map<string,FileItem[]>();
  for (const file of files) {
    const name = Array.from(file.name.replace(/\.[^.]+$/, ""));
    const shortName = name.length>16 ? name.slice(0,9).join("")+"…"+name.slice(-5).join("") : name.join("");
    const title = shortName+" V"+file.version;
    const key = normalize(title);
    if (!seen.has(key)) seen.set(key,[]);
    seen.get(key)!.push(file);
    names.set(file.id,{short:title,shortName,version:file.version,full:file.name+" · V"+file.version+(hints.get(file.id) ?? "")});
  }
  for (const rows of seen.values()) {
    if (rows.length < 2) continue;
    const byDay = new Map<string,FileItem[]>();
    for (const file of rows) {
      const date = new Date(file.created_at).toLocaleDateString("zh-CN");
      if (!byDay.has(date)) byDay.set(date,[]);
      byDay.get(date)!.push(file);
    }
    for (const [date,day] of byDay) {
      day.sort((a,b)=>a.created_at.localeCompare(b.created_at));
      day.forEach((file,i)=>{
        const name = names.get(file.id)!;
        const suffix = " · "+date+" 上传"+(day.length>1 ? " 第 "+(i+1)+" 份" : "");
        name.short += suffix;
        name.shortName += suffix;
      });
    }
  }
  return names;
}

export function highlight(value:string, needle:string) {
  if (!needle) return value;
  const normalized=value.normalize("NFKC").toLowerCase();
  const index=normalized.indexOf(needle);
  if (index<0) return value;
  // 宽字符规范化可能改变偏移量，不能拿归一化的下标裁掉原字。
  if (normalized.length!==value.length) return <mark>{value}</mark>;
  return <>{value.slice(0,index)}<mark>{value.slice(index,index+needle.length)}</mark>{value.slice(index+needle.length)}</>;
}

export function matches(item:Recent, needle:string, row?:DirectoryTitles) {
  const hits: {text:string;target:DirectoryTarget}[] = [];
  if (!needle) return hits;
  if (row?.revision===item.revision) {
    for (const q of row.questions) if (normalize(q.text).includes(needle))
      hits.push({text:q.text,target:{questionId:q.id}});
    for (const m of row.materials) if (normalize(m.title).includes(needle))
      hits.push({text:m.title,target:{materialId:m.id}});
  } else if (item.title && item.current_id && normalize(item.title).includes(needle)) {
    hits.push({text:item.title,target:{questionId:item.current_id}});
  }
  return hits;
}

function shortTime(value:string) {
  const date = new Date(value);
  const today = new Date();
  if (today.toDateString()===date.toDateString()) return "今天 "+date.toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false});
  return date.getFullYear()===today.getFullYear()
    ? (date.getMonth()+1)+" 月 "+date.getDate()+" 日" : date.toLocaleDateString("zh-CN");
}

export function EntryRow({item,open,edit,disabled,needle,hits,source}: {
  item:Recent; open:OpenEntry; edit:()=>void; disabled:boolean; needle:string;
  hits:ReturnType<typeof matches>; source?:{short:string;full:string};
}) {
  const [more,setMore] = useState("");
  const full = source?.full || item.resume_label;
  const showSource = !!(needle && full && normalize(full).includes(needle));
  const title = showSource ? full : source?.short || full;
  const shortcut = hits.length===1 && !normalize(item.name).includes(needle) && !showSource ? hits[0].target : undefined;
  return <article className="prep-index-item">
    <div className="pi-line">
      <button className="pi-entry" type="button" disabled={disabled} onClick={()=>open(item.id,shortcut)}>
        <span className="pi-entry-main">
          <strong>{highlight(item.name,needle)}</strong>
          {!hits.length && item.title && <span className="pi-current" title={item.title}>{item.title}</span>}
        </span>
        {!!item.count && <span className="pi-progress">
          <small>{item.discussed} / {item.count} 题已讨论 · {item.organized} 题已整理</small>
          <span className="pi-meter" aria-hidden="true">
            <span style={{width:Math.min(100,100*item.discussed/item.count)+"%"}}/>
          </span>
          {item.has_draft && <small className="pi-draft">草稿待核对</small>}
        </span>}
        <Icon name="right" size={16} />
      </button>
      <button className="quiet pi-icon" type="button" title="改名或调整分组"
        aria-label={"改名或调整分组 · "+item.name} disabled={disabled} onClick={edit}><Icon name="edit" size={15} /></button>
    </div>
    {!!hits.length && <div className="pi-matches">
      {hits.slice(0,more===needle ? undefined : 3).map(({text,target})=>
        <button className="quiet pi-hit" key={target.materialId ?? target.questionId} disabled={disabled}
          onClick={()=>open(item.id,target)}>
          <span>{target.materialId ? "资料" : "问题"}</span>
          <span>{highlight(text,needle)}</span>
          <Icon name="right" size={14}/>
        </button>)}
      {hits.length>3 && <button className="quiet" type="button" onClick={()=>setMore(more===needle ? "" : needle)}>
        {more===needle ? "收起" : "再看 "+(hits.length-3)+" 项"}
      </button>}
    </div>}
    <details className="pi-meta">
      <summary>{title && <>{highlight(title,needle)} · </>}{shortTime(item.updated_at)} 更新
        {(item.last_turn || item.saved_answer) && <span> · 回看{item.last_turn ? item.saved_answer ? "原话与回答" : "原话" : "回答"}</span>}
      </summary>
      {full && <p><b>来自简历</b>{full}</p>}
      <p>上次更新 · {localTime(item.updated_at)}</p>
      {item.last_turn && <p><b>上次发言摘录</b>{item.last_turn}</p>}
      {item.saved_answer && <p><b>已确认的回答摘录</b>{item.saved_answer}</p>}
    </details>
  </article>;
}
