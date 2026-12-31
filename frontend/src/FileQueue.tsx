import { useEffect, useRef, useState } from "react";
import type { FileKind } from "./api";
import { Icon } from "./ui";
import "./FileQueue.css";

export type QueueItem = { kind: FileKind; file: File };
// null 为确定保存，字符串为确定拒绝。未收到回执时，先核对，不加入再次提交。
export type SaveQueue = (items: QueueItem[], saved: number) => Promise<(string | null | undefined)[]>;
type Row = QueueItem & { id: number; result?: string | null; uncertain?: boolean };
type Props = {
  initial: File[];
  kind: FileKind;
  save: SaveQueue;
  busy: boolean;
  cancel: () => void;
  openLibrary: () => void;
};

const accepted = ".pdf,.doc,.docx,.md,.txt,.png,.jpg,.jpeg";

function ReplaceFile({ replace }: { replace: (file: File) => void }) {
  const input = useRef<HTMLInputElement>(null);
  return <>
    <input type="file" hidden accept={accepted} ref={input} onChange={event => {
      const file = event.target.files?.[0];
      event.target.value = "";
      if (file) replace(file);
    }}/>
    <button type="button" className="quiet" onClick={() => input.current?.click()}>换文件</button>
  </>;
}

function suggestedKind(file: File, fallback: FileKind): FileKind {
  const name = file.name.normalize("NFKC").replace(/\.[^.]+$/, "");
  const resume = /简历|履历|(?:^|[^a-z])(?:résumé|resume|cv)(?:$|[^a-z]|v\d)/i.test(name);
  const material = /笔记|知识|面经|题库|文档|讲义|复盘|面试题|(?:^|[^a-z])notes?(?:$|[^a-z])/i.test(name);
  if (resume === material) return fallback;
  return resume ? "resume" : "material";
}

export function FileQueue({ initial, kind, save, busy, cancel, openLibrary }: Props) {
  // 同名文件各占一行，追加时不重算先前选定的分类。
  const [rows, setRows] = useState<Row[]>(() => initial.map((file, id) => ({
    id, file, kind: initial.length === 1 ? kind : suggestedKind(file, kind),
  })));
  const nextId = useRef(initial.length);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const [saving, setSaving] = useState(false);
  const pending = rows.filter(row => row.result !== null && !row.uncertain);
  const saved = rows.filter(row => row.result === null).length;
  const failed = rows.filter(row => row.result).length;
  const uncertain = rows.some(row => row.uncertain);
  const locked = busy || saving;
  const invalid = pending.some(row => row.result && (!row.file.size || row.file.size > 20 * 1024 * 1024));
  const progress = [
    saved && `已保存 ${saved} 份`,
    pending.length && `待保存 ${pending.length} 份`,
    uncertain && `待核对 ${rows.length - saved - pending.length} 份`,
  ].filter(Boolean).join("，");

  useEffect(() => {
    if (!locked && failed) list.current?.querySelector("[data-error]")?.scrollIntoView({block:"nearest"});
  }, [locked, failed]);

  async function submit() {
    if (locked || uncertain || invalid || !pending.length) return;
    setSaving(true);
    const unknown = "未收到保存结果，请先到资料库核对。";
    let results: Awaited<ReturnType<SaveQueue>>;
    try {
      results = await save(pending.map(({kind, file}) => ({kind, file})), saved);
    } catch {
      results = [];
    }
    let index = 0;
    setRows(rows.map(row => {
      if (row.result === null || row.uncertain) return row;
      const result = results[index++];
      return {...row, result: result === undefined ? unknown : result, uncertain: result === undefined};
    }));
    setSaving(false);
  }

  return <fieldset className="file-queue" aria-label="整理文件" aria-busy={locked} disabled={locked}>
    <div className="file-queue-head">
      <span role="status" data-complete={saved === rows.length || undefined}>{progress}</span>
      <input type="file" ref={input} multiple hidden accept={accepted}
        onChange={event => {
          const added = Array.from(event.target.files ?? [], file => ({
            id: nextId.current++, file, kind: suggestedKind(file, kind),
          }));
          event.target.value = "";
          if (added.length) setRows([...rows, ...added]);
        }} />
      <button className="quiet" type="button" onClick={() => input.current?.click()}>
        <Icon name="plus" size={16}/>继续添加
      </button>
    </div>
    <ul className="file-queue-list" ref={list}>
      {rows.map(row => <li key={row.id} className="file-queue-row"
        data-saved={row.result === null || undefined} data-error={!!row.result || undefined}>
        <div className="file-queue-name">
          <Icon name={row.kind === "resume" ? "resume" : "file"} size={19}/>
          <div>
            <strong>{row.file.name}</strong>
            <small>{row.file.size.toLocaleString()} 字节</small>
          </div>
        </div>
        {row.result === null ? <span className="file-queue-saved">
          <Icon name="check" size={16}/>{row.kind === "resume" ? "简历" : "知识文档"} · 已保存
        </span> : <>
          <label>保存为
            <select aria-label="保存为" disabled={row.uncertain} value={row.kind} onChange={event => {
              const next = event.target.value as FileKind;
              setRows(rows.map(item => item.id === row.id ? {...item, kind: next} : item));
            }}>
              <option value="resume">简历</option>
              <option value="material">知识文档</option>
            </select>
          </label>
          <button type="button" className="quiet" onClick={() => {
            if (rows.length === 1) cancel();
            else setRows(rows.filter(item => item.id !== row.id));
          }}>移除</button>
          {row.result && <div className="file-queue-error">
            <span role="alert">{row.result}</span>
            {!uncertain && <ReplaceFile replace={file => setRows(rows.map(item =>
              item.id === row.id ? {id: row.id, kind: row.kind, file} : item
            ))}/>}
          </div>}
        </>}
      </li>)}
    </ul>
    <div className="file-queue-actions">
      <button type="button" className="quiet" onClick={cancel}>返回</button>
      {uncertain || !pending.length
        ? <button type="button" className="primary" onClick={openLibrary}>打开资料库</button>
        : <button type="button" className="primary" disabled={invalid} onClick={submit}>
          {saving ? "正在保存…" : "保存到资料库"}
        </button>}
    </div>
  </fieldset>;
}
