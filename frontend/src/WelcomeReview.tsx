import { useEffect, useState } from "react";
import { errorMessage, type WorkspaceData } from "./api";
import { useAgentMode } from "./AgentMode";
import { getMaterial, getRecommendations, getRecord, saveRecord, type Assessment, type Material,
  type Part, type ProfileRecord, type Recommendations, type Reply, type ReviewMode } from "./intakeApi";
import { readAutonomy, setAutonomy, type Autonomy } from "./dailyControlApi";
import { AssessmentView } from "./IntakeRecords";
import { TaskPrompt } from "./TaskPrompt";
import type { WelcomeTarget } from "./Welcome";
import { Companion, Header, Icon, Notice } from "./ui";
import { FeedbackLinks } from "./Feedback";
import "./WelcomeReview.css";

type Props = {
  mode: ReviewMode;
  onMode?: (mode: ReviewMode) => void;
  data: WorkspaceData; batchId?: string; back: () => void; prepare: (id:string) => void;
  start: (target: WelcomeTarget, browse?: "web"|"documents"|"resume", file?:File,
          entryId?:string, receipt?:string) => void;
};
type Report = { result:Assessment; requestId:string; usage:string };
const types = {job:"岗位", resume:"简历", material:"文档", note:"笔记", web:"链接摘录"};
const modes = {quick:"快速了解", deep:"深入了解"};

function MaterialRow({item, parts, suggested, replace}: {
  item:Material; parts:Part[]; suggested:Part[]; replace:(parts:Part[])=>void;
}) {
  const [original,setOriginal] = useState("");
  const [loading,setLoading] = useState(false);
  const [failure,fail] = useState("");
  const [excerpt,select] = useState<Part>();
  const [open,show] = useState(false);
  const present=parts.length>0;
  async function read(use:boolean) {
    if (use && suggested.length) {replace(suggested);return;}
    setLoading(true);
    fail("");
    try {
      const source=await getMaterial(item.id);
      if (!source.available || !source.text.trim() || source.revision!==item.revision) {
        fail(source.reason || "原文已变化，请重新读取。");return;
      }
      setOriginal(source.text);
      if (use && source.text.length<=12000) {
        replace([{id:item.id,revision:item.revision,text:source.text}]);
      } else show(true);
    } catch(e) {fail(errorMessage(e,"未读到这份资料。"));}
    finally {setLoading(false);}
  }
  function pick(field:HTMLTextAreaElement) {
    // DOM selection counts UTF-16 units in normalized text, the API counts original code points.
    const offset=(pos:number)=>{
      let end=0;
      for(let i=0;i<pos;i++)end+=original.startsWith("\r\n",end)?2:1;
      return end;
    };
    const a=offset(field.selectionStart), b=offset(field.selectionEnd);
    const text=original.slice(a,b),start=Array.from(original.slice(0,a)).length;
    select(text.trim()?{id:item.id,revision:item.revision,text,start,end:start+Array.from(text).length}:undefined);
  }
  return <div className="take-row">
    <div className="take-line">
      <label><input type="checkbox" checked={present} disabled={!item.available||loading}
        onChange={()=>present?replace([]):void read(true)} aria-label={item.label}/>
        <span><small>{types[item.type]}</small> {item.label}</span>
      </label>
      {item.available && <button className="quiet" disabled={loading} onClick={()=>show(!open)} aria-expanded={open}>
        {open?"收起":loading?"读取中…":present?parts.length+" 段":"查看"}</button>}
    </div>
    {(failure||item.reason)&&<small className="take-reason">{failure||item.reason}</small>}
    {open && <>
      {(present?parts:suggested).map((part,i)=><div key={i} className="take-piece">
        <div className="take-line"><small>{part.reason || "原文"}</small>
          {present&&<button className="quiet" onClick={()=>replace(parts.filter(p=>p!==part))}>移除此段</button>}
        </div><pre>{part.text}</pre>
      </div>)}
      {suggested.length>0 && <button className="quiet" onClick={()=>replace(suggested)}>恢复推荐</button>}
      {item.type!=="job" && (original ? <>
        <textarea readOnly rows={6} aria-label={item.label+"原文"} value={original} onSelect={e=>pick(e.currentTarget)}/>
        <button disabled={!excerpt} onClick={()=>{if(excerpt){replace([excerpt]);show(false);}}}>
          {excerpt?"只用选中的 "+excerpt.text.length+" 字":"在原文中选取一段"}</button>
      </> : <button className="quiet" disabled={loading} onClick={()=>void read(false)}>从原文另选</button>)}
    </>}
  </div>;
}

