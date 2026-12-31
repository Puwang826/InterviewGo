import { memo, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { api, errorMessage, request, type FileItem } from "./api";
import { JobLink } from "./ImportPage";
import { mergeFiles, type Catalog, type Entry } from "./libraryApi";
import { prep, type Evidence, type Project, type Source } from "./prepApi";
import type { PrepActions } from "./Prep";
import { memoryLabels } from "./PrepMemory";
import { ReadingText } from "./ReadingText";
import { Icon } from "./ui";
import "./PrepOverview.css";

const labels: Record<string, string> = {
  topic: "备面主题", project: "条目原文", supplement: "本人补充", jd: "岗位要求", experience: "面经原文",
  user: "我的原话", assistant: "助手", memory: "本题经验", question: "本题",
  entry_user: "整体讨论 · 我", entry_assistant: "整体讨论 · 助手", related_user: "其他题的讨论 · 我",
  correction: "本人更正", reference: "参考资料",
  trial: "我的试答", unreviewed: "我的原话 · 未整理",
  corrected_team: "分工更正 · 团队或他人", corrected_personal: "分工更正 · 本人", ...memoryLabels,
};

export function sourceLabel(s: Source) {
  if (s.kind==="resume_excerpt") return "简历摘录 · "+s.resume_label;
  if (s.library_title) {
    return s.library_title + (s.library_revision ? " · 修订 " + s.library_revision : "");
  }
  return labels[s.kind] ?? s.kind;
}

export function SourceText({ source, project }: { source: Source; project?: Project }) {
  // 标题从本机按编号找，正文只展示真正进入这次预览的部分。
  const original = project?.sources.find(s=>s.id===source.id);
  const title = original?.kind==="project" && project?.resume_label
    ? "简历摘录 · " + project.resume_label : sourceLabel(original ?? source);
  return <details className="prep-source">
    <summary>{title} · {Array.from(source.text).length} 字</summary>
    <div className="prep-quote">{source.text}</div>
  </details>;
}

export function EvidenceList({ evidence, project }: { evidence: Evidence[]; project: Project }) {
  return evidence.map(({ source, quote }, i) => {
    const material = project.sources.find(s => s.id === source);
    const question = project.questions.find(q => q.turns.some(t => t.id === source));
    const turn = project.interview.find(t => t.id === source) ?? question?.turns.find(t => t.id === source);
    const fragment = project.questions.flatMap(q => q.fragments ?? []).find(f => f.id === source);
    const label = source.startsWith("excerpt_") ? "我的原话 · 起草时未整理" :
      fragment ? (fragment.active ? "本人补充 · 已保留片段" : "历史引文 · 片段已失效") :
      material ? sourceLabel(material) : labels[turn?.role ?? source];
    const changed = material && (material.unavailable || !material.text.includes(quote));
    return <div key={i} className="prep-citation">
      <b>{label ?? "历史引文 · 原材料已变更"}{material?.kind === "project" && project.resume_label && " · " + project.resume_label}
        {question && " · " + question.text}{changed && " · 来源已变更"}</b>
      <div>{quote}</div>
    </div>;
  });
}

type Edit = PrepActions["edit"];
type Only = (id:string, excerpt?:string)=>void;
type AddDocument = (file:File, fingerprint:string, text:string, operationId:string, partial:boolean) => Promise<boolean>;
type Props = { project: Project; edit: Edit; files: FileItem[]; only?: Only; addDocument?: AddDocument; initialMaterial?:string };
const limit = 8000;
const normalize = (s: string) => s.normalize("NFKC").toLowerCase().trim();

// 只在阅读 PDF 摘录时接回被版宽切断的短句尾。字段、日期、标题和独立要点保留原行。
function readPdf(text:string) {
  const lines = text.split(/\r?\n/);
  return lines.map((line,i)=>{
    if (!i) return line;
    const prev = lines[i-1];
    const tail = /^[\p{Script=Han}][\p{Script=Han}，、]{0,27}[。！？]$/u.test(line);
    const wrapped = tail && /\p{Script=Han}$/u.test(prev) && /[，。]/.test(prev)
      && (prev.match(/\p{Script=Han}/gu)?.length ?? 0)>=32
      && !/[:：/]|(?:19|20)\d{2}[.年/-]/.test(prev);
    return wrapped ? line : "\n"+line;
  }).join("");
}

const Excerpt = memo(function Excerpt({ text, brief, full, pdf }: {
  text:string; brief:boolean; full:boolean; pdf:boolean;
}) {
  const [open, setOpen] = useState(false);
  const reading = pdf ? readPdf(text) : text;
  if (full && Array.from(reading).length<=650 && reading.split("\n").length<=22)
    return <div className="pm-excerpt pm-natural"><ReadingText text={reading} /></div>;
  const lines = reading.trim().split(/\r?\n/).filter(line => line.trim());
  const count = brief ? 2 : 4;
  const lead = lines.slice(0, count).join("\n");
  const preview = Array.from(lead).slice(0, brief ? 77 : 170).join("");
  const more = lines.length > count || preview.length < lead.length;
  return <div className="pm-excerpt">
    <ReadingText text={open || !more ? reading : preview + "…"} />
    {more && <button type="button" className="quiet" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? "收起" : "全文"}
    </button>}
  </div>;
});

