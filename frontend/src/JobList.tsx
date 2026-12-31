import { Fragment, useMemo, useRef, useState } from "react";
import type { FileItem, Job, WorkspaceData } from "./api";
import { ExportJobs } from "./ExportJobs";
import { JobLink } from "./ImportPage";
import { moment, type Round } from "./interviewApi";
import { upcomingRounds, useDeskTime } from "./InterviewNudge";
import { JobEditor } from "./JobEditor";
import { Icon } from "./ui";
import "./JobList.css";

const labels = { all: "全部", submitted: "已投", planned: "待投", unknown: "进度未知" };
type Filter = keyof typeof labels;
const pageSize = 25;
const companyOrder = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });

function normalize(text: string) {
  return text.normalize("NFKC").toLowerCase().trim();
}

function compareDates(a: Job, b: Job, oldestFirst: boolean) {
  // 没有投递日期的岗位始终放在末尾。同一天沿用本机记录顺序。
  if (!a.applied_on || !b.applied_on) return Number(!a.applied_on) - Number(!b.applied_on);
  return a.applied_on.localeCompare(b.applied_on) * (oldestFirst ? 1 : -1);
}

function Company({ name }: { name: string }) {
  let tone = 0;
  for (const char of normalize(name)) tone = (tone * 31 + char.charCodeAt(0)) % 6;
  return <div className="job-company">
    <span aria-hidden="true" data-tone={tone}>{Array.from(name)[0]?.toUpperCase()}</span>
    <strong>{name}</strong>
  </div>;
}

interface JobListProps {
  jobs: Job[];
  rounds?: Round[];
  files: FileItem[];
  disabled: boolean;
  editing?: Job;
  onEdit: (job: Job) => void;
  onOpen: (job: Job) => void;
  onExport: (message: string) => void;
  onClose: (snapshot?: WorkspaceData, message?: string) => void;
}

