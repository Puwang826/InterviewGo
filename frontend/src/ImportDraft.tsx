import { useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, type Profile } from "./api";
import { useOnlyLocal } from "./AgentMode";
import { ModelTarget, modelAvailable } from "./ImportConsent";
import { Picker } from "./Picker";
import { positions } from "./RoundJobPicker";
import { Icon, Notice } from "./ui";

export const statuses = {
  submitted: "已投", planned: "待投", unknown: "进度未知", lead: "公司线索", issue: "待核对",
};
const labels = { company: "公司名称", title: "岗位名称", status: "投递进度", applied_on: "投递日期", url: "岗位链接" };
interface Fields {
  company: string;
  title: string;
  status: Exclude<keyof typeof statuses, "issue">;
  applied_on: string | null;
  url: string | null;
}
interface Candidate extends Fields {
  id: string;
  revision: number;
}
interface Facts extends Omit<Fields, "status"> {
  status: keyof typeof statuses;
}
export interface Row extends Facts {
  number: number;
  raw_status: string;
  reason: string | null;
  state: "ready" | "saved" | "issue" | "duplicate" | "skipped";
  edited?: boolean;
  original?: Facts;
  decision?: "link" | "new" | "skip" | null;
  target_id?: string | null;
  candidates?: Candidate[];
  peer_number?: number;
}
type Command = { changes: Partial<Fields> } | { action: "new" | "skip" | "reset" } |
  { action: "link"; target_id: string; target_revision: number };
export interface DraftAccess {
  profile: Profile;
  suggest: (number: number, text: string) => Promise<{ changes: Partial<Fields> }>;
  change: (number: number, command: Command) => Promise<Row[]>;
  refresh: () => void;
}
export type EditMode = "edit" | "compare" | "suggest";
interface DialogProps {
  row: Row;
  peer?: Row;
  draft: DraftAccess;
  initialMode: EditMode;
  cancel: () => void;
  updated: (number: number, rows: Row[]) => void;
}

function display(field: keyof Fields, value: string | null) {
  return field === "status" ? statuses[value as keyof typeof statuses] : value || "未填写";
}

function Comparison({ row, other, heading }: { row: Row; other: Partial<Facts>; heading: string }) {
  const fields = (Object.keys(labels) as (keyof Fields)[]).filter(name => name in other);
  return (
    <div className="draft-compare">
      <div><span>字段</span><strong>当前草稿</strong><strong>{heading}</strong></div>
      {fields.map(field => (
        <div key={field} className={row[field] === other[field] ? "" : "draft-different"}>
          <span>{labels[field]}</span>
          <span>{display(field, row[field])}</span>
          <span>{display(field, other[field] ?? null)}</span>
        </div>
      ))}
    </div>
  );
}

function CompareDuplicate({ row, peer, change }: { row: Row; peer?: Row; change: (command: Command) => void }) {
  const candidates = row.candidates ?? [];
  const [selected, setSelected] = useState(row.target_id ?? "");
  const target = candidates.find(candidate => candidate.id === selected) ?? candidates[0];
  if (row.state === "skipped") {
    return (
      <>
        <p>撤销跳过后，这一行会回到核对草稿，不会直接计入投递数。</p>
        <button className="primary" onClick={() => change({ action: "reset" })}>撤销跳过</button>
      </>
    );
  }
  return (
    <>
      {target ? (
        <>
          {candidates.length > 1 && (
            <label className="draft-field">对比哪条已有记录
              <Picker label="已有记录" value={target.id} onChange={setSelected} placeholder="搜索公司或岗位"
                options={positions(candidates).map(({ job, label, detail }) => ({
                  value: job.id,
                  label: job.company + " · " + (job.title || "公司线索"),
                  detail: detail || statuses[job.status],
                  selectedLabel: label,
                }))} />
            </label>
          )}
          <p className="hint">底色标出不同的内容。如果是同一次投递，关联后会沿用右侧记录，不覆盖原有信息。</p>
          <Comparison row={row} other={target} heading="已有记录" />
        </>
      ) : (
        <>
          {peer && <Comparison row={row} other={peer} heading={`第 ${peer.number} 行`} />}
          <p>当前没有可关联的工作台记录。如果同一张表里有重复行，可先将其中一行作为新记录保存，再来关联其余行。</p>
        </>
      )}
      <p className="hint">如属不同招聘批次，可作为新记录。确定选择后仍需勾选并保存。跳过的行可随时恢复。</p>
      <div className="draft-actions">
        {row.decision && <button onClick={() => change({ action: "reset" })}>撤销选择</button>}
        <button onClick={() => change({ action: "skip" })}>跳过此行</button>
        <button onClick={() => change({ action: "new" })}>作为新记录</button>
        {target && <button className="primary"
          onClick={() => change({ action: "link", target_id: target.id, target_revision: target.revision })}>
          关联已有记录
        </button>}
      </div>
    </>
  );
}

