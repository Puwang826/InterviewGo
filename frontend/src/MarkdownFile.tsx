import { useEffect, useState } from "react";
import { Drawer, localTime } from "./Drawer";
import { Notice } from "./ui";
import "./MarkdownFile.css";

const limit = 1024 * 1024;
const bom = "\uFEFF";
type NoteFile = FileSystemFileHandle & {
  requestPermission(options: { mode: "read" | "readwrite" }): Promise<PermissionState>;
};
type Picker = (options: {
  multiple: false;
  excludeAcceptAllOption: true;
  types: { description: string; accept: Record<string, string[]> }[];
}) => Promise<NoteFile[]>;
type Plan = {
  handle: NoteFile;
  before: string;
  after: string;
  restore: boolean;
  changedFrom?: string;
};
type Backup = {
  id: string;
  when: string;
  handle: NoteFile;
  before: Blob;
  after: Blob;
  restore: boolean;
  complete: boolean;
};

class Problem extends Error {}
export class Changed extends Error {
  latest: string;
  constructor(latest: string) {
    super("原件又有变化，已暂停。请先核对其他编辑，再决定是否替换整份文件。");
    this.latest = latest;
  }
}

// 只在浏览器中持有明确选定的文件句柄。历史列表读取 Blob 引用，展开某次修改才读正文。
async function transaction<T>(scope: string, write: boolean, run: (store: IDBObjectStore) => IDBRequest<T>) {
  if (!/^[a-f0-9]{32}$/.test(scope)) throw new Problem("未能核对当前工作区，已暂停文件操作。");
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const open = indexedDB.open("interviewgo-markdown-" + scope, 1);
    open.onupgradeneeded = () => open.result.createObjectStore("changes", { keyPath: "id" });
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction("changes", write ? "readwrite" : "readonly", { durability: "strict" });
      const request = run(tx.objectStore("changes"));
      tx.oncomplete = () => resolve(request.result);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

const historyFor = (scope: string) => ({
  list: () => transaction<Backup[]>(scope, false, store => store.getAll()),
  put: (backup: Backup) => transaction(scope, true, store => store.put(backup)),
  get: (id: string) => transaction<Backup | undefined>(scope, false, store => store.get(id)),
});

async function text(blob: Blob) {
  if (blob.size > limit) throw new Problem("当前支持不超过 1 MiB 的 Markdown 文件。");
  try {
    const raw = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await blob.arrayBuffer());
    if (raw.includes("\0")) throw new Error();
    return raw;
  } catch {
    throw new Problem("无法完整读取 UTF-8 文本，请核对编码和文件是否正在被编辑。");
  }
}

async function read(handle: NoteFile) {
  if (handle.kind !== "file" || !/\.md$/i.test(handle.name)) throw new Problem("请选择一个 .md 文件。");
  const file = await handle.getFile();
  if (file.name !== handle.name) throw new Problem("原件名称已变化，请重新选择。");
  return text(file);
}

const visible = (raw: string) => raw.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");

// textarea 只返回 LF。修改范围外保留原始行尾，新增行沿用文件首次出现的换行符。
export function revisedText(raw: string, draft: string) {
  const before = visible(raw).split("\n");
  const after = draft.replace(/\r\n?/g, "\n").split("\n");
  const endings = raw.match(/\r\n?|\n/g) ?? [];
  const fallback = endings[0] ?? "\n";
  let prefix = 0;
  while (prefix < before.length && before[prefix] === after[prefix]) prefix++;
  let suffix = 0;
  while (suffix < Math.min(before.length, after.length) - prefix &&
    before.at(-1 - suffix) === after.at(-1 - suffix)) suffix++;
  return (raw.startsWith(bom) ? bom : "") + after.map((line, i) => {
    if (i === after.length - 1) return line;
    const from = i < prefix ? i : i >= after.length - suffix ? i + before.length - after.length : -1;
    return line + (endings[from] ?? fallback);
  }).join("");
}

async function permit(handle: NoteFile, mode: "read" | "readwrite") {
  if (await handle.requestPermission({ mode }) !== "granted") {
    throw new Problem("没有获得文件权限，原件未修改。仍可复制建议或下载备份。");
  }
}

export async function writeConfirmed(plan: Plan, archive: ReturnType<typeof historyFor>) {
  const { handle, before, after } = plan;
  if (after === before) throw new Problem("内容相同，无需写入。");
  const check = async () => {
    const latest = await read(handle);
    if (latest !== before) throw new Changed(latest);
  };
  const backup: Backup = {
    id: crypto.randomUUID(), when: new Date().toISOString(), handle,
    before: new Blob([before]), after: new Blob([after]), restore: plan.restore, complete: false,
  };
  await permit(handle, "readwrite");
  if (await text(backup.after) !== after) throw new Problem("待写入内容无法完整保留，请核对文本。");
  await check();
  try {
    await archive.put(backup);
    const copy = await archive.get(backup.id);
    if (!copy || !await handle.isSameEntry(copy.handle) ||
      await text(copy.before) !== before || await text(copy.after) !== after) throw new Error();
  } catch {
    throw new Problem("浏览器未能保存并核验备份，已停止写入。请保留建议稿并检查本机可用空间。");
  }
  // 变更先进入临时流。关闭流会替换原件，在此之前再核对原件，冲突时放弃临时流。
  const options = { mode: "exclusive", keepExistingData: false };
  const stream = await handle.createWritable(options);
  try {
    await stream.write(backup.after);
    await check();
  } catch (error) {
    await stream.abort().catch(() => {});
    throw error;
  }
  try {
    await stream.close();
    if (await read(handle) !== after) throw new Error();
    await archive.put({ ...backup, complete: true });
  } catch {
    throw new Problem("写入结果无法核实。修改前的备份已保留，请先检查原件及修改历史，勿重复提交。");
  }
}