function ReadingScope({source, parts, change}: {
  source:Recommendations; parts:Part[]; change:(next:Part[])=>void;
}) {
  const [filter,search]=useState("");
  const visible=source.items.filter(i=>(i.label+types[i.type]).toLowerCase().includes(filter.trim().toLowerCase()));
  const missing=source.items.filter(i=>!i.available).length;
  return <details className="take-scope">
    <summary>查看或调整材料 · 已选 {new Set(parts.map(p=>p.id)).size} 项
      {missing>0 && <span className="take-reason"> · {missing} 项仅保留原件或记录</span>}</summary>
    <div className="take-line">
      {source.items.length>8&&<input type="search" placeholder="查找岗位或资料" value={filter} onChange={e=>search(e.target.value)}/>}
      <button className="quiet" onClick={()=>change(source.parts)}>恢复推荐</button>
      {!!parts.length&&<button className="quiet" onClick={()=>change([])}>清空选择</button>}
    </div>
    <div className="take-list">
      {visible.map(item=><MaterialRow key={item.id} item={item}
        parts={parts.filter(p=>p.id===item.id)} suggested={source.parts.filter(p=>p.id===item.id)}
        replace={next=>change([...parts.filter(p=>p.id!==item.id),...next])}/>)}
      {!visible.length&&<p>没有匹配的资料。</p>}
    </div>
  </details>;
}

function summary(source:Recommendations) {
  const all=source.items;
  const categories=[
    [all.filter(x=>x.type==="resume").length," 版简历"],
    [all.filter(x=>x.type==="job").length," 个岗位"],
    [all.filter(x=>x.kind==="note").length," 份资料"]
  ] as const;
  return categories.filter(([n])=>n>0).map(([n,t])=>n+t).join("、");
}

