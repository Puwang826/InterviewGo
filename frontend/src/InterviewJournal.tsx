import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage, request, type FileItem } from "./api";
import { interviews, ivPost, type Activity, type Evidence, type Insight, type Journal, type Round, type Segment } from "./interviewApi";
import { RecordingNotes } from "./RecordingNotes";
import { SessionPrep } from "./SessionPrep";
import { TaskPrompt } from "./TaskPrompt";
import { Companion, Icon, Notice } from "./ui";
import "./ReviewDiscussion.css";

type Props = {round:Round; files:FileItem[]; initialPanel?:Panel; onReviewActive?:(active:boolean)=>void};
type Panel = "prep"|"notes"|"review";
type Seek = (s:Segment)=>void;
const pathFor = (id:string) => "/rounds/" + encodeURIComponent(id) + "/journal";
const stamp = (s:string) => new Date(s).toLocaleString("zh-CN",{hour12:false});
const roles:Record<string,string> = {
  question:"原问",answer:"现场回答",followup:"追问",supplement:"补答",other:"其他",uncertain:"待核对",note:"笔记",
};
const speakers = {candidate:"我",interviewer:"面试官",unknown:"说话人未知"};
const toggle = (ids:string[],id:string)=>ids.includes(id)?ids.filter(k=>k!==id):[...ids,id];
function at(ms:number|null) {
  if (ms == null) return "";
  const fraction = ms%1000 ? "."+String(ms%1000).padStart(3,"0").replace(/0+$/,"") : "";
  return Math.floor(ms/60000)+":"+String(Math.floor(ms/1000)%60).padStart(2,"0")+fraction;
}

export function InterviewJournal({round,files,initialPanel,onReviewActive}:Props) {
  const [journal, setJournal] = useState<Journal>();
  const [error, fail] = useState("");
  const [chosen, setPanel] = useState<Panel | undefined>(initialPanel);
  const count = journal ? journal.segments.length + journal.recordings.length : 0;
  const past = round.start && Date.parse(round.end ?? round.start) <= Date.now();
  // 结果未出也能直接看到上次记下的内容，显式跳转和手选标签优先。
  const panel = chosen ?? (round.status==="finished" || (past && count) ? "notes" : "prep");
  useEffect(()=>{
    if (panel!=="review" || !onReviewActive) return;
    onReviewActive(true);
    return ()=>onReviewActive(false);
  },[panel,onReviewActive]);
  const [cue, setCue] = useState<{id:string;start:number;end?:number}>();
  const [picked, setPicked] = useState<string[]>([]);
  const serial = useRef(0);
  const audio = useRef<HTMLDivElement>(null);
  const refresh = useCallback(()=>{
    const token = ++serial.current;
    request<Journal>(interviews+pathFor(round.id)).then(value => {
      if (token === serial.current) { setJournal(value); fail(""); }
    }).catch(e=>{ if (token === serial.current) fail(errorMessage(e,"无法打开本轮材料。")); });
  },[round.id]);
  useEffect(()=>{ refresh(); return ()=>{ ++serial.current; }; },[refresh]);
  function view(p:Panel) { setPanel(p); }
  function seek(s:Segment) {
    if (!s.recording_id) return;
    setCue({id:s.recording_id,start:s.start_ms ?? 0,end:s.end_ms ?? undefined});
    view("notes");
    requestAnimationFrame(()=>audio.current?.scrollIntoView({block:"start"}));
  }
  const [idea, setIdea] = useState("");
  const [sending, setSending] = useState(false);
  return <div className="iv-stack">
    {error && <Notice error>{error}<button onClick={refresh}>刷新本轮</button></Notice>}
    {!journal && !error && <p role="status">正在读取本轮材料…</p>}
    {journal && <>
      <nav className="iv-tabs" aria-label="本轮材料">
        <button disabled={sending} aria-pressed={panel==="prep"} onClick={()=>view("prep")}>本场准备</button>
        <button disabled={sending} aria-pressed={panel==="notes"} onClick={()=>view("notes")}
          aria-description={count ? `已保存 ${count} 条` : undefined}>
          面后记录{count > 0 && <small aria-hidden="true"> {count}</small>}
        </button>
        <button disabled={sending} aria-pressed={panel==="review"} onClick={()=>view("review")}>开始复盘</button>
      </nav>
      {panel === "prep" && <SessionPrep round={round} files={files} journal={journal} refresh={refresh} />}
      <div hidden={panel!=="notes"}>
        {!!journal.segments.length && <section className="iv-stack iv-captured">
          <h2>已存的现场记录</h2>
          {journal.segments.map(s=><div key={s.id}>
            <SegmentText segment={s} seek={seek}/>
            <button className="quiet" onClick={()=>{setPicked([s.id]); view("review");}}>讨论这段</button>
          </div>)}
        </section>}
        <div ref={audio}>
          <RecordingNotes roundId={round.id} revision={journal.revision} recordings={journal.recordings}
            cue={cue} refresh={refresh} />
        </div>
      </div>
      {panel==="review" && <Review journal={journal} round={round} refresh={refresh} seek={seek}
        picked={picked} setPicked={setPicked} sending={sending} setSending={setSending} idea={idea} setIdea={setIdea} notes={()=>view("notes")} />}
    </>}
  </div>;
}

