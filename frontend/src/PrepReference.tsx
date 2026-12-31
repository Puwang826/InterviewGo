import { useEffect, useMemo, useRef, useState } from "react";
import { sourceLabel } from "./PrepProject";
import type { Preview, Project, ReferenceChoice, Source } from "./prepApi";
import { Icon } from "./ui";
import "./PrepReference.css";

export const automatic: ReferenceChoice = {};

export function only(id: string, excerpt?: string): ReferenceChoice {
  return {
    source_ids: [id], include_context: false,
    ...(excerpt === undefined ? {} : {source_excerpt: excerpt}),
  };
}

type Props = {
  project: Project;
  value: ReferenceChoice;
  change: (next: ReferenceChoice) => void;
  range?: Preview;
  summary?: boolean;
  discussion?: string;
  reviewSource?: string;
};

const kinds = new Set(["project", "resume_excerpt", "topic", "correction", "supplement", "jd", "experience", "reference"]);
const versioned = (s:Source) => s.kind==="project" || s.kind==="resume_excerpt";
const normalize = (text: string) => text.normalize("NFKC").toLowerCase();

function label(source: Source, project: Project) {
  return source.kind === "project" && project.resume_label
    ? "简历 · " + project.resume_label : sourceLabel(source);
}

function snippet(text: string, query: string) {
  const hit = query ? text.toLowerCase().indexOf(query) : -1;
  const start = Math.max(0, hit - 12);
  return (start ? "…" : "") + text.slice(start, start + 100).replace(/\s+/g, " ").trim();
}

export function PrepReference({project, value, change, range, summary, discussion, reviewSource}: Props) {
  const panel = useRef<HTMLDetailsElement>(null);
  const [query, search] = useState("");
  const choices = useMemo(() => project.sources.filter(s =>
    kinds.has(s.kind) && !s.unavailable && !s.link_only && s.text.trim()), [project.sources]);
  const added = value.added_reference_id;
  const marked = added ? [added] : value.source_ids;
  const missing = marked?.find(id=>!choices.some(s=>s.id===id));
  const previous = project.sources.find(s=>s.id===missing);
  const issue = missing ? (previous ? "「"+label(previous,project)+"」" : "原材料")+"已不可用，请改选。"
    : summary ? ""
    : range?.needs_selection ? (added ? "请核对刚带上的资料和消息里的范围，重新选择本次参考。" : "请指定这次要参考的材料。")
    : range?.over_limit ? "内容较长，请减少材料或取消参考过往讨论。" : "";
  useEffect(() => {
    if (issue && panel.current) {
      panel.current.open = true;
      search("");
    }
  }, [issue]);

  // 自动时只从本次预览反映实际内容。第一次手选不沿用自动模式的历史范围。
  const manual = value.source_ids !== undefined;
  const known = !!range && !range.needs_selection;
  const selected = new Set(value.source_ids ?? (known ? range.sources.map(s => s.id) : marked ?? []));
  const picked = choices.filter(s => selected.has(s.id));
  const extraSource = added && picked.find(s=>s.id===added);
  const version = picked.find(versioned);
  const hasVersions = choices.some(s=>s.kind==="resume_excerpt");
  const excerpt = value.source_excerpt;
  const limited = excerpt !== undefined;
  const context = !limited && (summary ? !!range?.summary_scope?.context : manual ? !!value.include_context
    : known && (!!range.understanding || !!range.questions?.length || range.sources.some(s => !kinds.has(s.kind))));
  const stale = !!missing;
  const needle = normalize(query.trim());
  const rows = needle && choices.length > 5 ? choices.filter(s =>
    normalize(label(s,project)).includes(needle) || normalize(s.text).includes(needle)) : choices;

  function update(id:string) {
    if (limited && !stale) return;
    const switchVersion = choices.some(s=>s.id===id && versioned(s)) && !selected.has(id);
    const ids = choices.filter(s => s.id === id ? !selected.has(id)
      : selected.has(s.id) && !(switchVersion && versioned(s))).map(s => s.id);
    change({source_ids:ids, include_context: summary ? context : !!ids.length && manual && context});
  }

  const status = stale || (added && range?.needs_selection) ? "请改选材料" : limited ? "选段 " + Array.from(excerpt).length + " 字 · 含条目名和分组"
    : manual ? "已选 " + picked.length + " 份" : added ? (known ? picked.length+" 份 · 含" : "已带上")
    : known ? "自动 · " + picked.length + " 份" : "自动";
  const hint = issue || (summary ? "" : manual && !picked.length && !context ? "本次消息和条目名、分组，不带其他材料。"
    : !manual && !known ? "输入消息后可查看自动范围。" : "");
  const content = <div className="pref-content">
      {discussion ? <div>本题与条目材料会在发送前列出。</div> : <>
      {limited && <p>{project.category} · {project.name}。只带选段{!summary && "和本次消息"}，不带过往讨论或其他材料。</p>}
      {hint && <div role={issue || stale ? "alert" : "status"}>{hint}</div>}
      {hasVersions && !limited && <small>一次参考一版简历摘录，选择其他版本即可切换。</small>}
      {!summary && <div className="pref-tools">
        <label>
          <input type="checkbox" disabled={limited || stale || (!manual && !known)} checked={context}
            onChange={e=>change({source_ids:picked.map(s=>s.id), include_context:e.target.checked})} />
          同时参考过往讨论和已有理解
        </label>
        {(manual || added) && <button type="button" className="quiet" onClick={()=>{search("");change({});}}>恢复自动</button>}
      </div>}
      {choices.length > 5 && <input type="search" placeholder="搜索名称或内容" aria-label="搜索本次参考材料"
        value={query} onChange={e=>search(e.target.value)} />}
      <div className="pref-list">
        {rows.map(s=>{
          const checked = selected.has(s.id);
          const selectedPart = limited && checked;
          const title = label(s,project);
          return <div key={s.id} className="pref-row">
            <label>
                <input type="checkbox" checked={checked} disabled={limited && !stale} onChange={()=>update(s.id)} />
              <span>
                <b title={title}>{title}</b>
                <small>{snippet(selectedPart ? excerpt : s.text, needle)}</small>
              </span>
            </label>
            <button className="quiet" type="button" onClick={()=>{search("");change(only(s.id));}}>
              {selectedPart ? "改用全文" : summary ? "只用这份，不带讨论" : "只用这份"}
            </button>
          </div>;
        })}
        {!rows.length && <div>{choices.length ? "没有匹配的材料。" : "暂无可选材料。"}</div>}
      </div>
      </>}
    </div>;
  if (summary) return <div className="prep-reference">{content}</div>;
  return <details className="prep-reference" ref={panel} onToggle={e=>{
    if (!e.currentTarget.open) search("");
  }}>
    <summary className={reviewSource ? "pref-with-review" : undefined}>
      <span>本次参考 · {discussion || status}</span>
      {reviewSource && <span className="pref-title" title={reviewSource}>{reviewSource}</span>}
      {extraSource || picked.length === 1 ? <span className="pref-title">{label(extraSource || picked[0],project)}</span> :
        hasVersions && version && <span className="pref-title">{label(version,project)}</span>}
      {context && <span>含前文</span>}
      <Icon name="chevron" size={14} />
    </summary>
    {content}
  </details>;
}