function TextEdit({ source, edit, close, saved = close }: {
  source?: Source; edit: Edit; close: () => void; saved?: () => void;
}) {
  const [text, setText] = useState(source?.text ?? "");
  const value = text.trim();
  const label = source ? "修改" + sourceLabel(source) : "本人补充";
  async function save() {
    const ok = await edit(source ? { op:"amend", source_id:source.id, text:value } :
      { op:"supplement", kind:"supplement", text:value });
    if (ok) saved();
  }
  return <div className="pm-form">
    <textarea autoFocus rows={4} aria-label={label} value={text} maxLength={limit}
      placeholder="补充你亲历的情况、自己的分工或做法…" onChange={e => setText(e.target.value)} />
    <div className="pm-actions">
      {source && <small>原引文保留在历史记录中。</small>}
      <button type="button" className="quiet" onClick={close}>取消</button>
      <button type="button" className="primary" disabled={!value || value === source?.text} onClick={save}>
        {source ? "保存修改" : "保存补充"}
      </button>
    </div>
  </div>;
}

function MaterialRow({ source, file, resumeLabel, brief, full, edit, only, query, target }: {
  source: Source; file?: FileItem; resumeLabel?: string | null; brief: boolean; edit: Edit;
  only?: Only; query: string; target:boolean; full:boolean;
}) {
  const [mode, setMode] = useState<"edit" | "remove">();
  const original = source.kind === "project";
  const linked = !!source.library_id || source.kind === "reference" || source.kind==="resume_excerpt";
  const usable = !source.unavailable && !source.link_only && !!source.text.trim();
  const match = findPassage(source.text,query);
  const title = original && resumeLabel ? "简历摘录 · " + resumeLabel : sourceLabel(source);
  return <article className={target ? "pm-row pm-linked-target" : "pm-row"}>
    <div className="pm-head">
      <strong>{title}</strong>
      {!mode && <>
        {only && usable && <button type="button" className="quiet pm-only" onClick={()=>only(source.id)}>只用这份</button>}
        {file && <a href={api.download(file.id)} download={file.name} title="下载这一版原件">
          <Icon name="download" size={14} />原件
        </a>}
        {!original && !linked && <button type="button" className="quiet" onClick={() => setMode("edit")}>修改</button>}
        {!original && <button type="button" className="quiet" onClick={() => setMode("remove")}>移除</button>}
      </>}
    </div>
    {source.unavailable && <p className="pm-stale">来源已变更，后续对话不再使用这份摘录。</p>}
    {source.library_url && <JobLink url={source.library_url} full />}
    {source.link_only ? <small>仅在本机保留链接</small> : mode === "edit" ?
      <TextEdit source={source} edit={edit} close={() => setMode(undefined)} /> :
      match ? <MatchedText text={source.text} match={match} key={source.id+"-"+match.start+"-"+match.end}
        only={only && usable && !mode ? excerpt=>only(source.id,excerpt) : undefined}/> :
      <Excerpt text={source.text} brief={brief} full={full} pdf={/\.pdf$/i.test(file?.name ?? "")} />}
    {mode === "remove" && <div className="pm-actions">
      <small>{linked ? "只解除本条目关联，原资料保留。" : "以往问题和回答中的原引文会保留。"}</small>
      <button type="button" className="quiet" onClick={() => setMode(undefined)}>取消</button>
      <button type="button" onClick={() => edit({op:"remove", source_id:source.id})}>确认移除</button>
    </div>}
  </article>;
}

