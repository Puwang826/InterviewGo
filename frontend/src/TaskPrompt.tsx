import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useAgentMode, useAgentSettings, useOnlyLocal } from "./AgentMode";
import { errorMessage, request } from "./api";
import { Icon, Notice } from "./ui";
import { FeedbackLinks } from "./Feedback";
import "./TaskPrompt.css";

type Preview = {
  request_id: string; token: string; payload: object;
  characters: number; model: string; host: string; max_tokens: number; timeout_seconds?: number;
};
type Receipt = { input_tokens: number | null; output_tokens: number | null; request_id: string };
type Props<T> = {
  mode: string; payload: object; label: string; disabled?: boolean;
  onResult: (result: T, receipt: Receipt) => void;
  onChatBusy?: (sending: boolean) => void;
  chatScope?: string;
};
function Scope({ value, title, usage }: { value: unknown; title?: string; usage?: string }) {
  if (!value || typeof value !== "object") return null;
  const texts: string[] = [];
  function collect(data: object) {
    for (const [key, item] of Object.entries(data)) {
      if (item && typeof item === "object") collect(item);
      else if (typeof item === "string" && !["ref","kind","role","source","speaker","entry"].includes(key)) texts.push(item);
    }
  }
  collect(value);
  return <details><summary>{title ?? "查看发送的文字及具体范围"}</summary>
    {usage && <p>{usage}</p>}
    <div className="task-range">{texts.map((s, i) => <p key={i}>{s}</p>)}
      <details><summary>完整数据</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>
    </div>
  </details>;
}

export function TaskPrompt<T>(props: Props<T>) {
  const mode = useAgentMode();
  const settings = useAgentSettings();
  if (useOnlyLocal()) {
    return !props.disabled && settings
      ? <button type="button" className="quiet" onClick={() => settings.openSettings()}>设置本机模型</button>
      : null;
  }
  return <Approval {...props} key={JSON.stringify([mode,props.mode,props.payload])} />;
}

function UsageCheck({id}: {id:string}) {
  const [status, setStatus] = useState("");
  const [reading, setReading] = useState(false);
  async function read() {
    setReading(true);
    try {
      const row = await request<{id:string; state:string; input_tokens:number|null; output_tokens:number|null}>(
        "/tasks/receipt/" + encodeURIComponent(id));
      if (row.id !== id) throw new Error();
      const state = row.state === "delivered" ? "已处理，请先核对记录。" :
        row.state === "not_applied" ? "未采用结果。" : "还不能确认结果。";
      setStatus(state + (row.input_tokens == null && row.output_tokens == null ? "请在平台核对用量。" :
        `输入 ${row.input_tokens ?? "未知"}、输出 ${row.output_tokens ?? "未知"} tokens。`));
    } catch {
      setStatus("暂时无法核对回执，请先查看平台用量。");
    } finally { setReading(false); }
  }
  return <><button type="button" className="quiet" disabled={reading} onClick={read}>核对本次用量</button>
    {status && <span role="status">{status}</span>}</>;
}