function Difference({ before, after }: { before: string; after: string }) {
  // 展示从首处差异到末处差异的完整区间，保留换行、空格和相邻上下文。
  const a = before.split(/(?<=\n)|(?<=\r)(?!\n)/);
  const b = after.split(/(?<=\n)|(?<=\r)(?!\n)/);
  let start = 0, tail = 0;
  while (start < a.length && a[start] === b[start]) start++;
  while (tail < Math.min(a.length, b.length) - start && a.at(-1 - tail) === b.at(-1 - tail)) tail++;
  const segment = (lines: string[]) => {
    const delta = lines.slice(start, lines.length - tail).join("");
    return delta ? delta.replace(/^\uFEFF/, "〔BOM〕").replace(/\r\n|\r|\n/g, ending =>
      ending === "\r\n" ? "↵ CRLF\n" : ending === "\r" ? "↵ CR\n" : "↵\n") : "（空）";
  };
  return <div className="md-diff">
    <small>第 {start + 1} 行起 · ↵ 表示换行</small>
    {start > 0 && <pre>{a[start - 1]}</pre>}
    <div className="md-before"><strong>修改前</strong><pre>{segment(a)}</pre></div>
    <div className="md-after"><strong>修改后</strong><pre>{segment(b)}</pre></div>
    {tail > 0 && <pre>{a[a.length - tail]}</pre>}
  </div>;
}

function download(backup: Backup) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(backup.before);
  link.download = "修改前-" + backup.handle.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}