function Search({ value, change, label, hint = label }: { value: string; change: (s: string) => void; label: string; hint?:string }) {
  return <div className="pm-search">
    <Icon name="search" size={16} />
    <input type="search" aria-label={label} placeholder={hint} value={value} onChange={e => change(e.target.value)} />
  </div>;
}

// textarea 的选择位置按 LF 计数。还原原文边界，让 Windows 笔记里的多行摘录能逐字回查。
function selectOriginal(text: string, start: number, end: number) {
  if (start === end) return "";
  let left = start, right = end;
  for (let i = 0; i < right; i++) {
    if (text[i] === "\r" && text[i + 1] === "\n") {
      if (i < left) left++;
      right++;
      i++;
    }
  }
  return text.slice(left, right);
}

type Passage = { from:number; start:number; end:number; to:number };

function findPassage(text:string, query:string):Passage|undefined {
  const term = normalize(query);
  if (!term) return;
  let start = text.indexOf(query.trim());
  let end = start + query.trim().length;
  if (start<0) {
    // 全半角、大小写兼容后仍按原文字位截取，不能把折叠后的字符送出。
    const index = text.normalize("NFKC").toLowerCase().indexOf(term);
    if (index<0) return;
    let folded=0, offset=0;
    for (const char of text) {
      folded += char.normalize("NFKC").toLowerCase().length;
      if (start<0 && folded>index) start=offset;
      offset += char.length;
      if (folded>=index+term.length) { end=offset; break; }
    }
    if (start<0 || !normalize(text.slice(start,end)).includes(term)) return;
  }
  const next = text.indexOf("\n",end);
  let from = Math.max(text.lastIndexOf("\n",start-1)+1,start-84);
  let to = Math.min(next<0 ? text.length : next,end+140);
  if (from>0 && /[\uDC00-\uDFFF]/.test(text[from])) from--;
  if (to<text.length && /[\uDC00-\uDFFF]/.test(text[to])) to++;
  return {from,start,end,to};
}

function Hit({text,match}:{text:string;match:Passage}) {
  const {from,start,end,to}=match;
  return <span className="pm-hit">
    {text.slice(from,start)}<mark>{text.slice(start,end)}</mark>{text.slice(end,to)}
  </span>;
}

function locate(box:HTMLTextAreaElement, text:string, match:Passage) {
  const offset = (i:number)=>text.slice(0,i).replace(/\r\n?/g,"\n").length;
  const start=offset(match.from), end=offset(match.to);
  box.focus({preventScroll:true});
  box.scrollTop = Math.max(0,box.scrollHeight * (start/box.value.length) - box.clientHeight/3);
  box.setSelectionRange(start,end);
  box.scrollIntoView({block:"nearest"});
}

