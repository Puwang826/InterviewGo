import { useState, type FormEvent } from "react";
import { errorMessage } from "./api";
import { saveEntry, splitTags, webTitle } from "./Library";
import { emptyEntry, type Entry } from "./libraryApi";
import { Notice } from "./ui";

type Props = {
  saved: (entry: Entry) => void;
  cancel: () => void;
  disabled: boolean;
  onBusy: (busy: boolean) => void;
};

export function WelcomeLink({ saved, cancel, disabled, onBusy }: Props) {
  const [entry, setEntry] = useState(() => emptyEntry("web"));
  const [tags, setTags] = useState("");
  const [includeText, setIncludeText] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const name = webTitle(entry.url);
  const canSave = !saving && !disabled && !!name && (!includeText || !!entry.body.trim());

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSave) return;
    setSaving(true);
    onBusy(true);
    try {
      const result = await saveEntry({
        ...entry, url: entry.url?.trim() ?? null,
        title: entry.title.trim() || name, tags: splitTags(tags),
      }, includeText);
      saved(result);
    } catch (cause) {
      setError(errorMessage(cause, "未收到保存结果，请先去资料库核对。"));
    } finally {
      setSaving(false);
      onBusy(false);
    }
  }

  return <form className="welcome-link" onSubmit={submit} onChange={() => setError("")}>
    <fieldset disabled={disabled || saving}>
      <label className="field">网页链接
        <input autoFocus required type="url" maxLength={4096} placeholder="https://" value={entry.url ?? ""}
          onChange={e => setEntry({ ...entry, url: e.target.value })} />
      </label>
      {!!entry.url && !name && <p role="alert">请检查网页地址，需以 http 或 https 开头。</p>}
      <label className="field">标题（选填）
        <input maxLength={255} placeholder={name} value={entry.title}
          onChange={e => setEntry({ ...entry, title: e.target.value })} />
      </label>
      <label className="field">标签（选填）
        <input maxLength={620} placeholder="多个标签用逗号分隔" value={tags} onChange={e => setTags(e.target.value)} />
      </label>
      <label className="panel-check">
        <input type="checkbox" checked={includeText} onChange={e => setIncludeText(e.target.checked)} />
        同时保存粘贴的摘录
      </label>
      {includeText && <label className="field">网页摘录
        <textarea rows={3} maxLength={48000} value={entry.body}
          onChange={e => setEntry({ ...entry, body: e.target.value })} />
      </label>}
      {error && <Notice error>{error}</Notice>}
      <div className="welcome-link-actions">
        <button type="button" className="quiet" onClick={cancel}>返回</button>
        <button type="submit" className="primary" disabled={!canSave}>{saving ? "正在保存…" : "保存链接"}</button>
      </div>
    </fieldset>
  </form>;
}
