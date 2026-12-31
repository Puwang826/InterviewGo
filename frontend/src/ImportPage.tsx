import { useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, request, type ImportSummary, type Profile } from "./api";
import { useOnlyLocal } from "./AgentMode";
import { Header, Icon, Notice } from "./ui";
import { FeedbackLinks } from "./Feedback";
import { ImportConsent, type HeaderSample } from "./ImportConsent";
import { DraftDialog, statuses, type DraftAccess, type Row, type EditMode } from "./ImportDraft";
import { Picker, type PickerOption } from "./Picker";
import "./Import.css";

const columns = {
  company: "公司列", title: "岗位列", status: "状态列", applied_on: "投递日期列", url: "链接列",
};
type Mapping = Record<keyof typeof columns, string | null>;
interface Preview {
  sheet: string;
  header_row: number;
  columns: { id: string; label: string }[];
  mapping: Mapping;
  rows: Row[];
  skipped: number;
  warnings: string[];
  locked?: boolean;
}
interface Batch extends ImportSummary {
  sheets: string[];
  preview: Preview | null;
  fresh?: boolean;
}

const path = (id: string) => "/imports/" + encodeURIComponent(id);

export function JobLink({ url, job, full }: { url: string | null; job?: string; full?: boolean }) {
  if (!url) return null;
  let target: URL;
  try {
    target = new URL(url);
  } catch {
    return null;
  }
  if (!["https:", "http:"].includes(target.protocol) || target.username || target.password) return null;
  return (
    <a className="import-link" href={url} target="_blank" rel="noopener noreferrer" title={url}
      aria-label={job ? `查看岗位 · ${job} · ${target.host}` : undefined}>
      {job ? <>查看岗位<Icon name="external" size={14} /></> :
        <><Icon name="external" size={14} />{full ? <span>{url}</span> : target.host}</>}
    </a>
  );
}

function Original({ item }: { item: ImportSummary }) {
  return (
    <a className="import-original" href={"/api/v1" + path(item.id) + "/original"} download={item.name}>
      <Icon name="download" size={16} />下载原件
    </a>
  );
}

interface PageProps {
  initialId?: string;
  initialFile?: File;
  fromWelcome?: boolean;
  history: ImportSummary[];
  profile: Profile;
  onBack: (batchId?: string) => void;
  onAssess?: (batchId: string) => void;
}