function SelectableOriginal({box, body, label, selected}:{
  box:RefObject<HTMLTextAreaElement|null>; body:string; label:string; selected:(text:string)=>void;
}) {
  // Chromium 的 readonly 文本框不移动键盘光标。保留原生选区、阻止写入，
  // 取段仍只按索引读原文，不接收控件里的文字。
  useEffect(()=>{
    const field = box.current!;
    const stop = (e:Event)=>e.preventDefault();
    field.addEventListener("beforeinput",stop);
    return ()=>field.removeEventListener("beforeinput",stop);
  },[box]);
  function remember() {
    const field = box.current;
    if (field && field.selectionStart !== field.selectionEnd) {
      selected(selectOriginal(body,field.selectionStart,field.selectionEnd).trim());
    }
  }
  return <textarea ref={box} rows={6} aria-label={label} value={body}
    aria-readonly="true" inputMode="none" spellCheck={false} autoComplete="off"
    onDrop={e=>e.preventDefault()} onPaste={e=>e.preventDefault()} onCut={e=>e.preventDefault()}
    onChange={e=>{e.currentTarget.value=body;}}
    onSelect={remember} onPointerUp={remember} onKeyUp={remember} onBlur={remember}/>;
}

function MatchedText({text,match,only}:{text:string;match:Passage;only?:(excerpt:string)=>void}) {
  const [full,expand]=useState(false);
  const [part,select]=useState("");
  const box=useRef<HTMLTextAreaElement>(null);
  const excerpt=full ? part : text.slice(match.from,match.to).trim();
  function focus() {
    if (!box.current) return;
    locate(box.current,text,match);
    select(text.slice(match.from,match.to).trim());
  }
  useEffect(()=>{ if(full) focus(); },[full]);
  return <div className="pm-match">
    <Hit text={text} match={match}/>
    {full && <SelectableOriginal box={box} body={text} label="材料原文" selected={select}/>}
    <div className="pm-actions">
      <button type="button" className="quiet" aria-expanded={full} onClick={()=>expand(!full)}>
        {full ? "收起" : "全文"}
      </button>
      {full && <button type="button" className="quiet" onClick={focus}>回到命中处</button>}
      {only && <button type="button" className="quiet pm-only" disabled={!excerpt} onClick={()=>only(excerpt)}>只用这段</button>}
    </div>
  </div>;
}

type Choice = { entry: Entry; file?: FileItem; folder?: string; query?:string };

function previewName({entry, file}: Choice) {
  return entry.title + (file ? " · V" + file.version : "");
}

