import { useState } from "react";
import { api, errorMessage, request, type FileItem } from "./api";
import { interviews, roundName, type Activity, type Journal, type Material, type Round } from "./interviewApi";
import { TaskPrompt } from "./TaskPrompt";
import { Icon, Notice } from "./ui";

type Props = {
  round: Round;
  journal: Journal;
  files: FileItem[];
  refresh: () => void;
};
type Materials = Record<string, Material>;
const actions: Record<string, string> = {
  reuse: "复用已有回答", add: "补充考点", deepen: "继续深挖", practice: "换个条件练习",
};
const kinds: Record<string, string> = {
  job: "本场岗位", jd: "岗位原文", resume: "投递版简历", answer: "已确认的个人稿",
  difficulty: "复盘卡点", method: "复盘做法", experience: "本次提供的面经",
};
const dateTime = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" });

function Saved({ event, files }: { event: Activity; files: FileItem[] }) {
  const { result, refs } = event;
  return <article className="iv-panel iv-stack">
    <div>
      <h3>本场准备建议</h3>
      <p className="hint">
        <time dateTime={event.created_at}>{dateTime.format(new Date(event.created_at))}</time>
        {" · 按当时选定的材料生成"}
      </p>
      {event.goal && <p className="iv-verbatim">当时的目标 · {event.goal}</p>}
    </div>
    {result?.items?.map((item, index) => <div key={index}>
      <strong>{actions[item.action]} · {item.focus}</strong>
      <p className="iv-verbatim">{item.advice}</p>
      <details>
        <summary>查看依据 · {item.evidence.length} 处</summary>
        {item.evidence.map(({ref, quote}, i) => {
          const source = refs?.[ref];
          const downloadable = source?.kind === "resume" && files.some(f => f.kind === "resume" && f.id === source.id);
          return <div key={i}>
            <small>{source ? kinds[source.kind] : "当时的材料"}
              {source?.label && source.label !== kinds[source.kind] && " · " + source.label}
            </small>
            <p className="iv-verbatim">「{quote}」</p>
            {downloadable && <a href={api.download(source.id)} download>下载当时选定的简历</a>}
          </div>;
        })}
      </details>
    </div>)}
    {result?.question && <p className="iv-verbatim">需要核对 · {result.question}</p>}
  </article>;
}

