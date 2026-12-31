import { useRef, useState } from "react";
import { api, errorMessage, type Job } from "./api";
import { Icon, Notice } from "./ui";

interface ExportJobsProps {
  total: number;
  count: number;
  query: string;
  status: Job["status"] | "all";
  disabled: boolean;
  onExport: (message: string) => void;
}

function download(file: Blob, filename: string) {
  const link = document.createElement("a");
  link.download = filename;
  link.href = URL.createObjectURL(file);
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
    // 让浏览器先接管下载，再释放临时地址。
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30_000);
  }
}

export function ExportJobs({ total, count, query, status, disabled, onExport }: ExportJobsProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const active = useRef<AbortController | null>(null);
  const [filtered, setFiltered] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const hasFilter = status !== "all" || !!query.trim();
  const canFilter = hasFilter && count > 0;

  function close() {
    active.current?.abort();
    dialog.current?.close();
    setFiltered(false);
    setError("");
  }

  async function save() {
    if (disabled || active.current || (filtered && !canFilter)) return;
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    setError("");
    try {
      const result = await api.exportExcel(
        filtered ? { scope: "filtered", query, status } : { scope: "all" },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      download(result.file, result.filename);
      const warning = result.importLimit ? "文件超出直接导入的限制，重新导入前请先拆分。" : "";
      onExport(`已开始下载，包含 ${result.count} 个岗位。${warning}`);
      close();
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorMessage(cause, "下载失败，请检查本机服务后重试。"));
    } finally {
      active.current = null;
      setPending(false);
    }
  }

  return <>
    <button type="button" className="job-export" disabled={disabled} aria-haspopup="dialog"
      onClick={() => dialog.current?.showModal()}>
      <Icon name="download" size={16} />导出 Excel
    </button>
    <dialog className="job-export-dialog" ref={dialog} aria-labelledby="export-title"
      aria-describedby="export-description" onCancel={close}>
      <h2 id="export-title">导出投递记录</h2>
      <p id="export-description">以工作台最新保存的记录为准，保留岗位链接。公司线索和导入草稿不包含在内。</p>
      <form onSubmit={event => { event.preventDefault(); void save(); }}>
        <fieldset disabled={pending}>
          <legend>导出范围</legend>
          <label>
            <input type="radio" name="scope" aria-label="全部已保存岗位" aria-describedby="export-total"
              checked={!filtered} onChange={() => setFiltered(false)} />
            全部已保存岗位<span id="export-total">{total} 个岗位</span>
          </label>
          <label>
            <input type="radio" name="scope" aria-label="当前筛选结果" aria-describedby="export-count" disabled={!canFilter}
              checked={filtered} onChange={() => setFiltered(true)} />
            当前筛选结果<span id="export-count">{hasFilter ? count + " 个岗位" : "未筛选"}</span>
          </label>
        </fieldset>
        <p className="hint">{!hasFilter ? "搜索公司或岗位，或按投递进度筛选后，可只导出匹配的岗位。"
          : !count ? "当前筛选没有匹配的岗位。" : "所选范围包含所有分页，按投递日期从新到旧排列。"}</p>
        {error && <Notice error>{error}</Notice>}
        <div className="actions">
          <button type="button" onClick={close}>取消</button>
          <button className="primary" disabled={pending}>{pending ? "正在生成…" : "确认下载"}</button>
        </div>
      </form>
    </dialog>
  </>;
}