function SegmentText({segment:s,seek}: {segment:Segment;seek:Seek}) {
  return <>
    <div className="iv-inline">
      <small>{s.kind==="note" ? "本人笔记" : speakers[s.speaker]} {s.uncertain ? " · 待核对" : ""}</small>
      {s.recording_id && <button className="quiet" onClick={()=>seek(s)}>定位回听 {at(s.start_ms)}{s.end_ms != null && " – "+at(s.end_ms)}</button>}
    </div>
    <p className="iv-verbatim">{s.text}</p>
  </>;
}

function ReviewFacts({journal,refresh}:{journal:Journal;refresh:()=>void}) {
  const [editing, edit] = useState<Insight>();
  const [text, write] = useState("");
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  async function change(f:Insight,action:string) {
    if (busy || (action==="delete" && !window.confirm("删除这条经验？将停止复用，原始讨论仍保留在本轮。"))) return;
    wait(true); fail("");
    try {
      await ivPost(pathFor(journal.round_id),{action,operation_id:crypto.randomUUID(),target:f.id,
        revision:journal.revision,...(action==="correct"?{text:text.trim()}:{})});
      edit(undefined); refresh();
    } catch (e) { fail(errorMessage(e,"更新失败。请核对当前状态。")); }
    finally { wait(false); }
  }
  if (!journal.fragments.length) return null;
  return <section className="iv-stack iv-panel">
    <h3>可用于下次准备的经验</h3>
    {error && <Notice error>{error}</Notice>}
    {journal.fragments.map(f=><div key={f.id}>
      <small>{f.kind==="difficulty"?"这次的卡点":"有效做法"} · {stamp(f.created_at)}</small>
      <p className="iv-verbatim">{f.text}</p>
      <details><summary>查看本人原话</summary>
        <p className="iv-verbatim">{journal.activity.find(a=>a.id===f.source)?.goal}</p>
      </details>
      {editing?.id===f.id ? <>
        <textarea aria-label="更正经验" value={text} onChange={e=>write(e.target.value)} maxLength={3000} />
        <div className="desk-actions">
          <button disabled={busy || !text.trim()} onClick={()=>void change(f,"correct")}>保存更正</button>
          <button disabled={busy} className="quiet" onClick={()=>edit(undefined)}>取消</button>
        </div>
      </> : <fieldset className="desk-actions" disabled={busy}>
        <button className="quiet" onClick={()=>{edit(f);write(f.text);}}>纠正</button>
        {f.kind==="difficulty" && <button className="quiet" onClick={()=>void change(f,"resolve")}>已解决</button>}
        <button className="quiet" onClick={()=>void change(f,"disable")}>停用</button>
        <button className="quiet" onClick={()=>void change(f,"delete")}>删除经验</button>
      </fieldset>}
    </div>)}
  </section>;
}

function Citations({items,activity,journal,seek}: {items?:Evidence[];activity:Activity;journal:Journal;seek:Seek}) {
  if (!items?.length) return null;
  return <details><summary>核对依据 · {items.length}</summary>
    {items.map((e,i)=>{
      const s=journal.segments.find(x=>x.id===activity.refs?.[e.ref]?.id);
      return <blockquote key={i} className="iv-verbatim">
        <small>{s ? (s.kind==="note"?"现场笔记":speakers[s.speaker]) : "本人讨论"}</small>
        <p>{e.quote}</p>
        {s?.recording_id && <button className="quiet" onClick={()=>seek(s)}>定位回听 {at(s.start_ms)}</button>}
      </blockquote>;
    })}
  </details>;
}


