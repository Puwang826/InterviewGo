import { useState } from "react";
import type { RecentItem } from "./api";
import { JobLink } from "./ImportPage";
import { TaskPrompt } from "./TaskPrompt";
import { Icon } from "./ui";

export type Target = RecentItem & {
  url?: string | null;
  ordinal?: number;
  discussed?: boolean;
  organized?: boolean;
  draft?: boolean;
};
export type Summary = {
  id: string; name: string; revision: number; current_id: string | null; questions: string[];
};
export type HomeContext = {
  hints: ReadonlyMap<string,string>;
  targets: Record<string, Target>; open: (item: RecentItem) => void; disabled: boolean;
};

export function source(item: Target) {
  return [item.kind, item.id, item.question_id].filter(Boolean).join("/");
}

const groups = ["草稿待核对", "已讨论未整理", "还没讨论", "已有个人稿"] as const;
function group(item: Target) {
  return item.draft ? groups[0] : item.organized ? groups[3] : item.discussed ? groups[1] : groups[2];
}
export function caption(item: Target) {
  if (item.kind !== "question" || item.ordinal == null) return item.subtitle;
  return item.subtitle + " · 第 " + (item.ordinal + 1) + " 题 · " + group(item);
}
export function label(item: Target, hints?: HomeContext["hints"]) {
  return caption(item) + " · " + item.title + (item.kind === "file" ? hints?.get(item.id) ?? "" : "");
}

function QuestionCard({ items, open, disabled }: HomeContext & { items: Target[] }) {
  const [filter, choose] = useState<string>();
  const [expanded, expand] = useState(false);
  const tabs = groups.map(groupName => ({
    groupName, rows: items.filter(item => group(item) === groupName),
  })).filter(tab => tab.rows.length);
  const active = tabs.find(tab => tab.groupName === filter) ?? tabs[0];
  const shown = expanded ? active.rows : active.rows.slice(0, 3);
  return <>
    {tabs.length>1 && <div className="home-choices" aria-label="按整理进度看题">
      {tabs.map(tab => <button type="button" key={tab.groupName}
        aria-pressed={active === tab} onClick={() => { choose(tab.groupName); expand(false); }}>
        {tab.groupName} {tab.rows.length}
      </button>)}
    </div>}
    {shown.map(item => <button className="desk-text home-question" type="button" key={source(item)}
      disabled={disabled} onClick={() => open(item)}>
      <small>第 {(item.ordinal ?? 0) + 1} 题</small>
      <span>{item.title}{item.draft && item.organized && <small> · 原稿已保留</small>}</span>
      <Icon name="right" size={14} />
    </button>)}
    {active.rows.length > 3 && <button className="desk-text" type="button" onClick={() => expand(!expanded)}>
      {expanded ? "收起列表" : "展开这一组"}
    </button>}
  </>;
}

function ItemRow({ item, open, disabled, hints, link = true, view = true }: HomeContext & {
  item: Target; link?: boolean; view?: boolean;
}) {
  const content = <span><small>{caption(item)}{item.kind === "file" && hints.get(item.id)}</small>{item.title}</span>;
  return <div className="home-source">
    {view ? <button type="button" className="desk-text" disabled={disabled}
      onClick={() => open(item)}>{content}<Icon name="right" size={14} /></button> : content}
    {link && item.url && <JobLink url={item.url} job={item.title} />}
  </div>;
}

type Suggestion = {
  layout: "list" | "resume" | "empty"; title: string; refs: string[];
  actions: string[]; reason: string;
};