export function MarkdownFile({ close, initialText, scope }: { close: () => void; initialText?: string; scope: string }) {
  const history = historyFor(scope);
  const browser = window as Window & { showOpenFilePicker?: Picker };
  const supported = browser.isSecureContext && typeof browser.showOpenFilePicker === "function";
  const [records, setRecords] = useState<Backup[]>([]);
  const [active, setActive] = useState<{ backup: Backup; before: string; after: string }>();
  const [editor, setEditor] = useState<{ handle: NoteFile; before: string; draft: string }>();
  const [plan, setPlan] = useState<Plan>();
  const [checked, setChecked] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<{ text: string; error?: boolean }>();
  const dirty = !!editor && visible(editor.before) !== visible(editor.draft);
  const canLeave = () => !dirty || window.confirm("这份编辑稿还没有写入原件，确认放弃改动？");
  useEffect(() => {
    if (!dirty && !pending) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, pending]);

  async function refresh() {
    try {
      const rows = await history.list();
      setRecords(rows.sort((a, b) => b.when.localeCompare(a.when)));
    } catch {
      setMessage({ error: true, text: "无法读取本浏览器的修改历史。无法备份时不会写入原件。" });
    }
  }
  useEffect(() => { void refresh(); }, []);

  async function run(action: () => Promise<void>) {
    setPending(true);
    setMessage(undefined);
    try {
      await action();
    } catch (error) {
      if (error instanceof Changed && plan) {
        setChecked(false);
        setPlan({ ...plan, before: error.latest, changedFrom: plan.before });
      }
      if (!(error instanceof DOMException && error.name === "AbortError")) {
        setMessage({ error: true, text: error instanceof Problem || error instanceof Changed ?
          error.message : "无法访问该文件。请核对浏览器授权、文件位置或是否正在其他窗口编辑。" });
      }
    } finally {
      setPending(false);
    }
  }

  async function selectFile() {
    if (!browser.showOpenFilePicker) throw new Problem("当前浏览器无法选择本机文件。");
    const [handle] = await browser.showOpenFilePicker({
      multiple: false, excludeAcceptAllOption: true,
      types: [{ description: "Markdown 笔记", accept: { "text/markdown": [".md"] } }],
    });
    return handle;
  }

  async function pick() {
    const handle = await selectFile();
    const before = await read(handle);
    const raw = visible(before);
    const separator = raw && !raw.endsWith("\n") ? "\n\n" : "";
    setEditor({ handle, before, draft: initialText ? raw + separator + initialText : raw });
    setActive(undefined);
  }

  async function restore() {
    if (!active) return;
    // 浏览器只显示文件名。本人重新定位目标，再核对句柄，避免恢复到其他目录中的同名文件。
    const handle = await selectFile();
    if (!await handle.isSameEntry(active.backup.handle)) {
      throw new Problem("选中的文件和当时修改的原件不同。请核对目录和文件名，未执行恢复。");
    }
    const before = await read(handle);
    if (before === active.before) throw new Problem("原件与这个修改前版本相同，无需恢复。");
    setChecked(false);
    setPlan({ handle, before, after: active.before, restore: true,
      changedFrom: before === active.after ? undefined : active.after });
  }

  async function confirm() {
    if (!plan) return;
    try {
      await writeConfirmed(plan, history);
      setPlan(undefined);
      setEditor(undefined);
      setActive(undefined);
      setMessage({ text: plan.restore ? "已恢复并核对原件。恢复前的内容也可找回。" : "已写入并核对原件，可在修改历史中恢复。" });
    } finally {
      await refresh();
    }
  }

  const needsCheck = plan && (plan.changedFrom !== undefined || !visible(plan.after).trim());
  return <Drawer title="外部 Markdown 笔记" subtitle="本机文件" close={() => { if (canLeave()) close(); }} locked={pending}>
    <div className="md-file">
      {message && <Notice error={message.error}>{message.text}</Notice>}
      {plan ? <>
        <h3>{plan.restore ? "恢复预览" : "写入预览"} · {plan.handle.name}</h3>
        {plan.changedFrom !== undefined && <div className="md-conflict">
          <strong>原件已有后续修改，整份替换会影响这些内容</strong>
          <Difference before={plan.changedFrom} after={plan.before} />
        </div>}
        <p>请核对这次要写入的变化。确认时会先备份当前原件。</p>
        <Difference before={plan.before} after={plan.after} />
        {needsCheck && <label className="md-check">
          <input type="checkbox" checked={checked} onChange={event => setChecked(event.target.checked)} />
          {visible(plan.after).trim() ? "我已核对后续改动，允许替换整份文件" : "我已核对，确认将文件内容清空"}
        </label>}
        <div className="panel-actions">
          <button disabled={pending} onClick={() => { setPlan(undefined); setMessage(undefined); }}>取消预览</button>
          <button className="primary" disabled={pending || (!!needsCheck && !checked)}
            onClick={() => run(confirm)}>{plan.restore ? "确认恢复原件" : "确认写入原件"}</button>
        </div>
      </> : editor ? <>
        <h3>{editor.handle.name}</h3>
        <p>{initialText && "建议稿已放在末尾，可自行调整位置。"}编辑和预览不会修改原件。</p>
        <label className="field">修改后的完整内容
          <textarea rows={14} value={editor.draft} disabled={pending}
            onChange={event => setEditor({ ...editor, draft: event.target.value })} />
        </label>
        <div className="panel-actions">
          <button disabled={pending} onClick={() => { if (canLeave()) { setEditor(undefined); setMessage(undefined); } }}>取消编辑</button>
          <button className="primary" disabled={pending || visible(editor.before) === visible(editor.draft)}
            onClick={() => {
              setChecked(false);
              setMessage(undefined);
              setPlan({ ...editor, after: revisedText(editor.before, editor.draft), restore: false });
            }}>预览差异</button>
        </div>
      </> : <>
        <div className="panel-block">
          <h3>选一份原件，在本机修改</h3>
          <p>仅打开你选择的 UTF-8 .md 文件，最大 1 MiB。确认后才请求写入权限，不向模型发送内容。</p>
          <p>修改前后全文和文件授权记录保存在此浏览器的本站数据中。清除站点数据将丢失备份，重要文件请另存一份。</p>
          {supported ? <button className="primary" disabled={pending} onClick={() => run(pick)}>选择 Markdown 文件</button>
            : <Notice error>请用支持本机文件选择的桌面版 Chrome 或 Edge 访问本机工作台，也可手动复制建议。</Notice>}
        </div>
        {initialText && <label className="field">建议稿<textarea rows={5} readOnly value={initialText} /></label>}
        <h3>修改历史</h3>
        {!records.length && <p>这里会保留每次写入和恢复前的版本。</p>}
        {records.map(backup => (
          <div key={backup.id} className="md-record">
            <div className="md-heading">
              <div><strong>{backup.handle.name}</strong>
                <small>{localTime(backup.when)} · {backup.restore ? "恢复" : "写入"}{!backup.complete && "结果待核对"}</small>
              </div>
              <button disabled={pending} onClick={() => run(async () => {
                if (active?.backup.id === backup.id) setActive(undefined);
                else setActive({ backup, before: await text(backup.before), after: await text(backup.after) });
              })}>{active?.backup.id === backup.id ? "收起" : "查看差异"}</button>
            </div>
            {active?.backup.id === backup.id && <>
              <Difference before={active.before} after={active.after} />
              <p>预览恢复时请重新选择原件。即使文件同名，也会核对是否为上次修改的文件。</p>
              <div className="panel-actions">
                <button disabled={pending} onClick={() => download(backup)}>下载修改前版本</button>
                <button disabled={!supported || pending} onClick={() => run(restore)}>预览恢复</button>
              </div>
            </>}
          </div>
        ))}
      </>}
    </div>
  </Drawer>;
}