export function WelcomeReview({data,batchId,start,back,mode,onMode}:Props) {
  const custom=useAgentMode()==="custom";
  const [source,setSource]=useState<Recommendations>();
  const [parts,setParts]=useState<Part[]>([]);
  const [record,setRecord]=useState<ProfileRecord>();
  const [access,setAccess]=useState<Autonomy>();
  const [grant,allow]=useState(false);
  const [again,retry]=useState(0);
  const [error,setError]=useState("");
  const [sending,setSending]=useState(false);
  const [saving,setSaving]=useState(false);
  const [replies,setReplies]=useState<Reply[]>([]);
  const [text,setText]=useState("");
  const [correction,correct]=useState(false);
  const [lastReply,markLast]=useState(false);
  const [report,setReport]=useState<Report>();
  const [finish,wrap]=useState(false);
  const [chosen,choose]=useState<(string|null)[]>([]);
  const [edit,editMemories]=useState(false);
  const [organize,arrange]=useState(true);
  const [ungranted,grantError]=useState("");
  const busy=sending||saving;
  useEffect(()=>{
    if(!custom) return;
    const abort=new AbortController();
    void readAutonomy(abort.signal).then(a=>{if(!abort.signal.aborted)setAccess(a);}).catch(()=>{});
    return ()=>abort.abort();
  },[custom]);
  useEffect(()=>{
    let active=true;
    setError("");setSource(undefined);
    Promise.all([getRecommendations(mode),getRecord()]).then(([next,profile])=>{
      if (!active)return;
      setSource(next);setParts(next.parts);setRecord(profile);
    }).catch(e=>{if(active)setError(errorMessage(e,"无法读取本机资料。"));});
    return ()=>{active=false;};
  },[mode,again]);

  const current=report?.result;
  const question=current?.question??"";
  const answered=replies.filter(r=>r.question).length;
  const limit=source?.limit??(mode==="quick"?5:10);
  const proposed=text.trim()?[...replies,{question,text:text.trim(),correction}]:replies;
  const count=parts.length+proposed.length;
  const chars=parts.reduce((n,p)=>n+p.text.length,0)+proposed.reduce((n,p)=>n+p.text.length+p.question.length,0);
  const batch=data.imports.find(i=>i.id===batchId);
  const selected=chosen.flatMap((t,index)=>t===null?[]:[{index,text:t.trim()}]);
  const fileIds=new Set(parts.map(p=>p.id));
  const files=source?.items.filter(i=>i.type!=="job"&&fileIds.has(i.id))??[];
  const known=record?.assessment;
  const granted=access?.enabled && access.tools.includes("memory");
  const canGrant=custom&&access&&!access.enabled&&!access.message&&selected.length>0;
  const end=()=>{wrap(true);window.scrollTo(0,0);};
  const resume=()=>{wrap(false);window.scrollTo(0,0);};
  async function confirm() {
    if(!record||!report||busy)return;
    setSaving(true);setError("");
    try {
      const next=await saveRecord(record.revision,report.requestId,selected,report.result,
        organize?files.map(({id,revision})=>({id,revision})):[]);
      const prepared=next.prepared?.length??0;
      const receipt=(selected.length?"已确认 "+selected.length+" 条记忆":"已保存概况，未添加记忆")+
        (prepared?"，整理了 "+prepared+" 个备面条目":"")+"。";
      if(canGrant&&grant&&access) {
        try {
          await setAutonomy(access,{tools:["memory"],include_jd:false,use_pending:false,max_calls:2,max_tokens:1024});
        } catch {
          grantError(receipt+"查阅权限尚未核实，可在「助手权限与记忆」查看。");return;
        }
      }
      start("later",undefined,undefined,undefined,receipt);
    } catch(e) {setError(errorMessage(e,"未收到保存结果，请先查看「对我的了解」。"));}
    finally {setSaving(false);}
  }
  const feedback = <FeedbackLinks agent />;
  const assessment = current && <details className="take-report">
    <summary>查看完整评估与出处</summary>
    <AssessmentView value={current} hideQuestion/>
    <small>{report?.usage}</small>
  </details>;
  const controls = source && record && !finish && <div className="take-dialog">
    {report&&<div className="take-current" aria-live="polite">
      {replies.length>1&&<details><summary>前面的对话 · {replies.length-1} 轮</summary>
        {replies.slice(0,-1).map((r,i)=><div key={i}><p>{r.question||"补充"}</p><p className="take-mine">{r.text}</p></div>)}</details>}
      {replies.length>0&&<p className="take-mine">{replies.at(-1)?.text}</p>}
      <p className="take-answer">{current?.reply||current?.priority.reason}</p>
      <h2>{question || "还有哪些地方需要更正？"}</h2>
    </div>}
    <div className="take-composer">
      <textarea aria-label={report?"你的回答":"补充情况"}
        placeholder={report?"照你的实际情况说就好…":"还有什么想让我知道的？（选填）"}
        rows={report?3:2} maxLength={report?3000:6000} disabled={busy}
        value={text} onChange={e=>setText(e.target.value)}/>
      {report&&text.trim()&&<div className="take-options"><label className="take-correct">
        <input type="checkbox" checked={correction} disabled={busy} onChange={e=>correct(e.target.checked)}/>
        纠正之前的信息</label>
        {answered+1<limit&&<label className="take-correct">
          <input type="checkbox" checked={lastReply} disabled={busy} onChange={e=>markLast(e.target.checked)}/>
          回答后结束</label>}</div>}
      {count>200||chars>60000||proposed.length>20
        ? <p role="alert" className="take-reason">内容太多了，请减少材料或缩短补充。</p>
        : count>0&&(!report||!!text.trim())?
          <TaskPrompt<Assessment> mode="assessment" disabled={saving}
            chatScope={report?"材料与回答":"本轮内容"} label={report?lastReply||answered+1>=limit?"发送并收尾":"发送回答":"发送并开始"}
            payload={{revision:record.revision,materials:parts,replies:proposed,mode,finish:!!report&&lastReply}}
            onChatBusy={setSending}
            onResult={(result,receipt)=>{
              setReplies(proposed);setText("");correct(false);markLast(false);setError("");
              const usage=receipt.input_tokens==null||receipt.output_tokens==null?"具体用量请查看平台。":
                "本次输入 "+receipt.input_tokens+"、输出 "+receipt.output_tokens+" tokens。";
              setReport({result,requestId:receipt.request_id,usage});
              choose(result.memories.map(m=>m.text));editMemories(false);allow(false);
              wrap(lastReply || !result.question || proposed.filter(r=>r.question).length>=limit);
              window.scrollTo(0,0);
            }}/>
          : null}
    </div>
    {report&&<div className="take-ops">
      {!text.trim()&&<button className="quiet" onClick={end} disabled={busy}>先聊到这里</button>}
      {!text.trim() && feedback}
    </div>}
    {assessment}
  </div>;

  return <div className="welcome">
    <Header>
      {!report&&<button className="quiet" disabled={busy} onClick={back}>
        <Icon name="back" size={16}/>返回资料</button>}
      <button className="quiet" disabled={busy} onClick={()=>start("later")}>
        {report&&!ungranted?"不保存，回书桌":"稍后再说"}</button>
    </Header>
    <main className="welcome-main welcome-review">
      <div className="intro-title"><h1>{ungranted?"已保存求职概况":finish?"以后，从这里接着聊":report?"再了解你一点":"先了解一下你的近况"}</h1>
        <Companion className="intro-companion" size={62}/></div>
      {ungranted?<div className="take-content">
        <Notice>{ungranted}</Notice><button onClick={()=>start("control")}>查看查阅权限</button>
        <button className="primary" onClick={()=>start("later")}>进入书桌</button>
      </div>:<section className="take-content">
        {!report&&<>
          {onMode&&<div className="welcome-options" role="group" aria-label="了解程度">
            {(["quick","deep"] as const).map(key=>
              <button key={key} disabled={busy} aria-pressed={mode===key}
                onClick={()=>{if(mode!==key){setSource(undefined);onMode(key);}}}>{modes[key]}</button>)}
          </div>}
          {source ? <>
            <p className="take-intro">{source.items.length?"我找到了 "+summary(source)+"。":"先说说你最近在准备什么吧。"}</p>
            {batch && batch.saved+(batch.skipped??0)<batch.total && <small>表格里还有待核对的行，先用已保存的岗位。</small>}
            {known&&<details><summary>上次的求职概况</summary><AssessmentView value={known}/></details>}
          </> : !error && <p role="status">正在本机整理材料…</p>}
        </>}
        {source&&!finish&&(!report||!!text.trim())&&source.items.length>0&&
          <fieldset disabled={busy}><ReadingScope key={mode} source={source} parts={parts} change={setParts}/></fieldset>}
        {controls}
        {current&&finish&&<fieldset disabled={busy} className="take-finish">
          {!!current.reply && <p className="take-answer">{current.reply}</p>}
          <div className="take-next"><div className="take-line"><small>建议先做</small>{feedback}</div><strong>{current.priority.text}</strong>
            {current.priority.reason!==current.reply&&<p>{current.priority.reason}</p>}</div>
          {assessment}
          <div className="take-line"><h2>我准备记住的内容</h2>
            {current.memories.length>0&&<button className="quiet" onClick={()=>editMemories(!edit)}>{edit?"收起":"调整"}</button>}
          </div>
          {current.memories.length===0&&<p>这次还没有足够确定的内容，可以先保存评估，之后再补充。</p>}
          {current.memories.map((m,i)=>!edit && chosen[i]===null?null:
            <div key={i} className="take-memory">
              {edit?<><label><input type="checkbox" checked={chosen[i]!==null}
                onChange={e=>choose(chosen.map((x,n)=>n===i?(e.target.checked?m.text:null):x))}/>
                {chosen[i]===null?m.text:"记住这条"}</label>
                {chosen[i]!==null&&<textarea aria-label={"修订第 "+(i+1)+" 条"} rows={2} maxLength={1000}
                  value={chosen[i]??""} onChange={e=>choose(chosen.map((x,n)=>n===i?e.target.value:x))}/>}</>:
                <><Icon name="check" size={16}/><span>{chosen[i]}</span></>}
            </div>)}
          {known&&<p className="take-reason">确认后会替换上次的评估和已确认内容。</p>}
          {!!files.length&&<div className="take-arrange">
            <label><input type="checkbox" checked={organize} onChange={e=>arrange(e.target.checked)}/>
              <span>用所选的 {files.length} 份本机资料整理备面条目</span></label>
            <details><summary>查看整理范围</summary>{files.map(f=><p key={f.id}>{f.label}</p>)}</details>
          </div>}
          {canGrant&&<div className="take-access">
            <label><input type="checkbox" checked={grant} onChange={e=>allow(e.target.checked)}/>
              <span>允许书桌在今后的回答中按需查阅日常记忆</span></label>
            {grant&&<p>可将已确认的概况和相关日常记忆发给 {access.model}（{access.host}）。每次提问最多调用 2 次，每次最多输出 1,024 tokens，可能计费。跨重启有效，可在「助手权限与记忆」撤回。</p>}
          </div>}
          {!!current.memories.length&&!selected.length&&<small>只保存概况，不添加记忆。</small>}
          {custom&&!!selected.length&&!granted&&!canGrant&&<small>书桌尚未获准查阅记忆，可在「助手权限与记忆」开启。</small>}
          <div className="take-bottom">
            {answered<limit&&<button className="quiet" onClick={resume}>{question?"接着聊":"补充或更正"}</button>}
            <button className="primary" disabled={selected.some(e=>!e.text)} onClick={()=>void confirm()}>
              {saving?"正在整理…":known?"确认替换并进入书桌":"确认并进入书桌"}<Icon name="arrow" size={16}/>
            </button>
          </div>
        </fieldset>}
        {error&&<Notice error>{error}
          {!source&&<button onClick={()=>retry(again+1)}>重新读取</button>}</Notice>}
      </section>}
    </main>
  </div>;
}