function LinkExcerpt({choice, project, edit, addDocument, back, linked}: {
  choice: Choice | File; project: Project; edit: Edit; addDocument?: AddDocument; back: () => void; linked: () => void;
}) {
  const local = "entry" in choice ? undefined : choice;
  const library = "entry" in choice ? choice : undefined;
  const entry = library?.entry, file = library?.file;
  const [fileText, setFileText] = useState<string>();
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof prep.documentPreview>>>();
  const body = local ? preview?.text : file ? fileText : entry?.body;
  // undefined 表示选择全文。失焦、选区收起或只选中空白都不能扩大到全文。
  const [selected, select] = useState<string>();
  const [error, setError] = useState("");
  const [query,search] = useState(library?.query ?? "");
  const box = useRef<HTMLTextAreaElement>(null);
  const saving = useRef(false);
  const operation = useRef<{text:string; id:string} | undefined>(undefined);
  const match = useMemo(()=>body ? findPassage(body,query) : undefined,[body,query]);
  useEffect(() => {
    if (!local && !file) return;
    const controller = new AbortController();
    const {signal} = controller;
    async function read() {
      if (local) {
        const result = await prep.documentPreview(project,local,signal);
        if (!signal.aborted) setPreview(result);
      } else if (file) {
        const result = await request<{text:string}>("/library/" + encodeURIComponent(file.id) + "/text", "GET", undefined, signal);
        if (!signal.aborted) setFileText(result.text);
      }
    }
    void read().catch(e => { if (!signal.aborted) setError(errorMessage(e, "暂时无法读取文档。")); });
    return () => controller.abort();
    // 切条目会重建选择器。同一条目继续聊天时，保留预览与选区，不重传文件。
  }, [file,local]);
  function jump() {
    if (box.current && body && match) {
      locate(box.current,body,match);
      select(body.slice(match.from,match.to).trim());
    }
  }
  useEffect(()=>{ if (library?.query && body) jump(); },[body,library?.query]);
  const linkOnly = entry?.kind === "web" && !body?.trim();
  function selectedText() {
    const el = box.current;
    if (!body || !el || el.selectionStart === el.selectionEnd) return;
    return selectOriginal(body, el.selectionStart, el.selectionEnd).trim();
  }
  function useFullText() {
    box.current?.setSelectionRange(0,0);
    select(undefined);
  }
  const partial = selected !== undefined;
  const text = (selected ?? body ?? "").trim();
  const size = Array.from(text).length;
  const id = entry?.id ?? preview?.existing?.id;
  const duplicate = id && project.sources.some(s => !s.unavailable && s.library_id === id &&
    (linkOnly ? s.link_only : s.text === text));
  const enabled = !error && !duplicate && (!local || !!addDocument) && (linkOnly || (size > 0 && size <= limit));
  async function link() {
    if (!enabled || saving.current) return;
    // 若浏览器选区刚改变而按钮还未反映，先展示新范围，不能按旧按钮提交。
    const part = selectedText();
    if (part !== undefined && part !== selected) {
      select(part);
      return;
    }
    saving.current = true;
    try {
      if (local && preview && addDocument) {
        if (operation.current?.text !== text) operation.current = {text,id:crypto.randomUUID()};
        if (await addDocument(local,preview.fingerprint,text,operation.current.id,partial)) linked();
      } else if (entry && await edit({op:"link", library_id:entry.id, library_revision:file ? 0 : entry.revision,
        library_file:!!file, text},partial)) linked();
    } finally { saving.current = false; }
  }
  return <div className="pm-form">
    <div className="pm-head">
      <button type="button" className="quiet" onClick={back}><Icon name="left" size={15} />换一份</button>
      <strong>{library ? previewName(library) : local?.name}</strong>
    </div>
    {entry?.url && <JobLink url={entry.url} full />}
    {preview && <p className="pm-origin">{preview.existing
      ? "资料库已有 · V" + preview.existing.version + " · " + preview.existing.name
      : "确认后将原件保存到资料库，当前条目只关联所选内容。"}</p>}
    {error ? <p role="alert">{error}</p> :
      body === undefined ? <p role="status">正在本机读取…</p> :
      linkOnly ? <p>仅保留链接，不读取网页。</p> :
      !body.trim() ? <p>这份资料没有可关联的文字。</p> : <>
      {(local || body.length>400 || !!library?.query) && <>
        <Search label="在这份原文中查找" value={query} change={search}/>
        {match ? <button className="quiet pm-jump" type="button" onClick={jump}>
          <Hit text={body} match={match}/><span>定位选段</span>
        </button> : query.trim() && <p>这份原文里没有找到相关文字。</p>}
      </>}
      <SelectableOriginal box={box} body={body} label="选取要关联的原文" selected={select}/>
      <p role="status">{size > limit ? "请在上方选中 8000 字以内的连续原文。" :
        partial ? size ? "已选 " + size + " 字，作为参考资料。" : "请选一段有文字的原文。" :
        "可选中一段原文，或关联全文作为参考。"}</p>
      {partial && size>0 && <details className="pm-selected">
        <summary>查看选段</summary>
        <div className="pm-selected-text" tabIndex={0}>{text}</div>
      </details>}
    </>}
    <div className="pm-actions">
      {file && <a href={api.download(file.id)} download={file.name}>下载原件</a>}
      {partial && <button type="button" className="quiet" onClick={useFullText}>改用全文</button>}
      <button type="button" className="primary" disabled={!enabled} onClick={link}>
        {duplicate ? "已关联" : linkOnly ? "关联链接" :
          (local ? "保存并" : "") + (partial ? "关联选段" : "关联全文")}
      </button>
    </div>
  </div>;
}