function Approval<T>({mode, payload, label, onResult, disabled, onChatBusy, chatScope}: Props<T>) {
  const intake = mode==="assessment" && !!chatScope;
  const chat = (mode==="review_discuss" || intake) && !!onChatBusy;
  const [preview, show] = useState<Preview>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [usage, setUsage] = useState("");
  const [stopping, setStopping] = useState(false);
  const [receipt, setReceipt] = useState<string>();
  const lock = useRef(false);
  const live = useRef(false);
  const checking = useRef<symbol | undefined>(undefined);
  const held = useRef<string | undefined>(undefined);
  const flight = useRef<Preview | undefined>(undefined);
  const delayed = useRef<(Receipt & {result:T}) | undefined>(undefined);
  function revoke(token: string) {
    return request<{cancelled:boolean}>("/tasks/cancel/" + token, "POST").then(r=>r.cancelled===true,()=>false);
  }
  function cancel() {
    const token = held.current;
    held.current = undefined;
    if (token) {
      show(undefined);
      void revoke(token);
    }
  }
  useLayoutEffect(() => {
    live.current = true;
    // 只有同一份输入对应的组件能在返回后取得结果。换过材料时按 key 隔离。
    const completed = delayed.current;
    delayed.current = undefined;
    if (completed) onResult(completed.result, completed);
    return () => {
      live.current = false;
      // Activity 保留表单和组件状态。离开时只撤销未发送的确认，不解锁在途调用。
      cancel();
      if (checking.current) {
        checking.current = undefined;
        lock.current = false;
        setBusy(false);
      }
    };
  }, []);
  // 在复盘与首次对话停笔后只核对本机范围。换过材料时旧预览随 key 一起撤回。
  useEffect(() => {
    if (!chat || disabled || error) return;
    const timer=window.setTimeout(()=>void perform(true),intake?600:300);
    return ()=>window.clearTimeout(timer);
  }, [chat, disabled]);
  function unlock() {
    setBusy(false);
    lock.current = false;
    if (preview) onChatBusy?.(false);
  }
  async function stop() {
    if (!preview || flight.current !== preview) return;
    // 先让这次的迟到回包失效，再等服务端确认是否赶在结果生效前撤回。
    flight.current = undefined;
    setStopping(true);
    const confirmed = await revoke(preview.token);
    setStopping(false);
    show(undefined);
    setReceipt(preview.request_id);
    setError(confirmed ? "已撤回本次授权，已发送的请求仍可能计费。" : "未确认撤回，请先核对本机记录和用量。");
    unlock();
  }
  async function perform(previewOnly=false) {
    if (disabled || lock.current) return;
    if (previewOnly && preview) return;
    if (preview && held.current !== preview.token) return;
    if (preview) onChatBusy?.(true);
    const check = preview ? undefined : Symbol();
    checking.current = check;
    lock.current = true; setBusy(true); setUsage(""); setError(""); setReceipt(undefined);
    try {
      if (!preview) {
        const proposal = await request<Preview>("/tasks/preview", "POST", {mode,payload});
        if (checking.current !== check) { void revoke(proposal.token); return; }
        held.current = proposal.token;
        show(proposal);
      } else {
        held.current = undefined;
        flight.current = preview;
        const result = await request<Receipt & {result:T}>("/tasks/run","POST", {
          mode,payload,confirm:true,request_id:preview.request_id,token:preview.token,
        });
        if (flight.current !== preview) return;
        if (result.request_id !== preview.request_id) throw new Error();
        show(undefined);
        setUsage(result.input_tokens == null || result.output_tokens == null
          ? "已完成一次请求，具体用量请查看平台。" :
          "本次输入 " + result.input_tokens + "、输出 " + result.output_tokens + " tokens。");
        if (live.current) onResult(result.result, result);
        else delayed.current = result;
      }
    } catch (cause) {
      if (preview ? flight.current !== preview : checking.current !== check) return;
      show(undefined);
      setReceipt(preview?.request_id);
      setError(errorMessage(cause, preview ? "没有收到结果，可能已计费。请先核对，不会自动重发。" : "无法核对范围，未发送。"));
    } finally {
      if (preview ? flight.current === preview : checking.current === check) {
        checking.current = undefined;
        flight.current = undefined;
        unlock();
      }
    }
  }
  const wait = preview?.timeout_seconds ? `，最长 ${preview.timeout_seconds} 秒` : "";
  const stopButton = <button type="button" disabled={stopping} onClick={stop}>
    {stopping ? "正在撤回…" : "撤回本次授权"}
  </button>;
  const notice = error && <Notice error>{error}
    {receipt && <UsageCheck id={receipt}/>}
    {chat && <button type="button" className="quiet" disabled={busy} onClick={()=>void perform(true)}>重新核对</button>}
    <FeedbackLinks agent />
  </Notice>;
  if (intake) return <div className="intake-send">
    <div>
      {preview && <Scope title="查看发送范围"
        usage={preview.model+" · "+preview.host+" · 调用 1 次，可能计费 · 含任务说明约 "+preview.characters.toLocaleString()+" 字符，最多输出 "+preview.max_tokens.toLocaleString()+" tokens"+wait}
        value={preview.payload}/>}
      {busy && preview && <div role="status">{stopButton}</div>}
    </div>
    <button type="button" className="primary" disabled={busy || disabled || !preview}
      onClick={()=>{if (preview) void perform();}}>
      {busy && preview ? "正在分析…" : label}<Icon name="send" size={16}/>
    </button>
    {notice}
  </div>;
  if (chat) return <div className="iv-approval">
    <button type="button" className="primary" disabled={busy || disabled || !preview}
      onClick={()=>{ if (preview) void perform(); }}>
      {busy && preview ? "等待回复…" : label}<Icon name="send" size={16}/>
    </button>
    <div className="iv-charge">
      {preview ? <>
        <Scope title={(chatScope || "查看发送内容") + (preview.max_tokens>4096 ? ` · 最多输出 ${preview.max_tokens} tokens，可能计费` : "")}
          usage={preview.host + " / " + preview.model + " · 调用 1 次，可能计费 · 约 " + preview.characters + " 字符，最多输出 " + preview.max_tokens + " tokens" + wait}
          value={preview.payload}/>
        {busy && <div role="status">等候回复{wait} {stopButton}</div>}
      </> : <>
        {chatScope}{!disabled && !error && <span role="status"> · 正在本机核对…</span>}
      </>}
    </div>
    {notice}
  </div>;
  return <div className="task-prompt">
    {preview ? <div className="task-confirm">
      <strong>{label} · 确认发送范围</strong>
      <p>发送至 {preview.host} 的 {preview.model}。仅调用 1 次，含任务说明约 {preview.characters} 字符，最多输出 {preview.max_tokens} tokens{wait}，可能计费。</p>
      <Scope value={preview.payload}/>
      <div className="actions">
        {busy ? stopButton : <button type="button" onClick={cancel}>取消</button>}
        <button type="button" className="primary" disabled={busy || disabled} onClick={()=>void perform()}>{busy ? "正在处理，请勿重复发送…" : "同意并继续"}</button>
      </div>
    </div> : <button type="button" disabled={busy || disabled} onClick={()=>void perform()}>{busy ? "正在核对…" : label}</button>}
    {notice}{usage && <small role="status">{usage}</small>}
  </div>;
}