function ByGoal({ choices, ...context }: HomeContext & { choices: Target[] }) {
  const [goal, setGoal] = useState("");
  const [chosen, select] = useState<string[]>([]);
  const [answer, show] = useState<Suggestion>();
  const selected = choices.filter(item => chosen.includes(source(item)));
  // 这些短编号只在本轮有效。模型知道可选动作，不能指定网址或本机对象。
  const byRef = new Map(selected.map((item, i) => ["r" + (i + 1), item]));
  const items = Array.from(byRef, ([ref, item]) => ({
    ref, kind: item.kind === "job" ? "job" : item.kind === "file" ? "material" : "prep",
    label: item.title, text: caption(item),
    actions: item.url ? ["open", "link"] : ["open"],
  }));
  return <div className="home-request">
    <p className="hint">只选希望助手参考的标题和进度。不会附带岗位链接、原件正文或讨论记录。</p>
    <div className="home-pick">
      {choices.map(item => {
        const key = source(item);
        return <label key={key}>
          <input type="checkbox" checked={chosen.includes(key)} onChange={event => {
            show(undefined);
            select(event.target.checked ? [...chosen, key] : chosen.filter(id => id !== key));
          }} />
          <span>{label(item,context.hints)}</span>
        </label>;
      })}
    </div>
    <input aria-label="这次想先做什么" placeholder="想先做什么？可以留空" maxLength={500}
      value={goal} onChange={event => { show(undefined); setGoal(event.target.value); }} />
    <TaskPrompt<Suggestion> mode="home" payload={{items, goal: goal.trim() || undefined}}
      disabled={context.disabled || !selected.length} label="按这次目标给建议" onResult={show} />
    {answer && <div className="home-result">
      <h3>{answer.title}</h3><p>{answer.reason}</p>
      {answer.layout === "resume" && <small>返回上次的备面位置</small>}
      {answer.refs.map(ref => {
        const item = byRef.get(ref);
        return item && <ItemRow {...context} key={ref} item={item}
          view={answer.actions.includes("open")} link={answer.actions.includes("link")} />;
      })}
    </div>}
  </div>;
}

const hideKey = "interviewgo-home-dismissed";
function hiddenKey() {
  try { return sessionStorage.getItem(hideKey); } catch { return null; }
}

export function HomeSuggestions({ project, choices, last, reminder, ...context }: HomeContext & {
  project: Summary | null; choices: Target[]; last?: RecentItem; reminder?: string;
}) {
  const [hidden, setHidden] = useState(hiddenKey);
  const [personal, setPersonal] = useState(false);
  if (!choices.length) return null;
  // 这里只给首页已展示的具体事项去重，用户主动选计划与建议时仍能选到全部记录。
  const next = (item: Target) => (!last || source(item) !== source(last))
    && !(item.kind === "job" && item.id === reminder);
  const jobs = choices.filter(item => item.kind === "job" && next(item));
  const linked = jobs.filter(item => item.url && item.subtitle === "待投");
  const files = choices.filter(item => item.kind === "file" && next(item));
  const questions = (project?.questions ?? []).map(key => context.targets[key]).filter(next);
  const local = linked.length ? linked : jobs.length ? jobs : files;
  const singleGroup = questions.length && questions.every(item=>group(item)===group(questions[0]));
  const title = questions.length ? project?.name + " · " + (singleGroup ? group(questions[0])
    : questions.length < (project?.questions.length ?? 0) ? "其他问题" : questions.length + " 题")
    : linked.length ? "有原链接的待投岗位" : jobs.length ? "近期岗位" : "近期资料";
  const signature = (items: Target[]) =>
    items.map(item => source(item) + "@" + item.revision).join(",");
  const key = questions.length ? project?.id + "@" + project?.revision : signature(local);
  const visible = (questions.length > 0 || local.length > 0) && key !== hidden;
  return <section className="home-suggest" aria-label="首页建议">
    {visible && !personal && <>
      <div className="home-line">
        <h3>{title}</h3>
        <button className="desk-text" type="button" aria-label="暂时忽略建议" onClick={() => {
          setHidden(key);
          try { sessionStorage.setItem(hideKey, key); } catch { /* 本次仍可收起 */ }
        }}><Icon name="close" size={16} /></button>
      </div>
      {questions.length > 0 ? <QuestionCard {...context} items={questions} key={key} /> :
        local.slice(0, 3).map(item => <ItemRow {...context} item={item} key={source(item)} />)}
    </>}
    <button type="button" aria-expanded={personal} className="desk-text home-alternative"
      onClick={() => setPersonal(!personal)}>
      {personal ? "收起个性化建议" : "选几项，请助手建议"}<Icon name="chevron" size={14} />
    </button>
    {personal && <ByGoal {...context} choices={choices} key={signature(choices)} />}
  </section>;
}