function LibraryPicker({ project, files, edit, linked, addDocument }: Props & { linked: () => void }) {
  const [catalog, setCatalog] = useState<Catalog>();
  const [error, setError] = useState("");
  const [query, search] = useState("");
  const [picked, pick] = useState<Choice | File>();
  const [fileError, setFileError] = useState("");
  const input = useRef<HTMLInputElement>(null);
  function choose(file?:File) {
    if (!addDocument || !file) return;
    if (!/\.(pdf|docx|md|txt)$/i.test(file.name)) return setFileError("请选择 PDF、DOCX、MD 或 TXT 文件。");
    if (/\.pdf$/i.test(file.name) && file.size > 5*1024*1024) return setFileError("请选不超过 5 MiB 的 PDF。");
    if (file.size > 20*1024*1024) return setFileError("请选不超过 20 MiB 的文件。");
    setFileError("");
    pick(file);
  }
  useEffect(() => {
    const controller = new AbortController();
    void request<Catalog>("/library", "GET", undefined, controller.signal)
      .then(r => { if (!controller.signal.aborted) setCatalog(r); })
      .catch(e => { if (!controller.signal.aborted) setError(errorMessage(e, "暂时无法读取资料库。")); });
    return () => controller.abort();
  }, []);
  const choices = useMemo(() => {
    if (!catalog) return [];
    const materials = files.filter(f => f.kind === "material");
    const index = new Map(materials.map(f => [f.id, f]));
    const folders = new Map(catalog.folders.map(f => [f.id, f.name]));
    return mergeFiles(catalog, materials)
      .filter(e => e.kind !== "note" || e.body.trim())
      .map(entry => ({entry, file:index.get(entry.id), folder:folders.get(entry.folder_id ?? "")}));
  }, [catalog, files]);
  if (picked) return <LinkExcerpt choice={picked} project={project} edit={edit} addDocument={addDocument}
    back={() => pick(undefined)} linked={linked} />;
  // 文档只在主动打开所选版本时读取。此处仅搜索已载入的笔记、网页摘录和本条目关联的文字。
  const needle = normalize(query);
  const matches = choices.map(c=>{
    const copies = !needle ? [] : c.file
      ? project.sources.filter(s=>s.library_id===c.entry.id && !s.unavailable && !s.link_only).map(s=>s.text)
      : [c.entry.body];
    const hit = copies.map(text=>({text,match:findPassage(text,query)})).find(hit=>hit.match);
    return {...c,hit};
  }).filter(c=>c.hit || !needle || normalize([previewName(c), c.folder, ...c.entry.tags].join(" ")).includes(needle));
  return <div className="pm-form">
    {addDocument && <div className="pm-upload">
      <input ref={input} type="file" hidden accept=".pdf,.docx,.md,.txt" onChange={event=>{
        choose(event.currentTarget.files?.[0]);
        event.currentTarget.value = "";
      }}/>
      <button type="button" className="quiet" onClick={()=>input.current?.click()}>
        <Icon name="upload" size={15}/>从电脑添加
      </button>
      <small>PDF 5 MiB 以内 · DOCX、MD、TXT 20 MiB 以内</small>
      {fileError && <p role="alert">{fileError}</p>}
    </div>}
    {error ? <p role="alert">{error}</p> :
      !catalog ? <p role="status">正在读取资料库…</p> :
      !choices.length ? <p>资料库还没有可选的文档、笔记或链接。</p> : <>
    <Search label="搜索资料名称、目录或标签" hint="搜名称、目录、标签或已有摘录" value={query} change={search} />
    <div className="pm-library">
      {matches.map(c => <button key={c.entry.id} type="button" className="quiet"
        onClick={() => pick({...c,query:c.hit ? query : undefined})}>
        <span>{previewName(c)}
          <small>{[c.file ? "知识文档" : c.entry.kind === "note" ? "笔记" : "博文链接", c.folder,
            ...c.entry.tags.slice(0, 2)].filter(Boolean).join(" · ")}</small>
          {c.hit?.match && <Hit text={c.hit.text} match={c.hit.match}/>}
        </span>
        <Icon name="right" size={16} />
      </button>)}
      {!matches.length && <p>没有匹配的资料，换个关键词试试。</p>}
    </div>
    </>}
  </div>;
}

