import { useEffect, useRef, useState } from "react";
import { errorMessage, request } from "./api";
import type { Project } from "./prepApi";
import "./AutoLearning.css";

type State = {
  enabled: boolean; running: "organize" | "reflect" | null;
  token: string; host: string; model: string; max_tokens: number;
  max_calls: number; used: number; expires_at: string | null;
  message: string; operation_id: string | null;
};

type Props = { project: Project; questionId: string; onReload?: () => void };

export function AutoLearning({ project, questionId, onReload }: Props) {
  const path = "/prep/" + encodeURIComponent(project.id) + "/learning/automatic/" + encodeURIComponent(questionId);
  const panel = useRef<HTMLDetailsElement>(null);
  const saving = useRef(false);
  const [visible, setVisible] = useState(false);
  const [state, setState] = useState<State>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [attempt, refresh] = useState(0);
  const [minutes, setMinutes] = useState("60");
  const [calls, setCalls] = useState("2");

  useEffect(() => {
    let inView = false;
    const check = () => setVisible(inView && !document.hidden);
    const observer = new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      check();
    });
    observer.observe(panel.current!);
    document.addEventListener("visibilitychange", check);
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", check);
    };
  }, []);

  // 状态轮询只读，离开本题或切换工具即停止。写入没有回执时，由本人先重新核对。
  useEffect(() => {
    if (!visible || busy || error) return;
    const controller = new AbortController();
    let timer: number | undefined;
    async function read() {
      try {
        const latest = await request<State>(path, "GET", undefined, controller.signal);
        if (controller.signal.aborted || saving.current) return;
        setState(latest);
        if (latest.enabled || latest.running) timer = window.setTimeout(read, latest.running ? 3000 : 15000);
      } catch (cause) {
        if (!controller.signal.aborted && !saving.current) setError(errorMessage(cause, "暂时无法读取自动整理状态。"));
      }
    }
    void read();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [path, project.revision, visible, busy, attempt, error]);

  const valid = Number.isInteger(+minutes) && +minutes >= 30 && +minutes <= 240
    && Number.isInteger(+calls) && +calls >= 1 && +calls <= 12;
  async function change(stop: boolean) {
    if (saving.current || !state || error || (!stop && !valid)) return;
    saving.current = true;
    setBusy(true);
    try {
      const body = stop ? {token:state.token}
        : {token:state.token, revision:project.revision, minutes:+minutes, max_calls:+calls, confirm:true};
      setState(await request<State>(stop ? path + "/stop" : path, "POST", body));
    } catch (cause) {
      setError(errorMessage(cause, "未收到设置结果，请先核对当前授权。"));
    } finally {
      saving.current = false;
      setBusy(false);
    }
  }

  const status = error ? "待核对" : !state ? "" : state.running === "organize" ? "正在整理发言"
    : state.running === "reflect" ? "正在归纳经验" : state.enabled ? "已开启" : "已关闭";
  return <details ref={panel} className="auto-learning" onToggle={e => {
    if (e.currentTarget.open) refresh(n => n + 1);
  }}>
    <summary>自动整理本题{status && <span> · {status}</span>}</summary>
    {error ? <p role="alert">{error} <button type="button" className="quiet"
      onClick={() => { setState(undefined); setError(""); }}>核对当前状态</button>
      {onReload && <button type="button" className="quiet" onClick={onReload}>重新读取条目</button>}</p>
      : !state ? <p role="status">正在读取…</p> : <div className="auto-learning-body">
        <p>仅向 <strong>{state.model} · {state.host}</strong> 发送本题已有和后续的本人发言、试答、有效片段及归纳，更新本题经验。</p>
        {state.enabled || state.running ? <>
          <div className="auto-learning-controls">
            <span>已用 {state.used} / {state.max_calls} 次{state.enabled && state.expires_at &&
              <> · 至 {new Date(state.expires_at).toLocaleString("zh-CN", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"})}</>}</span>
            {state.enabled && <button type="button" disabled={busy} onClick={() => change(true)}>
              {busy ? "正在关闭…" : "关闭自动整理"}
            </button>}
          </div>
          <p className="hint">关闭后不再发起新请求，已发送的请求仍可能计费。</p>
        </> : <>
          <p className="hint">待整理发言满 15 条、达到 24,000 字或空闲 15 分钟时整理。全部整理后，有新片段再归纳。每批整理、归纳各最多调用一次。</p>
          <div className="auto-learning-controls">
            <label>授权时长（分钟）
              <input type="number" min={30} max={240} step={1} value={minutes} disabled={busy}
                onChange={e => setMinutes(e.target.value)}/>
            </label>
            <label>最多调用（次）
              <input type="number" min={1} max={12} step={1} value={calls} disabled={busy}
                onChange={e => setCalls(e.target.value)}/>
            </label>
          </div>
          {!valid && <p className="prep-warning">请输入整数，时长 30–240 分钟，次数 1–12 次。</p>}
          <p className="hint">仅本次服务有效，重启或更换配置后停止。后台调用可能另行计费，每次最多输出 {state.max_tokens} tokens。可随时关闭，已发出的请求仍可能计费。</p>
          <button type="button" className="primary" disabled={!valid || busy || !state.model || !state.host}
            onClick={() => change(false)}>{busy ? "正在开启…" : "授权并开启自动整理"}</button>
        </>}
        {state.message && <p role="status">{state.message}</p>}
        {state.operation_id && !state.running && <p className="hint">
          {onReload ? <button className="quiet" type="button" onClick={onReload}>重新读取条目</button> : "重新打开本题"}
          查看最新经验和用量。
        </p>}
      </div>}
  </details>;
}
