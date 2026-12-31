import { useEffect, useState } from "react";
import { errorMessage, request } from "./api";
import { prep, type MemoryKind } from "./prepApi";
import { Picker, type PickerOption } from "./Picker";

type Entry = {id:string; kind:MemoryKind; text:string};
type Group = {project_name:string; question:string; fragments: Entry[]};
type Source = Entry & {label:string};

const prompts:Record<MemoryKind,[string,string]> = {
  personal:["本人经历","你亲自做的哪一步能说明这项要求？这版简历中写清楚了吗？"],
  team:["团队分工","如果举这个例子，哪些是团队的工作，哪一步可以明确归到你自己？"],
  idea:["当时的想法","这条想法后来落地了吗？可以把已完成的工作和设想分开说明。"],
  difficulty:["当时的卡点","如果面试官围绕这项要求换个条件追问，你现在会怎么处理当时的卡点？"],
  method:["有效做法","这个做法适用于这项要求吗？可以准备一个具体的使用条件和结果。"],
  preference:["本人偏好","这条偏好今天仍适用吗？可以按适合你的方式准备这项要求。"],
  episode:["当时的记录","这段记录里有能说明这项要求的具体行动吗？先核对当时的分工。"],
};

// 保留长句的首尾用于辨认。搜索仍匹配整条，选中后下方逐字显示原话。
function noteOptions(items:Source[]):PickerOption[] {
  const counts = new Map<string,number>();
  const rows = items.map(item=>{
    const chars = Array.from(item.text.trim());
    const label = chars.length>28 ? chars.slice(0,15).join("")+"…"+chars.slice(-10).join("") : item.text;
    const detail = prompts[item.kind][0]+" · "+item.label;
    const key = label+"\n"+detail;
    counts.set(key,(counts.get(key) ?? 0)+1);
    return {value:item.id,label,detail,keywords:item.text,key};
  });
  return rows.map(({key,...row},i)=>counts.get(key)!>1 ? {
    ...row,detail:"记录 "+(i+1)+" · "+row.detail,
  } : row);
}

// 只挂在已经返回的对照项下。组件没有写入口，也不向对照、继续提问或网申交接返回数据。
export function ComparisonNote({requirements}:{requirements:string[]}) {
  const [open,show] = useState(false);
  return <details onToggle={e=>show(e.currentTarget.open)}>
    <summary>选一条个人经验，补充核对</summary>
    {open && <LocalNote requirements={requirements}/>}
  </details>;
}

function LocalNote({requirements}:{requirements:string[]}) {
  const [index,choose] = useState(0);
  const [scope,read] = useState("");
  const [items,setItems] = useState<Source[]>();
  const [error,fail] = useState("");
  const [id,select] = useState("");
  const [revision,recheck] = useState(0);
  useEffect(()=>{
    if (!scope) return;
    const controller = new AbortController();
    const signal = controller.signal;
    async function load() {
      const rows = scope==="project"
        ? (await request<{items:Group[]}>("/agent-access/knowledge","GET",undefined,signal))
          .items.flatMap(g=>g.fragments.map(f=>({...f,label:g.project_name+" · "+g.question})))
        : (await prep.reviews(signal)).map(f=>({...f,label:f.label+" · "+new Date(f.created_at).toLocaleString("zh-CN")}));
      if (!signal.aborted) setItems(rows);
    }
    void load().catch(e=>{if (!signal.aborted) fail(errorMessage(e,"未能读取有效经验。"));});
    function refresh() { setItems(undefined); fail(""); recheck(n=>n+1); }
    window.addEventListener("focus",refresh);
    return ()=>{ controller.abort(); window.removeEventListener("focus",refresh); };
  },[scope,revision]);
  const item = items?.find(i=>i.id===id);
  return <div className="compare-fields">
    <p className="hint">仅在本机查看，不计入匹配结论，也不随追问或网申发送。</p>
    <label>想核对的岗位要求
      <Picker label="想核对的岗位要求" value={String(index)} placeholder="搜索岗位要求"
        onChange={value=>{choose(Number(value));select("");}}
        options={requirements.map((jd,i)=>({value:String(i),label:jd}))}/>
    </label>
    <label>从哪里选经验
      <select value={scope} onChange={e=>{read(e.target.value); select("");setItems(undefined);fail("");}}>
        <option value="">选择本机记录</option><option value="project">备面条目</option><option value="review">面试复盘</option>
      </select>
    </label>
    {error && <p role="alert">{error}</p>}
    {scope && !error && !items && <p role="status">正在读取本机记录…</p>}
    {items && (items.length ?
      <label>选一条有关的原话
        <Picker label="选一条有关的原话" value={item?.id ?? ""} onChange={select}
          placeholder="按来源或内容查找" options={[
            {value:"",label:"请选择"},
            ...noteOptions(items),
          ]}/>
      </label>
    :<p className="hint">这里还没有有效的经验。</p>)}
    {item && <div className="handoff-summary">
      <strong>{prompts[item.kind][0]} · {item.label}</strong>
      <p>{item.text}</p><strong>关于「{requirements[index]}」</strong>
      <p>{prompts[item.kind][1]}</p>
    </div>}
  </div>;
}