export function Materials({ project, edit, files, only, addDocument, initialMaterial }: Props) {
  const [adding, setAdding] = useState<"supplement" | "library">();
  const [query, search] = useState("");
  const [all, setAll] = useState(!!initialMaterial);
  const [desktop,setDesktop] = useState(()=>window.matchMedia("(min-width:781px)").matches);
  useEffect(()=>{
    const media = window.matchMedia("(min-width:781px)");
    const resize = () => setDesktop(media.matches);
    media.addEventListener("change",resize);
    return ()=>media.removeEventListener("change",resize);
  },[]);
  const original = project.sources.find(s => s.kind === "project");
  const added = project.sources.filter(s => ["supplement", "jd", "experience", "reference"].includes(s.kind)).reverse();
  const versions = project.sources.filter(s => s.kind === "resume_excerpt").reverse();
  const items = [...versions, ...(original ? [original] : []), ...added];
  const compact = !!project.understanding?.facts.length;
  const full = desktop && items.length===1 && !compact && !project.understanding?.suggestions.length && !project.questions.length;
  const recent = compact ? original ?? added[0] : added.find(s => s.kind === "supplement") ?? added[0];
  const front = items.filter(s => s === original || s === versions[0] || s === recent);
  const expandable = items.length > front.length;
  const expanded = all && expandable;
  const searchable = (expanded || !expandable) && (!!query || items.length>3 || items.some(s=>s.text.length>400));
  const shown = searchable ? items.filter(s => normalize([sourceLabel(s), s.library_url, s.text,
    s === original && project.resume_label].join(" ")).includes(normalize(query))) : expanded ? items : front;
  function complete() {
    setAdding(undefined);
    search("");
    setAll(true);
  }
  return <section className="prep-mats" aria-label="资料与补充">
    <div className="pm-head pm-heading">
      <h2>资料与补充{items.length > 0 && <small>{items.length}</small>}</h2>
      {adding === "library" && <button type="button" className="quiet" onClick={() => setAdding(undefined)}>取消</button>}
      {!adding &&
        <>
          <button type="button" className="quiet" onClick={() => setAdding("supplement")}>
            <Icon name="plus" size={15} />补充
          </button>
          <button type="button" className="quiet" onClick={() => setAdding("library")}>
            <Icon name="link" size={15} />关联资料
          </button>
        </>}
    </div>
    {adding === "supplement" && <TextEdit edit={edit} close={() => setAdding(undefined)} saved={complete} />}
    {adding === "library" && <LibraryPicker key={project.id} project={project} files={files} edit={edit}
      addDocument={addDocument} linked={complete} />}
    {!adding && <>
      {!items.length && <p>可以写下具体经历，或从资料库选一份参考。</p>}
      {searchable && <Search label="搜索材料出处或内容" value={query} change={search} />}
      <div className={expanded ? "pm-list pm-all" : "pm-list"}>
        {shown.map(s => <MaterialRow key={s.id} source={s} edit={edit}
          target={s.id===initialMaterial} full={full}
          only={only} query={searchable ? query : ""}
          brief={compact || s !== original} resumeLabel={project.resume_label}
          file={files.find(f => f.id === (s === original ? project.resume_id : s.resume_id ?? s.library_id))} />)}
        {searchable && !shown.length && <p>没有找到相关材料。</p>}
      </div>
      {expandable && <button type="button" className="quiet pm-toggle" aria-expanded={expanded}
        onClick={() => { setAll(!expanded); search(""); }}>
        {expanded ? "收起材料" : "全部材料 · " + items.length}
        <Icon name="chevron" size={15} />
      </button>}
    </>}
  </section>;
}