type ReviewProps = {
  journal:Journal; round:Round; refresh:()=>void; seek:Seek; notes:()=>void;
  sending:boolean; setSending:(busy:boolean)=>void;
  picked:string[]; setPicked:(ids:string[])=>void; idea:string; setIdea:(v:string)=>void;
};
type View = "focus"|"timeline"|"report";
function Review({journal,round,refresh,seek,picked,setPicked,idea,setIdea,notes,sending,setSending}:ReviewProps) {
  const [view,show] = useState<View>("focus");
  const [whole,complete] = useState(false);
  const [prior,permit] = useState(false);
  const [memory,include] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const room = useRef<HTMLDivElement>(null);
  const range = useRef<HTMLDetailsElement>(null);
  const [usage, setUsage] = useState("");
  const {segments,activity,fragments} = journal;
  const outlines = activity.filter(a=>a.mode==="review_outline").reverse();
  const discussions = activity.filter(a=>a.mode==="review_discuss");
  const reports = activity.filter(a=>a.mode==="review_report").reverse();
  const all = !!segments.length && segments.length===picked.length;
  const scope = {round_id:round.id,round_revision:round.revision,revision:journal.revision,
    selected:picked,whole:all && whole};
  const include_discussion = !!discussions.length && prior;
  const selected = segments.filter(s=>picked.includes(s.id));
  const chatScope = [
    "本次发言", selected.length && selected.length+" 段现场文字",
    include_discussion && "此前发言", memory && !!fragments.length && "复盘经验",
  ].filter(Boolean).join("、");
  const refsOf = (a:Activity, refs=Object.keys(a.refs ?? {})) =>
    segments.filter(s=>refs.some(ref=>a.refs?.[ref]?.id===s.id)).map(s=>s.id);
  const same = (ids:string[])=>ids.length===picked.length && ids.every(id=>picked.includes(id));
  const topics = outlines.flatMap(a=>(a.result?.focus ?? []).map((item,index)=>({
    ...item, key:a.id+"-"+index, ids:refsOf(a,item.refs), outline:a.id,
  })));
  const [topicKey, setTopicKey] = useState<string>();
  const topic = topics.find(t=>t.key===topicKey && same(t.ids)) ?? topics.find(t=>same(t.ids));
  const here = discussions.filter(a=>same(refsOf(a)));
  const other = discussions.filter(a=>!same(refsOf(a))).reverse();
  const latest = here.at(-1)?.id;
  useEffect(()=>{
    if (log.current) log.current.scrollTop=log.current.scrollHeight;
  },[latest,view]);
  function choose(ids:string[]) { setPicked(ids); complete(false); setUsage(""); }
  function discuss(ids:string[], key?:string) {
    choose(ids); setTopicKey(key); show("focus"); permit(false); include(false);
    if (range.current) range.current.open=false;
    requestAnimationFrame(()=>{
      input.current?.focus({preventScroll:true});
      room.current?.scrollIntoView({block:"start"});
    });
  }
  const links = new Map<string,{role:string;parent:number}>();
  for (const a of outlines) for (const e of a.result?.timeline ?? []) {
    const id = a.refs?.[e.ref]?.id;
    const parent = e.parent ? segments.findIndex(s=>s.id===a.refs?.[e.parent!]?.id)+1 : 0;
    if (id && !links.has(id)) links.set(id,{role:roles[e.role],parent});
  }
  function timeline(full:boolean) {
    return <div className="iv-stack">
      {!segments.length && <p>还没有笔记或转写。<button className="quiet" onClick={notes}>去添加</button></p>}
      {!!segments.length && <div className="iv-inline">
        <button onClick={()=>choose(all ? [] : segments.map(s=>s.id))}>{all?"清空选择":"全选文字"}</button>
        <small>本机回听，录音不会随文字发送。</small>
      </div>}
      <ol className="iv-timeline">{segments.map((s,i)=>{
        const link = links.get(s.id);
        return <li key={s.id}>
          <label className="iv-check">
            <input type="checkbox" checked={picked.includes(s.id)} onChange={()=>choose(toggle(picked,s.id))}/>
            {full && "第 "+(i+1)+" 段 "}{link?.role ?? (s.kind==="note"?"笔记":"现场记录")}
            {full && !!link?.parent && " · 接第 "+link.parent+" 段"}
          </label>
          <SegmentText segment={s} seek={seek}/>
          {full && <button className="quiet" onClick={()=>discuss([s.id])}>讨论这段</button>}
        </li>;
      })}</ol>
    </div>;
  }
  const history = !!discussions.length && <label className="iv-check">
    <input type="checkbox" checked={prior} onChange={e=>permit(e.target.checked)}/>
    带上我在这场复盘里的发言（最多 8 条）
  </label>;
  const coverage = all && <label className="iv-check">
    <input type="checkbox" checked={whole} onChange={e=>complete(e.target.checked)}/>
    这些文字覆盖整场面试，按整场分析
  </label>;
  const opening = selected.find(s=>links.get(s.id)?.role==="原问") ??
    selected.find(s=>s.speaker==="interviewer") ?? selected[0];
  const heading = topic?.title ?? (opening ? "聊聊这段现场记录" : "这场面试，哪里最想再想一想？");
  const focusList = (a:Activity) => topics.filter(t=>t.outline===a.id).map(t=>
    <div className="iv-review-topic" key={t.key} data-active={topic?.key===t.key || undefined}>
      <h3>{t.title}</h3><p>{t.reason}</p>
      <button type="button" className="quiet" onClick={()=>discuss(t.ids,t.key)} disabled={!t.ids.length}>
        {topic?.key===t.key?"接着聊":"讨论这题"}<Icon name="arrow" size={15}/>
      </button>
    </div>);
  const organizer = !!segments.length && <details className="iv-review-organize">
    <summary>{outlines.length ? "重新整理重点问题" : "请助手整理重点问题"}</summary>
    <div className="iv-stack">
      {timeline(false)}
      {coverage}
      <TaskPrompt mode="review_outline" payload={scope} disabled={!picked.length}
        label="整理重点问题" onResult={refresh}/>
    </div>
  </details>;

  return <div className="iv-stack">
    <nav className="iv-tabs" aria-label="复盘方式">
      {(["focus","timeline","report"] as const).map((key,i)=>
        <button key={key} disabled={sending} aria-pressed={key===view} onClick={()=>{show(key);complete(false);}}>
          {["重点问题","完整时间线","复盘报告"][i]}
        </button>)}
    </nav>
    {view==="timeline" && <>
      {timeline(true)}
      {!!picked.length && <button onClick={()=>discuss(picked)}>讨论选中的内容</button>}
    </>}
    {view==="focus" && <fieldset className="iv-review-room" aria-busy={sending}>
      <aside className="iv-review-index" inert={sending}>
        {!!outlines.length && focusList(outlines[0])}
        {outlines.length>1 && <details>
          <summary>以前整理的问题</summary>
          {outlines.slice(1).map(a=><details key={a.id}>
            <summary>{stamp(a.created_at)} · {a.result?.partial?"选中内容":"整场面试"}</summary>
            {focusList(a)}
          </details>)}
        </details>}
        {!topics.length && <p className="iv-muted">{segments.length
          ? "可以先从自己的想法聊起，也可以请助手从现场记录里找出值得聊的问题。"
          : journal.recordings.length ? "录音已保存在本机。随时可以回来听，或记下想讨论的问题。"
          : "想先聊聊自己的想法，还是记下现场的问答？"}</p>}
        {!segments.length && <button className="quiet" onClick={notes}>{journal.recordings.length?"回听或记笔记":"添加面后记录"}</button>}
        {!!other.length && <details className="iv-past-chats">
          <summary>其他讨论 · {other.length}</summary>
          {other.map(a=><button type="button" key={a.id} onClick={()=>discuss(refsOf(a))}>
            <small>{stamp(a.created_at)}</small><span>{a.goal}</span>
          </button>)}
        </details>}
        {organizer}
        {!!fragments.length && <details><summary>留给下次的经验 · {fragments.length}</summary>
          <ReviewFacts journal={journal} refresh={refresh}/>
        </details>}
      </aside>
      <div className="iv-review-chat" ref={room}>
        <div className="iv-review-heading" inert={sending}>
          <h2>{heading}</h2>
          {opening && <details ref={range} className="iv-range">
            <summary>查看和调整</summary>
            {timeline(false)}
          </details>}
        </div>
        {opening && <div className="iv-review-source">
          <div className="iv-inline">
            <b>{opening.uncertain ? "现场记录 · 待核对" : opening.kind==="note" ? "我的笔记" :
              opening.speaker==="interviewer" ? "面试官问" : speakers[opening.speaker]}</b>
            {opening.recording_id && <button className="quiet" onClick={()=>seek(opening)}>
              回听 {at(opening.start_ms)}
            </button>}
          </div>
          <p className="iv-verbatim">{opening.text}</p>
        </div>}
        {!opening && !!segments.length && <details className="iv-range" inert={sending}>
          <summary>选择现场记录</summary>
          {timeline(false)}
        </details>}
        {!!here.length && <div className="iv-review-log" ref={log} role="log" aria-label="上次的讨论" tabIndex={0}>
          {here.map(a=><article key={a.id} title={stamp(a.created_at)}>
            <p className="iv-verbatim iv-review-me">{a.goal}</p>
            <div className="iv-review-reply"><Companion className="message-companion" size={29}/> InterviewGo</div>
            <p className="iv-verbatim">{a.result?.answer}</p>
            {a.result?.improved && <blockquote><b>事后改进稿</b><p className="iv-verbatim">{a.result.improved}</p></blockquote>}
            <Citations items={a.result?.evidence} activity={a} journal={journal} seek={seek}/>
            {!!a.result?.used_refs?.length && <details><summary>本次用到的经验</summary>
              {a.result.used_refs.map(ref=><p key={ref}>{fragments.find(f=>f.id===a.refs?.[ref]?.id)?.text ?? "原经验已失效"}</p>)}
            </details>}
          </article>)}
        </div>}
        <div className="iv-review-compose">
          <textarea ref={input} disabled={sending} rows={2} maxLength={3000} aria-label="你的想法或问题" value={idea}
            onChange={e=>setIdea(e.target.value)} placeholder={opening?"这道题当时是怎么答的？哪里想再推敲一下？":"说说当时的困惑，或请助手一起改进回答…"}
            onKeyDown={e=>{
              if(e.key==="Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode!==229){
                e.preventDefault();
                room.current?.querySelector<HTMLButtonElement>(".iv-approval > button.primary:enabled")?.click();
              }
            }}/>
          <TaskPrompt mode="review_discuss" label="发送" disabled={!idea.trim()} onChatBusy={setSending} chatScope={chatScope}
            payload={{...scope,whole:false,goal:idea.trim(),include_discussion,include_memories:!!fragments.length && memory}}
            onResult={(_,receipt)=>{
              setIdea("");refresh();
              setUsage(receipt.input_tokens==null || receipt.output_tokens==null
                ? "已完成一次讨论，用量可在模型平台核对。"
                : "本次输入 "+receipt.input_tokens+"、输出 "+receipt.output_tokens+" tokens");
            }}/>
          {(!!discussions.length || !!fragments.length || usage) && <div className="iv-review-options" inert={sending}>
            {usage && <details><summary>上次用量</summary><small role="status">{usage}</small></details>}
            {(!!discussions.length || !!fragments.length) && <details>
              <summary>更多选项</summary>
              {history}
              {!!fragments.length && <label className="iv-check"><input type="checkbox" checked={memory}
                onChange={e=>include(e.target.checked)} />带上这场面试留下的经验</label>}
            </details>}
          </div>}
        </div>
      </div>
    </fieldset>}
    {view==="report" && <>
      <p>选择要分析的文字，或带上这场复盘里的发言。</p>
      {!!segments.length && <details className="iv-range" open={!picked.length}>
        <summary>{picked.length?"已选 "+picked.length+" 段现场文字，查看和调整":"选择现场文字"}</summary>
        {timeline(false)}
      </details>}
      {coverage}
      {history}
      <TaskPrompt mode="review_report" label="生成复盘报告" disabled={!picked.length && !include_discussion}
        payload={{...scope,requested:true,include_discussion}} onResult={refresh}/>
      {reports.map(a=><article className="iv-stack iv-panel" key={a.id}>
        <h3>{stamp(a.created_at)} · {a.result?.partial?"仅限所选内容":"整场材料"}</h3>
        {a.result?.sections?.map((s,i)=><section key={i}>
          <h3>{s.direction}</h3><p>{s.observation}</p><p>{s.advice}</p>
          <Citations items={s.evidence} activity={a} journal={journal} seek={seek}/>
        </section>)}
        {a.result?.limitations?.map((s,i)=><small key={i}>{s}</small>)}
      </article>)}
    </>}
  </div>;
}