function Prepare({ round, journal, cancel, done }: Pick<Props, "round" | "journal"> & {
  cancel: () => void; done: (usage: string) => void;
}) {
  const [goal, setGoal] = useState("");
  const [experience, setExperience] = useState("");
  const [selected, choose] = useState<string[]>(["job"]);
  const [extra, setExtra] = useState<Materials>();
  const [query, search] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState("");
  const count = selected.length + (experience.trim() ? 1 : 0);
  const initial = Object.entries(journal.materials);
  async function load() {
    if (busy) return;
    setBusy(true); fail("");
    try {
      const all = await request<Materials>(interviews + "/rounds/" + encodeURIComponent(round.id) + "/materials");
      setExtra(Object.fromEntries(Object.entries(all).filter(([, item]) =>
        ["answer", "difficulty", "method"].includes(item.kind))));
    } catch (cause) {
      fail(errorMessage(cause, "暂时无法读取个人稿和复盘经验，可以只用本场材料。"));
    } finally { setBusy(false); }
  }
  function option([id, item]: [string, Material]) {
    const title = id === "job" ? item.text : item.label;
    return <div key={id}>
      <label className="iv-check">
        <input type="checkbox" checked={selected.includes(id)} disabled={id === "job"}
          onChange={event => choose(event.target.checked ? [...selected, id] : selected.filter(key => key !== id))} />
        <span>{kinds[item.kind]}{title && title !== kinds[item.kind] && " · " + title}</span>
      </label>
      {extra?.[id] && <details>
        <summary>核对这份内容</summary>
        <p className="iv-verbatim">{item.text}</p>
      </details>}
    </div>;
  }
  const needle = query.trim().toLowerCase();
  const shown = Object.entries(extra ?? {}).filter(([id, item]) =>
    selected.includes(id) || [item.label, item.text, kinds[item.kind]].some(text => text?.toLowerCase().includes(needle)));
  return <div className="iv-panel iv-stack">
    <div className="iv-inline">
      <h3>为这轮选材料</h3>
      <small>共 {count} 份</small>
    </div>
    {initial.map(option)}
    {extra ? <>
      <label>找已确认的个人稿或复盘经验
        <input type="search" placeholder="搜条目、题目或关键词" value={query} onChange={e => search(e.target.value)} />
      </label>
      {!!needle && <p className="hint">已选项始终保留在列表中。</p>}
      {shown.length ? shown.map(option) : <p>没有可选的匹配内容。</p>}
    </> : <div className="iv-inline">
      <button type="button" onClick={() => void load()} disabled={busy}>
        {busy ? "正在读取本机记录…" : "另选已确认的个人稿和复盘经验"}
      </button>
    </div>}
    {error && <Notice error>{error}</Notice>}
    <label>相关面经（可选）
      <textarea value={experience} rows={3} onChange={e => setExperience(e.target.value)}
        placeholder="粘贴和这轮有关的原问题，注明出处" />
    </label>
    <label>本次准备目标（可选）
      <textarea value={goal} rows={2} onChange={e => setGoal(e.target.value)}
        placeholder="例如，先看哪些回答可以复用，再挑一个需要补充的考点" />
    </label>
    {count > 160 && <p role="alert">本次最多选择 160 份材料，含本场岗位和补充面经。</p>}
    {(experience.length > 12000 || goal.length > 3000) &&
      <p role="alert">面经最多 12000 字，目标最多 3000 字，请缩小范围。</p>}
    <TaskPrompt mode="session_prep" label="核对本场准备范围"
      disabled={busy || count > 160 || experience.length > 12000 || goal.length > 3000}
      payload={{
        round_id: round.id, round_revision: round.revision, revision: journal.revision,
        selected, goal: goal.trim(), experience: experience.trim(),
      }}
      onResult={(_, receipt) => done(receipt.input_tokens == null || receipt.output_tokens == null
        ? "本次用量请查看平台。"
        : "本次输入 " + receipt.input_tokens + "、输出 " + receipt.output_tokens + " tokens。")} />
    <div className="iv-inline"><button type="button" className="quiet" onClick={cancel}>收起材料选择</button></div>
  </div>;
}

export function SessionPrep(props: Props) {
  if (props.round.id !== props.journal.round_id) return <Notice error>
    本轮材料尚未同步，请重新读取。<button type="button" onClick={props.refresh}>刷新本轮</button>
  </Notice>;
  return <RoundPrep key={props.round.id} {...props} />;
}

function RoundPrep({ round, journal, files, refresh }: Props) {
  const [latest, ...earlier] = journal.activity.filter(item => item.mode === "session_prep").reverse();
  const [editing, edit] = useState(!latest);
  const [usage, tell] = useState("");
  const resume = Object.entries(journal.materials).find(([, item]) => item.kind === "resume");
  const file = resume && files.find(item => item.id === resume[0] && item.kind === "resume");
  const jd = journal.materials.jd?.text;
  return <section className="iv-stack" aria-label="本场准备">
    <div className="iv-panel iv-stack">
      <h3>{roundName(round)} · 本场材料</h3>
      <div className="iv-inline">
        <span>投递版简历 · {resume?.[1].label ?? "未记录"}</span>
        {file && <a href={api.download(file.id)} download={file.name}>
          <Icon name="download" size={15} />下载投递版
        </a>}
      </div>
      {jd ? <details><summary>查看岗位原文</summary><p className="iv-verbatim">{jd}</p></details>
        : <p>还没有岗位原文。可以只用岗位信息，或自己补充面经。</p>}
    </div>
    {usage && <Notice>已保存本轮建议。{usage}</Notice>}
    {latest && <Saved event={latest} files={files} />}
    {earlier.length > 0 && <details>
      <summary>此前的准备建议 · {earlier.length} 次</summary>
      <div className="iv-stack">{earlier.map(event => <Saved event={event} files={files} key={event.id} />)}</div>
    </details>}
    {editing
      ? <Prepare round={round} journal={journal} cancel={() => edit(false)}
          done={text => { edit(false); tell(text); refresh(); }} />
      : <div className="iv-inline">
          <button type="button" onClick={() => { edit(true); tell(""); }}>
            {latest ? "另选材料或调整目标" : "针对本场准备"}
          </button>
        </div>}
  </section>;
}
