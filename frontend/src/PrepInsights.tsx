import { useState } from "react";
import type { PrepActions } from "./Prep";
import type { EntryFact, EntrySuggestion, Evidence, InsightKind, Project } from "./prepApi";
import { EvidenceList } from "./PrepProject";
import { Icon } from "./ui";

const categories: Record<InsightKind,string> = {
  context:"背景", contribution:"本人贡献", team:"团队与他人", detail:"做法与结果",
  idea:"个人想法", inference:"助手推测 · 待核实", open:"待确认",
};

type Props = PrepActions & { project: Project; locate: (source:string) => void };
type Common = Pick<Props,"project"|"edit"|"locate">;

function Origin({project, evidence, locate}: Pick<Props,"project"|"locate"> & {evidence:Evidence[]}) {
  const turnIds = new Set([...project.interview, ...project.questions.flatMap(q => q.turns)].map(t => t.id));
  return <div className="pi-origin">
    {evidence.map((ref,i) => <div key={i}>
      <EvidenceList project={project} evidence={[ref]} />
      {turnIds.has(ref.source) && <button className="quiet" onClick={() => locate(ref.source)}>
        回到这段对话 <Icon name="arrow" size={13}/>
      </button>}
    </div>)}
  </div>;
}

function Fact({fact,project,edit,locate,index}:Common & {fact:EntryFact; index:number}) {
  const [open,setOpen] = useState(false);
  const [change,setChange] = useState<"edit"|"dismiss">();
  const [expanded,setExpanded] = useState(false);
  const [text,setText] = useState(fact.text);
  const [kind,setKind] = useState(fact.kind);
  const tentative = fact.kind==="inference" || fact.kind==="open";
  return <li className={"pi-fact" + (tentative ? " tentative" : "")}>
    <div className="pi-fact-line">
      <span className="pi-fact-label">{categories[fact.kind]}</span>
      <div>
        {fact.text.length > 65 && !expanded ? fact.text.slice(0,60)+"…" : fact.text}
        {fact.text.length > 65 && <button className="quiet read-rest" onClick={()=>setExpanded(!expanded)}>
          {expanded ? "收起" : "展开"}
        </button>}
        {fact.corrected && <small className="pi-by-me">本人更正</small>}
      </div>
      <span className="pi-fact-tools">
        <button className="pi-footnote quiet" aria-label={"查看依据 "+index}
          title="查看依据" aria-expanded={open} onClick={()=>setOpen(!open)}>{index}</button>
        <button className="quiet pi-fact-edit" title="纠正" aria-label={"纠正"+categories[fact.kind]}
          onClick={()=>{ setChange("edit");setText(fact.text);setKind(fact.kind); }}>
          <Icon name="edit" size={14}/>
        </button>
      </span>
    </div>
    {open && <Origin project={project} evidence={fact.evidence} locate={locate} />}
    {change === "edit" && <div className="pi-correct">
      <label>纠正这条理解
        <textarea rows={3} autoFocus maxLength={240} value={text} onChange={e=>setText(e.target.value)}/>
      </label>
      <div className="prep-row">
        <select aria-label="这条内容的归属" value={kind} onChange={e=>setKind(e.target.value as InsightKind)}>
          {Object.entries(categories).map(([k,title])=><option key={k} value={k}>{title}</option>)}
        </select>
        <div className="prep-buttons">
          <button className="quiet" onClick={()=>setChange("dismiss")}>移除</button>
          <button className="quiet" onClick={()=>setChange(undefined)}>取消</button>
          <button className="primary" disabled={text.trim().length<2 || (text.trim()===fact.text && kind===fact.kind)}
            onClick={async ()=>{
              if (await edit({op:"revise_fact", insight_id:fact.id, text:text.trim(), insight_kind:kind})) {
                setOpen(false);setChange(undefined);
              }
            }}>保存更正</button>
        </div>
      </div>
    </div>}
    {change === "dismiss" && <div className="prep-row pi-correct">
      <p>移除这条理解，原始资料和讨论保留。</p>
      <div className="prep-buttons">
        <button className="quiet" onClick={()=>setChange(undefined)}>取消</button>
        <button onClick={()=>edit({op:"dismiss",insight_id:fact.id})}>确认移除</button>
      </div>
    </div>}
  </li>;
}

function displayFacts(project: Project) {
  const facts = project.understanding?.facts ?? [];
  const materials = new Map(project.sources.map(s=>[s.id, s.kind]));
  const priority = (fact:EntryFact) => {
    if (fact.corrected) return 0;
    if (fact.kind==="context" && fact.evidence.some(e=>["project","resume_excerpt"].includes(materials.get(e.source) ?? ""))) return 1;
    return fact.evidence.every(e=>materials.get(e.source)==="reference") ? 3 : 2;
  };
  const order:InsightKind[] = ["context","contribution","detail","team","idea","open","inference"];
  const ranked = [...facts].sort((a,b)=>order.indexOf(a.kind)-order.indexOf(b.kind) || priority(a)-priority(b));
  // 折叠时给三类信息各留一席。其余项接在后面，展开时不换序、不改变引文对应关系。
  const lead = new Set<EntryFact>();
  for (const kind of ["context","contribution","detail"]) {
    const first = ranked.find(f=>f.kind===kind);
    if (first) lead.add(first);
  }
  for (const fact of ranked) {
    if (lead.size===3) break;
    if (["context","contribution","detail","team"].includes(fact.kind) && priority(fact)<3) lead.add(fact);
  }
  return [...lead, ...ranked.filter(f=>!lead.has(f))];
}