export function JobList({ jobs, rounds, files, disabled, editing, onEdit, onOpen, onClose, onExport }: JobListProps) {
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [order, setOrder] = useState("newest");
  const [page, setPage] = useState(0);
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const matches = useMemo(() => {
    const words = normalize(query).split(/\s+/);
    if (!words[0]) return jobs;
    return jobs.filter(job => {
      const fields = normalize(job.company + " " + job.title);
      return words.every(word => fields.includes(word));
    });
  }, [jobs, query]);

  const counts = { all: matches.length, submitted: 0, planned: 0, unknown: 0 };
  const visible = useMemo(() => {
    const result = matches.filter(job => filter === "all" || job.status === filter);
    if (order === "company") result.sort((a, b) => companyOrder.compare(a.company, b.company));
    else if (order !== "recent") result.sort((a, b) => compareDates(a, b, order === "oldest"));
    return result;
  }, [matches, order, filter]);
  for (const job of matches) counts[job.status]++;
  const pages = Math.max(1, Math.ceil(visible.length / pageSize));
  const current = Math.min(page, pages - 1);
  const start = current * pageSize;
  const end = Math.min(start + pageSize, visible.length);
  const now = useDeskTime();
  const upcoming = useMemo(() => upcomingRounds(rounds, now), [rounds, now]);

  function turn(next: number) {
    setPage(next);
    panel.current?.scrollIntoView({block: "start"});
  }

  return (
    <div ref={panel} className="job-list">
      <fieldset className="job-controls" disabled={!!editing}>
        <div className="job-filters" role="group" aria-label="按投递进度筛选">
          {(Object.keys(labels) as Filter[]).filter(key => key==="all" || filter===key || counts[key]>0).map(key => (
            <button key={key} aria-label={`筛选${labels[key]}`} aria-pressed={filter === key}
              onClick={() => { setFilter(key); setPage(0); }}>
              {labels[key]}<b>{counts[key]}</b>
            </button>
          ))}
        </div>
        <div className="job-tools">
          <label className="job-search">
            <Icon name="search" size={17} />
            <input type="search" ref={search} aria-label="搜索公司或岗位" maxLength={1000} placeholder="本地查找公司或岗位"
              value={query} onChange={event => { setQuery(event.target.value); setPage(0); }} />
          </label>
          <label className="job-order">
            <Icon name="sort" size={16} />
            <select aria-label="排序方式" value={order}
              onChange={event => {setOrder(event.target.value); setPage(0);}}>
              <option value="newest">最近投递</option>
              <option value="oldest">最早投递</option>
              <option value="recent">最近添加</option>
              <option value="company">按公司名</option>
            </select>
            <Icon name="chevron" size={15} />
          </label>
          <ExportJobs total={jobs.length} count={visible.length} query={query} status={filter}
            disabled={disabled} onExport={onExport} />
        </div>
      </fieldset>
      {visible.length ? (
        <table aria-label="岗位清单" className="job-table">
          <thead><tr>
            <th scope="col">公司</th>
            <th scope="col">岗位</th>
            <th scope="col" aria-sort={order === "newest" ? "descending" : order === "oldest" ? "ascending" : undefined}>投递日期</th>
            <th scope="col">进度</th>
            <th scope="col">岗位链接</th>
            <th scope="col">操作</th>
          </tr></thead>
          <tbody>
            {visible.slice(start, end).map(job => {
              const next = upcoming.find(round => round.job_id === job.id);
              return <Fragment key={job.id}>
              <tr className={editing?.id === job.id ? "job-active" : undefined}>
                <td><Company name={job.company} /></td>
                <td className="job-title">
                  <button type="button" className="open-position" disabled={disabled}
                    onClick={() => onOpen(job)} aria-label={`岗位详情 · ${job.company} · ${job.title}`}>
                    {job.title}<Icon name="right" size={14} />
                  </button>
                  {next && <small className="job-next-round">
                    {next.label || "面试"} · <time dateTime={next.start}>{moment(next.start)}</time>
                  </small>}
                </td>
                <td className="job-date">{job.applied_on
                  ? <time dateTime={job.applied_on}>{job.applied_on}</time>
                  : <span className="job-missing" aria-label="无投递日期">—</span>}</td>
                <td><span className={`job-status ${job.stage ?? job.status}`}>{job.stage === "active" ? "待核对" : job.stage === "draft" ? "草稿" : labels[job.status]}</span></td>
                <td>{job.url
                  ? <JobLink url={job.url} job={job.company + " · " + job.title} />
                  : <span className="job-missing" aria-label="无岗位链接">—</span>}</td>
                <td><button className="quiet" disabled={disabled} aria-label={`编辑 · ${job.title}`}
                  aria-expanded={editing?.id === job.id} onClick={() => onEdit(job)}>
                  <Icon name="edit" size={15} />编辑
                </button></td>
              </tr>
              {editing?.id === job.id && <tr className="job-editor-row">
                <td colSpan={6}><JobEditor job={editing} files={files} onClose={onClose} /></td>
              </tr>}
              </Fragment>;
            })}
          </tbody>
        </table>
      ) : (
        <div className="job-no-results">
          <p>{query.trim() ? "没有找到匹配的岗位" : "这个进度下还没有岗位"}</p>
          <button onClick={() => { setFilter("all"); setQuery(""); setPage(0); search.current?.focus(); }}>
            查看全部岗位
          </button>
        </div>
      )}
      {pages > 1 && <nav className="job-pages" aria-label="岗位清单翻页">
        <span>{start + 1}–{end} / {visible.length} 个岗位</span>
        <button aria-label="上一页" disabled={!!editing || current === 0} onClick={() => turn(current - 1)}><Icon name="left" /></button>
        {current + 1} / {pages}
        <button aria-label="下一页" disabled={!!editing || current + 1 === pages} onClick={() => turn(current + 1)}><Icon name="right" /></button>
      </nav>}
    </div>
  );
}