export function ImportPage({ initialId, initialFile, fromWelcome, history, profile, onBack, onAssess }: PageProps) {
  const onlyLocal = useOnlyLocal();
  const [batch, setBatch] = useState<Batch>();
  const [savedBatch, setSavedBatch] = useState<string>();
  const [offer, setOffer] = useState<HeaderSample>();
  const [view, setView] = useState(0);
  const [pending, setPending] = useState(initialId ? "正在读取草稿…" : "");
  const [notice, setNotice] = useState<{ message: string; error?: boolean; refresh?: boolean }>();
  const working = useRef(false);
  const fileConsumed = useRef(false);
  const file = useRef<HTMLInputElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  async function load(route: string, progress: string, body?: object, selection?: number[]) {
    if (working.current) return;
    working.current = true;
    const identifying = route.endsWith("/identify");
    setPending(progress);
    setNotice(undefined);
    try {
      const result = await request<Batch | { exported_jobs: number }>(route, body ? "POST" : "GET", body);
      setOffer(undefined);
      if ("exported_jobs" in result) {
        setNotice({ message: `这是本工作区导出的文件，共 ${result.exported_jobs} 个岗位。已保留清单中的最新内容，未新增或覆盖记录。` });
        return;
      }
      if (route === "/imports" && !result.fresh && result.preview && result.total > 0) {
        const remaining = result.total - result.saved - (result.skipped ?? 0);
        setNotice({ message: "已恢复上次进度。" +
          (result.saved ? `已保存的 ${result.saved} 行不会重复写入。` : "") +
          (remaining > 0 ? `还有 ${remaining} 行待核对。` : "这张工作表已处理完毕。") });
      }
      // The sample contains only the local preview. No model call until explicit consent.
      if (!onlyLocal && result.fresh && result.preview && (route === "/imports" || route.endsWith("/preview"))) {
        setPending("正在本机准备表头预览…");
        try {
          const sample = await request<HeaderSample>(path(result.id) + "/sample", "POST", { revision: result.revision });
          if (!sample.token || !sample.sample?.headers?.length) throw new Error();
          setOffer(sample);
        } catch (cause) {
          setNotice({
            error: true,
            message: errorMessage(cause, "未能准备表头片段。") + " 未向模型发送内容，可在本机继续核对。",
            refresh: cause instanceof ApiError && cause.status === 409,
          });
        }
      }
      setBatch(result);
      setView(value => value + 1);
      if (identifying) setNotice({ message: "已按模型识别的表头生成草稿。请核对后再保存，列选错了可以调整。" });
      if (selection) {
        const chosen = new Set(selection);
        const saved = result.preview?.rows.filter(row => chosen.has(row.number) && row.state === "saved") ?? [];
        if (saved.length) setSavedBatch(result.id);
        const added = saved.filter(row => row.decision !== "link");
        const linked = saved.length - added.length;
        const leads = added.filter(row => row.status === "lead").length;
        const submitted = added.filter(row => row.status === "submitted").length;
        const issues = result.preview?.rows.filter(row => group(row) === "issue").length;
        const remaining = selection.length - saved.length;
        setNotice({
          message: `本次保存 ${saved.length} 行，新增已投 ${submitted} 份。` +
            (added.length ? `新增岗位 ${added.length - leads} 个，线索 ${leads} 条。` : "") +
            (linked ? `已关联 ${linked} 行，原记录保持不变。` : "") +
            (remaining ? `另有 ${remaining} 行未保存，请查看核对原因。` : issues ? `草稿中还有 ${issues} 行待核对。` : ""),
        });
      }
    } catch (cause) {
      if (identifying) setOffer(undefined);
      setNotice({
        error: true,
        message: errorMessage(cause, "未能取得结果，请重新查看导入进度。") +
          (identifying ? " 不会自动重试，可继续在本机核对。" : ""),
        refresh: !!batch && (!(cause instanceof ApiError) || cause.status === 409 ||
          (cause.status >= 500 && !(identifying && cause.status === 502))),
      });
    } finally {
      working.current = false;
      setPending("");
      window.scrollTo(0, 0);
    }
  }

  const resume = (id: string) => load(path(id), "正在读取草稿…");

  useEffect(() => {
    heading.current?.focus();
    window.scrollTo(0, 0);
    if (initialId) void resume(initialId);
    else if (initialFile && !fileConsumed.current) {
      fileConsumed.current = true;
      upload(initialFile);
    }
  }, [initialId, initialFile]);

  function upload(selected?: File) {
    if (!selected) return;
    if (!/\.xlsx$/i.test(selected.name) || selected.size > 10 * 1024 * 1024) {
      setNotice({ error: true, message: "请选择不超过 10 MiB 的 .xlsx 文件。" });
      return;
    }
    const form = new FormData();
    form.append("file", selected);
    void load("/imports", "正在本机读取工作簿…", form);
  }

  function preview(sheet: string, header_row?: number, mapping?: Mapping) {
    if (!batch) return;
    void load(path(batch.id) + "/preview", "正在本机生成预览…", {
      revision: batch.revision, sheet, header_row, mapping,
    });
  }

  function save(numbers: number[]) {
    if (!batch || !numbers.length) return;
    void load(path(batch.id) + "/commit", "正在保存所选记录…", { revision: batch.revision, numbers }, numbers);
  }

  function draft(current: Batch): DraftAccess {
    const endpoint = path(current.id);
    const revision = current.revision;
    return {
      profile,
      suggest: (number, text) => request(endpoint + "/suggest", "POST", {
        revision, number, model_revision: profile.revision, request_id: crypto.randomUUID(), text,
      }),
      async change(number, command) {
        const route = "changes" in command ? "/edit" : "/decide";
        const result = await request<Batch>(endpoint + route, "POST", { revision, number, ...command });
        setBatch(result);
        setNotice(undefined);
        return result.preview?.rows ?? [];
      },
      refresh: () => void resume(current.id),
    };
  }

  const back = () => onBack(fromWelcome ? batch?.id ?? initialId : savedBatch);
  return (
    <>
      <Header>
        <FeedbackLinks />
        <button className="quiet" onClick={back} disabled={!!pending}>
          <Icon name="back" />{fromWelcome ? "返回导入" : "返回工作台"}
        </button>
      </Header>
      <main className={batch ? "import-page" : "import-page import-start"}>
        <h1 ref={heading} tabIndex={-1}>导入 Excel</h1>
        <p className="import-subtitle">原件和草稿保存在本机。</p>
        {pending && <Notice>{pending}</Notice>}
        {notice && (
          <Notice error={notice.error}>
            <span>{notice.message}</span>
            {fromWelcome && !notice.error && !!batch?.saved && (
              <button className="primary" disabled={!!pending} onClick={back}>继续导入<Icon name="arrow" size={16}/></button>
            )}
            {!onlyLocal && onAssess && !notice.error && savedBatch && batch?.id===savedBatch && (
              <button disabled={!!pending} onClick={()=>onAssess(savedBatch)}>评估已有资料</button>
            )}
            {notice.refresh && batch && <button onClick={() => resume(batch.id)}>刷新草稿</button>}
          </Notice>
        )}
        <fieldset disabled={!!pending || notice?.refresh}>
          {!batch ? (
            <>
              <div className="import-picker">
                <span><Icon name="table" size={30} /></span>
                <h2>选择已有的投递表</h2>
                <p>支持 .xlsx，单个文件不超过 10 MiB。重复选择相同文件可继续上次的进度。</p>
                <input type="file" id="excel-file" ref={file} hidden accept=".xlsx"
                  onChange={event => {
                    upload(event.currentTarget.files?.[0]);
                    event.currentTarget.value = "";
                  }} />
                <button className="primary" onClick={() => file.current?.click()}>选择 Excel 文件</button>
              </div>
              {!!history.length && (
                <section className="import-history">
                  <h2>最近导入</h2>
                  <ul>
                    {history.map(item => (
                      <li key={item.id}>
                        <div className="row-title">
                          <strong>{item.name}</strong>
                          <small>{item.sheet || "未选择工作表"} · {item.total
                            ? `已保存 ${item.saved} / ${item.total} 行` : "待预览"}
                            {!!item.skipped && ` · 已跳过 ${item.skipped} 行`}</small>
                        </div>
                        <Original item={item} />
                        <button onClick={() => resume(item.id)}>
                          {item.total && item.saved + (item.skipped ?? 0) === item.total ? "查看记录" : "继续核对"}
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </>
          ) : (
            <>
              <div className="import-source">
                <div className="import-workbook">
                  <div className="import-filename">
                    <Icon name="table" size={20} /><strong>{batch.name}</strong>
                  </div>
                  <label>工作表
                    <Picker label="工作表" value={batch.sheet ?? ""} placeholder="搜索工作表"
                      disabled={batch.sheets.length < 2 && !!batch.sheet}
                      onChange={sheet => { if (sheet && sheet !== batch.sheet) preview(sheet); }}
                      options={[
                        ...(!batch.sheet ? [{ value: "", label: "请选择工作表", disabled: true }] : []),
                        ...batch.sheets.map(name => ({ value: name, label: name })),
                      ]} />
                  </label>
                  <Original item={batch} />
                </div>
                {!batch.preview && <p>请选择要预览的工作表。不同工作表的进度会分别保留。</p>}
              </div>
              {!onlyLocal && offer ? (
                <ImportConsent profile={profile} sample={offer.sample} decline={() => setOffer(undefined)}
                  identify={() => load(path(batch.id) + "/identify", "正在请模型识别表头…", {
                    revision: batch.revision, model_revision: profile.revision, token: offer.token,
                  })} />
              ) : batch.preview && (
                <Review key={view} data={batch.preview} saved={batch.saved}
                  apply={preview} save={save} draft={draft(batch)} />
              )}
            </>
          )}
        </fieldset>
      </main>
    </>
  );
}

interface ReviewProps {
  data: Preview;
  saved: number;
  apply: (sheet: string, header: number, mapping?: Mapping) => void;
  save: (numbers: number[]) => void;
  draft: DraftAccess;
}

function Review({ data, saved, apply, save, draft }: ReviewProps) {
  const onlyLocal = useOnlyLocal();
  const [header, setHeader] = useState(String(data.header_row));
  const [mapping, setMapping] = useState(data.mapping);
  const fields = Object.keys(columns) as (keyof Mapping)[];
  const choices: PickerOption[] = data.columns.map(col => ({ value: col.id, label: col.id + " · " + col.label }));
  const mapped = Object.values(mapping).filter(Boolean);
  const duplicates = new Set(mapped).size !== mapped.length;
  const changedHeader = Number(header) !== data.header_row;
  const changed = changedHeader || fields.some(name => mapping[name] !== data.mapping[name]);
  const locked = !!data.locked || saved > 0;
  return (
    <>
      <details className="import-mapping" open={!data.mapping.company}>
        <summary>调整表头和列<span>第 {data.header_row} 行为表头 · 已匹配 {Object.values(data.mapping).filter(Boolean).length} 列</span></summary>
        {locked && <p className="hint">为保留已核对的内容，当前工作表的表头和列已锁定。</p>}
        <fieldset disabled={locked}>
          <form className="import-header" onSubmit={event => {
            event.preventDefault();
            apply(data.sheet, Number(header));
          }}>
            <label>表头行号
              <input type="number" min="1" max="20000" required value={header}
                onChange={event => setHeader(event.target.value)} />
            </label>
            <button>{onlyLocal ? "应用表头行" : "识别表头"}</button>
            <button className="quiet" type="button" disabled={!changed} onClick={() => {
              setHeader(String(data.header_row));
              setMapping(data.mapping);
            }}>撤销修改</button>
          </form>
          <div className="import-fields">
            {fields.map(name => (
              <label key={name}>{columns[name]}
                <Picker label={columns[name]} disabled={locked || changedHeader} value={mapping[name] ?? ""}
                  placeholder="搜索列名或列号"
                  options={[{ value: "", label: name === "company" ? "请选择" : "不导入" }, ...choices]}
                  onChange={value => setMapping({ ...mapping, [name]: value || null })} />
              </label>
            ))}
          </div>
          {!locked && (
            <div className="import-apply">
              <p className="hint">{changedHeader ? "先应用新的表头行，再选择列。" : duplicates
                ? "每个 Excel 列只能使用一次。" : "公司列必选。重新生成预览后，需要重新勾选记录。"}</p>
              <button disabled={changedHeader || !mapping.company || duplicates}
                onClick={() => apply(data.sheet, data.header_row, mapping)}>应用列映射</button>
            </div>
          )}
        </fieldset>
      </details>
      {data.warnings.map((warning, index) => <Notice error key={index}>{warning}</Notice>)}
      {changed && <Notice>当前预览仍使用原设置，请先应用改动。</Notice>}
      <fieldset disabled={changed}>
        <Rows rows={data.rows} skipped={data.skipped} draft={draft} save={save} />
      </fieldset>
    </>
  );
}

const filters = { all: "全部", ready: "可保存", issue: "待核对", saved: "已保存", skipped: "已跳过" };
const pageSize = 25;
const group = (row: Row): keyof typeof filters => row.state === "duplicate" ? "issue" : row.state;

function breakdown(rows: Row[]) {
  const totals = { submitted: 0, planned: 0, unknown: 0, lead: 0, link: 0 };
  for (const row of rows) {
    if (row.decision === "link") totals.link++;
    else if (row.status !== "issue") totals[row.status]++;
  }
  return (Object.keys(totals) as (keyof typeof totals)[])
    .filter(name => totals[name])
    .map(name => `${name === "link" ? "关联已有" : statuses[name]} ${totals[name]}`).join(" · ");
}

interface RowsProps {
  rows: (Row & { recovered?: boolean })[];
  skipped: number;
  save: ReviewProps["save"];
  draft: DraftAccess;
}

const isRecovered = (row: RowsProps["rows"][number]) =>
  row.recovered && row.state !== "saved" && row.state !== "skipped";

function Rows({ rows, skipped, save, draft }: RowsProps) {
  const onlyLocal = useOnlyLocal();
  const [editor, setEditor] = useState<{ row: Row; mode: EditMode }>();
  const [recent, setRecent] = useState<number>();
  const [selected, setSelected] = useState(new Set<number>());
  const [filter, setFilter] = useState<keyof typeof filters | "recovered">("all");
  const [page, setPage] = useState(0);
  const section = useRef<HTMLElement>(null);
  const all = useRef<HTMLInputElement>(null);
  const recovered = rows.filter(isRecovered);
  const onlyRecovered = filter === "recovered";
  const ready = (onlyRecovered ? recovered : rows).filter(row => row.state === "ready");
  const chosen = ready.filter(row => selected.has(row.number));
  const visible = onlyRecovered ? recovered : filter === "all" ? rows : rows.filter(row => group(row) === filter);
  const pages = Math.ceil(visible.length / pageSize);
  const checked = chosen.length > 0 && chosen.length === ready.length;
  const canSelect = onlyRecovered || filter === "all" || filter === "ready";

  useEffect(() => {
    if (all.current) all.current.indeterminate = chosen.length > 0 && !checked;
  }, [chosen.length, checked, canSelect]);

  function turn(index: number) {
    setPage(index);
    section.current?.scrollIntoView();
  }

  function toggle(number: number) {
    const next = new Set(selected);
    if (next.has(number)) next.delete(number);
    else next.add(number);
    setSelected(next);
  }

  function updated(number: number, nextRows: Row[]) {
    setEditor(undefined);
    setRecent(number);
    const matches = (row: Row) => onlyRecovered ? isRecovered(row) : group(row) === filter;
    const keepFilter = nextRows.some(row => row.number === number && matches(row));
    const nextVisible = keepFilter ? nextRows.filter(matches) : nextRows;
    if (!keepFilter) setFilter("all");
    setPage(Math.max(0, Math.floor(nextVisible.findIndex(row => row.number === number) / pageSize)));
    setSelected(new Set(nextRows.filter(row =>
      row.number !== number && row.state === "ready" && selected.has(row.number)).map(row => row.number)));
    requestAnimationFrame(() => {
      const changed = document.getElementById("import-row-" + number);
      changed?.focus({ preventScroll: true });
      changed?.scrollIntoView({ block: "nearest" });
    });
  }

  return (
    <section className="import-preview" ref={section}>
      <div className="import-counts">
        <h2>导入预览</h2>
        <p>读取 {rows.length} 行，自动排除 {skipped} 行</p>
      </div>
      {rows.some(row => row.state !== "saved" && row.state !== "skipped") && (
        <p className="import-explain">{onlyLocal ? "点「编辑」可直接修改。" : "点「编辑」可用一句话更正。"}勾选并保存后，记录才会加入工作台。</p>
      )}
      <div className="import-filters">
        {(Object.keys(filters) as (keyof typeof filters)[]).map(name => (
          <button key={name} aria-pressed={filter === name} onClick={() => {
            if (onlyRecovered) setSelected(new Set());
            setFilter(name);
            setPage(0);
          }}>
            {filters[name]} <span>{name === "all" ? rows.length : rows.filter(row => group(row) === name).length}</span>
          </button>
        ))}
        {recovered.length > 0 && (
          <button aria-pressed={onlyRecovered} onClick={() => {
            if (!onlyRecovered) setSelected(new Set());
            setFilter("recovered");
            setPage(0);
          }}>
            重新找回 <span>{recovered.length}</span>
          </button>
        )}
      </div>
      {onlyRecovered && <p className="import-breakdown">仅显示旧版漏掉的行。全选和保存只会处理这里的记录。</p>}
      {filter === "issue" && <p className="import-breakdown">请补齐缺失的信息，或核对疑似重复的记录。其他行可先保存。</p>}
      {filter === "skipped" && <p className="import-breakdown">这些行不会进入工作台，可以随时恢复。</p>}
      {canSelect && ready.length > 0 && (
        <>
          <p className="import-breakdown">{breakdown(ready)}。只有已投计入投递数。</p>
          <label className="import-all">
            <input type="checkbox" ref={all} aria-label="全选可保存项" checked={checked}
              onChange={() => setSelected(checked ? new Set() : new Set(ready.map(row => row.number)))} />
            全选可保存项（共 {ready.length} 行{visible.length > pageSize ? "，含其他页" : ""}）
          </label>
        </>
      )}
      {ready.length > 0 && (
        <div className="import-confirm">
          <div aria-live="polite">
            <strong>已选 {chosen.length} 行</strong>
            <p className="hint">{chosen.length ? breakdown(chosen) : "未保存的行可下次继续，离开后需重新勾选。"}</p>
          </div>
          {!canSelect ? (
            <button onClick={() => { setFilter("ready"); turn(0); }}>查看可保存项</button>
          ) : (
            <button className="primary" disabled={!chosen.length} onClick={() => save(chosen.map(row => row.number))}>
              <Icon name="check" size={16} />保存所选
            </button>
          )}
        </div>
      )}
      {visible.length > 0 ? (
        <table aria-label="Excel 导入预览">
          <thead>
            <tr>
              <th>原行号</th><th>公司与岗位</th><th>进度</th><th>投递日期</th><th>处理结果</th>
            </tr>
          </thead>
          <tbody>
            {visible.slice(page * pageSize, (page + 1) * pageSize).map(row => (
              <tr key={row.number} id={"import-row-" + row.number} tabIndex={-1}
                className={row.state === "ready" && selected.has(row.number) ? "import-checked" : ""}>
                <td>
                  <label>
                    <input type="checkbox" aria-label={`选择第 ${row.number} 行`} disabled={row.state !== "ready"}
                      checked={row.state === "ready" && selected.has(row.number)} onChange={() => toggle(row.number)} />
                    第 {row.number} 行
                  </label>
                </td>
                <td>
                  <strong>{row.company || "缺少公司"}</strong>
                  {row.title && <span> · {row.title}</span>}
                  <JobLink url={row.url} />
                  {row.original ? (
                    <details className="draft-original">
                      <summary>{row.edited ? "已更正 · 查看原值" : "查看原值"}</summary>
                      <p>{row.original.company || "缺少公司"} · {row.original.title || "未填写岗位"}
                        {" · "}{statuses[row.original.status]}
                        {row.original.applied_on && ` · ${row.original.applied_on}`}</p>
                      {row.original.url && <p>{row.original.url}</p>}
                    </details>
                  ) : row.edited && <small>已更正</small>}
                </td>
                <td>
                  {statuses[row.status]}
                  {row.raw_status && row.raw_status !== statuses[row.status] && <small>原表写作「{row.raw_status}」</small>}
                </td>
                <td><span className="import-date">投递日期 </span>{row.applied_on || "—"}</td>
                <td>
                  <span className={"badge import-" + group(row)}>{resolution(row)}</span>
                  {row.reason && <small>{row.reason}</small>}
                  {recent === row.number && <small role="status">草稿已更新</small>}
                  {row.state !== "saved" && (
                    <div className="import-row-actions">
                      {row.state !== "skipped" && (
                        <button aria-label={`编辑第 ${row.number} 行`} onClick={() => setEditor({ row, mode: "edit" })}>
                          <Icon name="edit" size={14} />编辑
                        </button>
                      )}
                      {(row.state === "duplicate" || row.decision) && (
                        <button aria-label={`${row.state === "skipped" ? "恢复" : "核对"}第 ${row.number} 行`}
                          onClick={() => setEditor({ row, mode: "compare" })}>
                          {row.state === "skipped" ? "恢复" : row.state === "duplicate" ? "核对重复" : "更改选择"}
                        </button>
                      )}
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="empty">{rows.length ? "此分类下没有记录。" : "没有读到记录，请检查工作表和表头设置。"}</p>}
      {pages > 1 && (
        <div className="import-pagination">
          <button disabled={!page} onClick={() => turn(page - 1)}>上一页</button>
          <span>{page + 1} / {pages}</span>
          <button disabled={page + 1 === pages} onClick={() => turn(page + 1)}>下一页</button>
        </div>
      )}
      {editor && (
        <DraftDialog row={editor.row} initialMode={editor.mode} draft={draft}
          peer={rows.find(row => row.number === editor.row.peer_number)}
          cancel={() => setEditor(undefined)} updated={updated} />
      )}
    </section>
  );
}

function resolution(row: Row) {
  if (row.state === "duplicate") return "疑似重复";
  if (row.decision === "link") return row.state === "saved" ? "已关联" : "待关联";
  if (row.decision === "new" && row.state === "ready") return "作为新记录";
  return filters[group(row)];
}
