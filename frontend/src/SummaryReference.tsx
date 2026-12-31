import { useEffect, useMemo, useState } from "react";
import { PrepReference } from "./PrepReference";
import { Picker } from "./Picker";
import type { Action, Preview, Project, ReferenceChoice, SummaryChoice } from "./prepApi";
import { Icon } from "./ui";
import "./SummaryReference.css";

type Props = {
  project:Project; action:Action; range:Preview;
  change:(next:SummaryChoice)=>void;
};

// 预览只给出本机仍可选择的编号。片段以自己的编号取原话，不能退回已失效的整段。
function historyRows(project:Project, scope:Preview["summary_scope"]) {
  const lines = new Map(project.interview.map(t=>[t.id,t.text]));
  const titles = new Map(project.questions.map((q,i)=>[q.id,"第 "+(i+1)+" 题 · "+q.text]));
  for (const q of project.questions) {
    for (const t of q.turns) lines.set(t.id,t.text);
    for (const f of q.fragments ?? []) if (f.active) lines.set(f.id,f.text);
    for (const part of q.unprocessed ?? []) lines.set(part.id,part.text);
  }
  return (scope?.rows ?? []).map(row=>({
    ...row, text:lines.get(row.id) ?? "", group:row.question_id ?? "entry",
    title:row.question_id ? titles.get(row.question_id) ?? "题目讨论" : "整体讨论",
  }));
}

function match(text:string, needle:string) {
  const hit = needle ? text.toLowerCase().indexOf(needle) : -1;
  const start = Math.max(0,hit-22);
  const end = Math.max(110,hit+needle.length+44);
  return <>{start>0 && "…"}{hit<0 ? text.slice(0,end) : <>
    {text.slice(start,hit)}<mark>{text.slice(hit,hit+needle.length)}</mark>{text.slice(hit+needle.length,end)}
  </>}{end<text.length && "…"}</>;
}

export function SummaryReference({project,action,range,change}:Props) {
  const scope = range.summary_scope;
  const [open,expand] = useState(false);
  const [panel,setPanel] = useState<"materials"|"history">("history");
  const [group,setGroup] = useState("");
  const [query,setQuery] = useState("");
  const rows = useMemo(()=>historyRows(project,scope),[project,scope]);
  const groups = new Map(rows.map(s=>[s.group,s.title]));
  const sourceIds = new Set(project.sources.map(s=>s.id));
  const materials = range.sources.filter(s=>sourceIds.has(s.id));
  const assistants = range.sources.filter(s=>s.kind==="entry_assistant");
  const omitted = (action.summary_assistant_ids?.length ?? 0) - assistants.length;
  const sent = new Set(range.sources.map(s=>s.id));
  const picked = rows.filter(r=>sent.has(r.id));
  const custom = action.history_ids !== undefined;
  const limited = action.source_excerpt !== undefined;
  const count = (items:typeof rows) => new Set(items.map(r=>r.turn_id)).size;
  const fragments = picked.some(s=>s.turn_id!==s.id);
  const changingHistory = panel==="history" && !!rows.length && !limited;
  const needle = query.trim().toLowerCase();
  const filtered = rows.filter(r=>(!group || r.group===group)
    && (!needle || r.text.toLowerCase().includes(needle) || r.title.toLowerCase().includes(needle)));
  const materialIds = materials.map(s=>s.id);
  const barrier = !!range.over_limit || !!range.needs_selection;
  useEffect(()=>{ if (barrier) expand(true); },[barrier]);

  function adjustMaterials(next:ReferenceChoice) {
    // 只改材料时冻结本次已授权的发言范围。依赖被移除材料的旧回复由服务端排除。
    if (!next.include_context) return change(next);
    change(custom ? {...next,history_ids:action.history_ids}
      : {...next,summary_assistant_ids:assistants.map(s=>s.id)});
  }

  function select(ids:string[]) {
    change({source_ids:materialIds, include_context:true, history_ids:ids});
  }
  function toggle(id:string) {
    const next = new Set(picked.map(s=>s.id));
    if (next.has(id)) next.delete(id); else next.add(id);
    select([...next]);
  }
  const headline = limited ? "仅选段 "+Array.from(action.source_excerpt!).length+" 字 · 含条目名和分组 · 不带讨论" :
    [materials.filter(s=>s.kind!=="topic").length+" 份材料",
      rows.length ? "我的发言 "+count(picked)+"/"+count(rows)+" 条"+(fragments?"（含片段）":"") : "",
      assistants.length ? "助手最近 "+assistants.length+" 条" : picked.length ? "不带助手回复" : "不带讨论"
    ].filter(Boolean).join(" · ");
  return <div className="summary-range">
    <button type="button" className="quiet sr-toggle" aria-expanded={open} onClick={()=>expand(!open)}>
      <strong aria-live="polite">{headline}</strong>
      <span>{open?"收起":"调整范围"} <Icon name="chevron" size={14}/></span>
    </button>
    {omitted>0 && <div role="status">材料范围已变，排除了 {omitted} 条依赖原材料的助手回复。</div>}
    {barrier && <div role="alert">{range.over_limit
      ? "超过 60,000 字符，尚未发送。请减少材料或选择部分原话。"
      : "请至少选择一份材料或一条原话。"}</div>}
    {open && <div className="sr-options">
      <div className="sr-menu">
        {!!rows.length && <button type="button" className="quiet" aria-pressed={changingHistory}
          onClick={()=>setPanel("history")}>我的发言</button>}
        <button type="button" className="quiet" aria-pressed={!changingHistory}
          onClick={()=>setPanel("materials")}>材料 · {materials.length}</button>
        {!limited && (action.source_ids !== undefined || custom) &&
          <button className="quiet sr-reset" type="button" onClick={()=>change({})}>恢复默认材料和讨论</button>}
      </div>
      {changingHistory ? <>
        <div className="sr-filter">
          <Picker label="按讨论范围筛选" value={group} onChange={setGroup} placeholder="选题或查找题名"
            searchable={groups.size>1} options={[{value:"",label:"全部讨论"},
              ...Array.from(groups,([value,label])=>({value,label}))]} />
          <input type="search" value={query} aria-label="查找我的原话" placeholder="查找题目或原话"
            onChange={e=>setQuery(e.target.value)}/>
        </div>
        <div className="sr-actions">
          <span>手选原话时保留材料，只带对应题名，不带助手回复。</span>
          <button type="button" className="quiet" disabled={!filtered.length} onClick={()=>select(filtered.map(r=>r.id))}>
            {needle || group ? "只选匹配项" : "选全部原话"}</button>
          <button type="button" className="quiet" onClick={()=>select([])} disabled={!picked.length}>清空发言</button>
        </div>
        <div className="sr-lines">
          {filtered.map(r=><div className="sr-line" key={r.id}>
            <label>
              <input type="checkbox" checked={sent.has(r.id)} onChange={()=>toggle(r.id)}/>
              <span>
                <small>{r.title}{r.kind.startsWith("corrected_") ? " · 本人更正" : r.id!==r.turn_id ? " · 片段" : ""}</small>
                <span>{match(r.text,needle)}</span>
              </span>
            </label>
            <button type="button" className="quiet" onClick={()=>select([r.id])}>只选这条</button>
            {r.text.length>110 && <details><summary>整条原话 · {Array.from(r.text).length} 字</summary>
              <div className="prep-quote">{r.text}</div></details>}
          </div>)}
          {!filtered.length && "没有匹配的原话。"}
        </div>
      </> : <PrepReference project={project} value={action} range={range} change={adjustMaterials} summary/>}
    </div>}
  </div>;
}
