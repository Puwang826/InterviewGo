import { createContext, useContext, useId, useState } from "react";
import { api, errorMessage, parseAddress, type AccessChoice, type AgentMode, type Settings } from "./api";
import { Companion, Header, Icon, Notice } from "./ui";
import { FeedbackLinks } from "./Feedback";
import "./AgentMode.css";

type Access = {
  settings: Settings;
  update: (settings:Settings)=>void;
  openSettings: (intent?:AccessChoice)=>void;
};
export const AgentSettings = createContext<Access | undefined>(undefined);
export const useAgentSettings = () => useContext(AgentSettings);
export const useAgentMode = () => useAgentSettings()?.settings.agent_mode ?? "custom";
export function useOnlyLocal() {
  const settings = useAgentSettings()?.settings;
  return settings?.agent_mode === "local" && !parseAddress(settings.profile?.base_url ?? "")?.local;
}

const choices = [
  ["auto","spark","自动协助","回答时按需查阅求职资料，并在后台整理新的书桌对话。"],
  ["ask","chat","用时问我","发送前由你决定这次能用哪些资料，平时不在后台整理。"],
  ["local","lock","仅在本机","禁止发送到云端。无需密钥，也能管理资料、投递和日程。"],
] as const;

function Choices({value, onPick, disabled}:{
  value:AgentMode; onPick:(mode:AccessChoice)=>void; disabled:boolean;
}) {
  const group = useId();
  return <fieldset className="access-choices" aria-label="助手权限" disabled={disabled}>
    {choices.map(([key,icon,title,description])=>
      <label key={key}>
        <Icon name={icon} size={20}/>
        <span><strong>{title}</strong>{key==="ask" && <em>推荐</em>}<small>{description}</small></span>
        <input type="radio" name={group} aria-label={title} checked={key===value} onChange={()=>onPick(key)}/>
      </label>)}
  </fieldset>;
}

export function AutoTerms({model,host}:{model:string;host?:string}) {
  return <div className="access-terms">
    <p>允许把相关日程、投递和岗位描述、备面进度、记忆发给 <b>{model} · {host}</b>。
      书桌每次提问最多调用 3 次，后台整理每天最多 2 次，可能计费。</p>
    <details><summary>查看授权详情</summary>
      <p>仅整理开启后在书桌新发的消息，可使用原话、摘录和归纳。每次回答调用最多输出 1,024 tokens，后台每次最多 4,096 tokens。重启后仍生效，可在「助手权限与记忆」更改。</p>
    </details>
  </div>;
}

export function FirstAccess({initial, next, busy}:{
  initial:AccessChoice; next:(choice:AccessChoice)=>void; busy:boolean;
}) {
  const [mode, setMode] = useState(initial);
  return <div className="welcome">
    <Header><FeedbackLinks /></Header>
    <main className="welcome-main access-intro">
      <div className="intro-title">
        <h1>希望我怎样使用你的资料？</h1>
        <Companion className="intro-companion" size={62}/>
      </div>
      <Choices value={mode} onPick={setMode} disabled={busy}/>
      <div className="access-footer">
        <button type="button" className="primary" disabled={busy} onClick={()=>next(mode)}>
          {mode==="local"?"仅在本机使用":"选择模型"}<Icon name="arrow" size={16}/>
        </button>
      </div>
    </main>
  </div>;
}

export function ModePanel({busy, saving, changed}:{
  busy:boolean; saving:(waiting:boolean)=>void; changed:()=>void;
}) {
  const access = useAgentSettings();
  const current = useAgentMode();
  const [choice, setChoice] = useState<AgentMode>(current);
  const [error, setError] = useState("");
  if (!access || !access.settings.agent_mode) return null;
  const {settings, update, openSettings} = access;
  const profile = settings.profile;
  const target = parseAddress(profile?.base_url ?? "");
  const needsModel = choice!=="local" && !target?.local && !profile?.has_key;
  async function apply(mode:AccessChoice) {
    if (busy) return;
    if (needsModel) {openSettings(mode);return;}
    saving(true);
    setError("");
    try {
      update(await api.permissions(settings,mode));
      changed();
    } catch (cause) {
      setError(errorMessage(cause,"权限变更尚未确认，请重新查看。"));
    } finally { saving(false); }
  }
  return <section className="daily-section access-panel">
    <div className="daily-row"><h3>助手权限</h3>
      <span>当前 · {choices.find(([key])=>key===current)?.[2] ?? "自定义"}</span>
    </div>
    <Choices value={choice} onPick={value=>{setChoice(value);setError("");}} disabled={busy}/>
    {choice!==current && choice!=="custom" && <>
      {choice==="auto" && profile && !needsModel && <AutoTerms model={profile.model} host={target?.host}/>}
      {choice!=="auto" && current!=="local" && <p>将停止自动整理并撤回长期查阅权限，已保存的记忆会保留。</p>}
      {error&&<Notice error>{error}</Notice>}
      <div className="access-footer">
        <button className="quiet" disabled={busy} onClick={()=>{setChoice(current);setError("");}}>取消</button>
        <button className="primary" disabled={busy} onClick={()=>void apply(choice)}>
          {needsModel?"配置模型":choice==="auto"?"授权并开启":"保存权限"}
        </button>
      </div>
    </>}
  </section>;
}
