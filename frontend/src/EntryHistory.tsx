import { useRef, useState } from "react";
import type { Project } from "./prepApi";
import { localTime } from "./Drawer";
import { Icon } from "./ui";

export function EntryHistory({project, locate}:{project:Project;locate:(id:string)=>void}) {
  const [open,show] = useState(false);
  const [query,search] = useState("");
  const box = useRef<HTMLInputElement>(null);
  if (!project.interview.length && !project.questions.some(q=>q.turns.length)) return null;
  const needle=query.trim().toLocaleLowerCase();
  const matches = open ? [
    ...project.interview.map(turn=>({turn,label:"整体讨论"})),
    ...project.questions.flatMap(q=>q.turns.map(turn=>({turn,label:q.text})))
  ].filter(({turn,label})=>(label+" "+turn.text).toLocaleLowerCase().includes(needle))
    .sort((a,b)=>(b.turn.ordinal??0)-(a.turn.ordinal??0)) : [];
  return <div className="entry-lookup">
    <button type="button" className="quiet" aria-expanded={open} title="查找本条目的讨论"
      onClick={()=>{show(!open);requestAnimationFrame(()=>box.current?.focus());}}>
      <Icon name="search" size={16}/>查找讨论
    </button>
    {open && <div className="entry-search-panel" onKeyDown={e=>{
      if(e.key==="Escape"){e.preventDefault();e.stopPropagation();show(false);}
    }}>
      <div className="prep-row">
        <input ref={box} type="search" placeholder="搜索题目或对话里的原话" aria-label="搜索题目或对话"
          value={query} onChange={e=>search(e.target.value)}/>
        <button className="quiet" aria-label="关闭查找" onClick={()=>show(false)}><Icon name="close"/></button>
      </div>
      {matches.length===0 && <p>没找到相符的发言。</p>}
      {matches.map(({turn,label})=>{
        const start=needle?Math.max(0,turn.text.toLocaleLowerCase().indexOf(needle)-24):0;
        return <button key={turn.id} className="entry-match" onClick={()=>{show(false);locate(turn.id);}}>
          <small>{turn.role==="user"?"我":"InterviewGo"} · {localTime(turn.created_at)} · {label}</small>
          <span>{start>0?"…":""}{turn.text.slice(start,start+110)}</span>
        </button>;
      })}
    </div>}
  </div>;
}