export function Understanding({project, edit, preview, locate, limited}: Props & {limited?:boolean}) {
  const [all,setAll] = useState(false);
  const facts = displayFacts(project);
  const hasEvidence = project.sources.some(s=>s.kind!=="topic" && !s.link_only && !s.unavailable)
    || !!project.interview.length || project.questions.some(q=>q.turns.length);
  if (!hasEvidence && !facts.length) return null;
  const projectLabel = project.category.includes("项目");
  const heading = projectLabel ? "助手对项目的理解" : "助手对这段内容的理解";
  const summarize = () => preview({mode:"prep_chat",summarize:true});
  if (facts.length === 0) return <section className="pi-collect" aria-label={heading}>
    <button className="quiet" onClick={summarize}><Icon name="spark" size={16}/>
      {limited ? "让助手梳理本次所选材料" : project.interview.length || project.questions.some(q=>q.turns.length)
        ? "让助手梳理已有讨论和材料" : "让助手梳理现有材料"}
    </button>
    {project.summary_updated === false && <p role="status">本次未能梳理出有依据的内容，保留原记录。</p>}
    {project.summary_updated === true && <p role="status">还没有可确认的具体经历，可以继续补充。</p>}
  </section>;
  return <section className="pi-insights" aria-label={heading}>
    <div className="pi-section-title">
      <h2>{heading}</h2>
      <button className="quiet" title="根据现有材料与讨论重新梳理" onClick={summarize}>
        <Icon name="refresh" size={14}/>{limited ? "梳理所选材料" : "重新梳理"}
      </button>
    </div>
    {project.summary_updated === false && <p className="hint" role="status">本次未能梳理出有依据的内容，保留上次记录。</p>}
    {project.summary_updated === true && <p className="hint" role="status">已按本次确认的范围梳理。</p>}
    <ol className="pi-facts">
      {facts.slice(0,all?undefined:3).map((fact,i)=><Fact key={fact.id} fact={fact}
        project={project} edit={edit} locate={locate} index={i+1} />)}
    </ol>
    {facts.length > 3 && <button className="quiet pi-expand" onClick={()=>setAll(!all)}>
      {all?"收起":"查看其余 "+(facts.length-3)+" 条"} <Icon name="chevron" size={14}/>
    </button>}
  </section>;
}

type Practice = (next:string, sources:string[])=>void;
function Suggestion({project, tip, edit, locate, practice}:Common & {tip:EntrySuggestion;practice:Practice}) {
  const [open,setOpen] = useState(false);
  return <article className="pi-suggestion">
    <div className="pi-tip-head">
      <strong>{tip.text}</strong>
      <button className="quiet" title={tip.next} onClick={()=>practice(tip.next,tip.evidence.map(ref=>ref.source))}>练这个方向</button>
    </div>
    <p>{tip.reason}</p>
    <div className="pi-tip-actions">
      <button className="quiet" aria-expanded={open} onClick={()=>setOpen(!open)}>{open?"收起":"查看依据"}</button>
      <button className="quiet" onClick={()=>edit({op:"dismiss",insight_id:tip.id})}>标为已解决</button>
    </div>
    {open && <Origin project={project} evidence={tip.evidence} locate={locate} />}
  </article>;
}

export function Suggestions({project,edit,locate,practice}:Common & {practice:Practice}) {
  const tips=project.understanding?.suggestions ?? [];
  const resolved=project.understanding?.resolved ?? [];
  const [all,setAll]=useState(false);
  if (!tips.length && !resolved.length) return null;
  return <section className="pi-suggestions" aria-label="接下来可以练">
    {!!tips.length && <h2><Icon name="compass" size={18}/>接下来可以练</h2>}
    {tips.slice(0,all?undefined:1).map(tip=><Suggestion key={tip.id} tip={tip} project={project} edit={edit} locate={locate} practice={practice}/>)}
    {tips.length > 1 && <button className="quiet pi-expand" onClick={()=>setAll(!all)} aria-expanded={all}>
      {all?"收起":"还有 "+(tips.length-1)+" 个建议"} <Icon name="chevron" size={14}/>
    </button>}
    {!!resolved.length && <details className="pi-resolved">
      <summary>已解决的建议 · {resolved.length}</summary>
      {resolved.map(tip=><div className="pi-tip-head" key={tip.id}>
        <span>{tip.text}</span>
        <button className="quiet" onClick={()=>edit({op:"restore_tip",insight_id:tip.id})}>恢复练习</button>
      </div>)}
    </details>}
  </section>;
}