export function DraftDialog({ row, peer, initialMode, draft, updated, cancel }: DialogProps) {
  const onlyLocal = useOnlyLocal();
  const modal = useRef<HTMLDialogElement>(null);
  const working = useRef(false);
  const [selectedMode, setMode] = useState(initialMode);
  const mode = onlyLocal && selectedMode === "suggest" ? "edit" : selectedMode;
  const [pending, setPending] = useState("");
  const [failure, setFailure] = useState<{ message: string; stale: boolean }>();
  const [text, setText] = useState("");
  const [sent, setSent] = useState("");
  const [proposal, setProposal] = useState<Partial<Fields>>();
  const [company, setCompany] = useState(row.company);
  const [title, setTitle] = useState(row.title);
  const [status, setStatus] = useState(row.status);
  const [date, setDate] = useState(row.applied_on ?? "");
  const [url, setUrl] = useState(row.url ?? "");
  const duplicate = row.state === "duplicate" || !!row.decision;
  const enabled = !onlyLocal && modelAvailable(draft.profile);
  const dirty = company.trim() !== row.company || title.trim() !== row.title || status !== row.status ||
    (date || null) !== row.applied_on || (url.trim() || null) !== row.url;
  const invalid = !company.trim() ? "请填写公司名称。" : status === "issue" ? "请确认投递进度。" :
    status === "lead" && title.trim() ? "保留公司线索时请将岗位名称留空。" :
    status !== "lead" && !title.trim() ? "请填写岗位名称，或将进度改为公司线索。" :
    status !== "submitted" && date ? "只有已投岗位可填写投递日期，请更正进度或清空日期。" : "";

  useEffect(() => {
    const dialog = modal.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);

  function switchMode(next: EditMode) {
    setMode(next);
    setFailure(undefined);
  }

  async function run(command?: Command) {
    if (working.current || (!command && !enabled)) return;
    working.current = true;
    setPending(command ? "正在更新草稿…" : "正在生成修改建议…");
    setFailure(undefined);
    try {
      if (command) {
        const nextRows = await draft.change(row.number, command);
        updated(row.number, nextRows);
      } else {
        setSent(text.trim());
        const result = await draft.suggest(row.number, text.trim());
        setProposal(result.changes);
      }
    } catch (cause) {
      const stale = cause instanceof ApiError && cause.status === 409 ||
        !!command && (!(cause instanceof ApiError) || cause.status >= 500);
      setFailure({
        message: errorMessage(cause, command ? "没有收到结果，请刷新草稿核对。" : "未能取得修改建议。") +
          (command ? "" : " 草稿未改动，不会自动重试。"),
        stale,
      });
    } finally {
      setPending("");
      working.current = false;
    }
  }

  return (
    <dialog ref={modal} className="draft-dialog" aria-labelledby="draft-title"
      onCancel={event => { event.preventDefault(); if (!working.current) cancel(); }}>
      <div className="draft-heading">
        <h2 id="draft-title">核对草稿 · 第 {row.number} 行</h2>
        <button className="quiet" aria-label="关闭核对" onClick={cancel} disabled={!!pending}><Icon name="close" /></button>
      </div>
      <p>{row.company || "缺少公司"} · {row.title || "未填写岗位"}</p>
      {row.reason && <p className="draft-reason">{row.reason}</p>}
      <fieldset disabled={!!pending || failure?.stale}>
        {row.state !== "skipped" && (!onlyLocal || duplicate) && (
          <div className="draft-tabs">
            <button aria-pressed={mode === "edit"} onClick={() => switchMode("edit")}>直接修改</button>
            {!onlyLocal && <button aria-pressed={mode === "suggest"} onClick={() => switchMode("suggest")}>一句话更正</button>}
            {duplicate && <button aria-pressed={mode === "compare"} onClick={() => switchMode("compare")}>核对重复</button>}
          </div>
        )}
        {mode !== "edit" && dirty && <p className="draft-reason">直接修改里的输入尚未应用，确认其他操作会舍弃这些输入。</p>}
        {mode !== "compare" && row.decision && <p className="hint">修改后需要重新核对是否重复。</p>}
        {mode === "compare" && <CompareDuplicate row={row} peer={peer} change={command => void run(command)} />}
        {mode === "edit" && (
          <form onSubmit={event => {
            event.preventDefault();
            if (invalid || status === "issue" || !dirty) return;
            void run({ changes: {
              company: company.trim(), title: title.trim(), status, applied_on: date || null, url: url.trim() || null,
            } });
          }}>
            <div className="draft-fields">
              <label className="draft-field">公司名称
                <input value={company} required maxLength={120} onChange={event => setCompany(event.target.value)} />
              </label>
              <label className="draft-field">岗位名称
                <input value={title} maxLength={4300} onChange={event => setTitle(event.target.value)} />
              </label>
              <label className="draft-field">投递进度
                <select aria-label="投递进度" value={status} onChange={event => setStatus(event.target.value as Row["status"])}>
                  {status === "issue" && <option value="issue" disabled>请选择</option>}
                  <option value="submitted">已投</option><option value="planned">待投</option>
                  <option value="unknown">进度未知</option><option value="lead">公司线索</option>
                </select>
              </label>
              <label className="draft-field">投递日期
                <input type="date" value={date} disabled={status !== "submitted" && !date}
                  onChange={event => setDate(event.target.value)} />
              </label>
              <label className="draft-field">岗位链接
                <input type="url" placeholder="https://" value={url} onChange={event => setUrl(event.target.value)} />
              </label>
            </div>
            {invalid && <p className="hint">{invalid}</p>}
            <div className="draft-actions">
              {row.original && <button type="button" onClick={() => {
                if (!row.original) return;
                setCompany(row.original.company);
                setTitle(row.original.title);
                setStatus(row.original.status);
                setDate(row.original.applied_on ?? "");
                setUrl(row.original.url ?? "");
              }}>填回原值</button>}
              <button type="button" onClick={() => run({ action: "skip" })}>跳过此行</button>
              <button className="primary" disabled={!!invalid || !dirty}>更新草稿</button>
            </div>
          </form>
        )}
        {mode === "suggest" && (
          <>
            <label className="draft-field">更正说明
              <textarea value={text} rows={3} placeholder="例如，把这个岗位改成平台开发，进度改成已投。"
                maxLength={1000} readOnly={!!proposal} onChange={event => setText(event.target.value)} />
            </label>
            {proposal ? (
              <>
                <Comparison row={row} other={proposal} heading="建议改为" />
                <div className="draft-actions">
                  <button onClick={() => { setProposal(undefined); setFailure(undefined); }}>放弃建议</button>
                  <button className="primary" onClick={() => run({ changes: proposal })}>应用到草稿</button>
                </div>
              </>
            ) : (
              <>
                <p className="hint">{enabled
                  ? <>只将你输入的说明发给 <ModelTarget profile={draft.profile} />。调用一次，可能计费。不会附上表格内容。</>
                  : "请先在模型设置中补充密钥，或选择直接修改。"}</p>
                {!pending && sent && sent === text.trim() && <p className="hint">已处理过这段说明。可改写说明或直接修改。</p>}
                <div className="draft-actions">
                  <button className="primary" disabled={!enabled || !text.trim() || sent === text.trim()}
                    onClick={() => run()}>生成修改建议</button>
                </div>
              </>
            )}
          </>
        )}
      </fieldset>
      {pending && <Notice>{pending}</Notice>}
      {failure && (
        <Notice error>
          <span>{failure.message}</span>
          {failure.stale && <button onClick={() => { cancel(); draft.refresh(); }}>刷新草稿</button>}
        </Notice>
      )}
    </dialog>
  );
}
