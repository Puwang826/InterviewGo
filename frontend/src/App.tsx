import { useEffect, useState } from "react";
import { api, errorMessage, parseAddress, type Settings, type Profile, type AccessChoice } from "./api";
import { AgentSettings, FirstAccess } from "./AgentMode";
import { FeedbackProvider } from "./Feedback";
import { Header, Notice } from "./ui";
import { Setup } from "./Setup";
import { Workspace } from "./Workspace";
import "./styles.css";

export default function App() {
  return <FeedbackProvider><Workbench /></FeedbackProvider>;
}

function Workbench() {
  const [settings, setSettings] = useState<Settings>();
  const [editing, setEditing] = useState(false);
  const [welcome, setWelcome] = useState(false);
  const [error, setError] = useState("");
  const [choice, choose] = useState<AccessChoice>("ask");
  const [intent, setIntent] = useState<AccessChoice>();
  const [saving, setSaving] = useState(false);
  const [accessError, fail] = useState("");

  async function load() {
    setError("");
    try {
      setSettings(await api.settings());
    } catch (cause) {
      setError(errorMessage(cause, "无法读取配置，请确认本机服务已启动。"));
    }
  }

  useEffect(() => { void load(); }, []);

  if (!settings) return (
    <>
      <Header />
      <main className="loading">
        {error ? <Notice error>{error}<button onClick={load}>重新读取</button></Notice> : "正在打开工作台…"}
      </main>
    </>
  );

  const local = settings.agent_mode==="local";
  const ready = !!settings.profile || local;
  const first = !ready && settings.agent_mode!==undefined;
  // 纯本机工作区没有模型。给旧的手动工具提供只读显示值，不创建或保存模型配置。
  const manual:Profile = {id:0, name:"仅在本机", provider:"", model:"", base_url:"",
    revision:settings.model_revision??0, has_key:false, persistent:false};
  const profile = local && !parseAddress(settings.profile?.base_url??"")?.local
    ? manual : settings.profile;
  function openSettings(mode?:AccessChoice) {
    fail("");
    setIntent(mode);
    setEditing(true);
    window.scrollTo(0,0);
  }
  async function enter(value:Settings, mode?:AccessChoice) {
    if(saving) return;
    setSaving(true);
    try {
      const saved = mode ? await api.permissions(value,mode) : value;
      setSettings(saved);
      if(!ready) setWelcome(true);
      setEditing(false);
      setIntent(undefined);
      window.scrollTo(0,0);
    } catch(cause) {
      // 保存过模型后不重复提交密钥，也不假定第二步已获授权。
      fail(errorMessage(cause,"未收到权限保存结果，请重新读取。"));
    } finally { setSaving(false); }
  }
  return (
    <AgentSettings.Provider value={{settings,update:setSettings,openSettings}}>
      {accessError ? <div className="loading"><Notice error>{accessError}
        <button onClick={()=>location.reload()}>重新读取设置</button></Notice></div>
        : first && !editing ? <FirstAccess initial={choice} busy={saving} next={mode=>{
          choose(mode);
          if(mode==="local") void enter(settings,mode);
          else openSettings(mode);
        }}/> : (!ready || editing) &&
          <Setup settings={settings} fromWelcome={welcome} intent={intent} savingAccess={saving}
            onBack={()=>{setEditing(false);setIntent(undefined);}}
            onUpdate={setSettings} onSave={value=>void enter(value,intent)} />}
      {profile && (
        <div hidden={editing}>
          <Workspace profile={profile} onSettings={() => openSettings()}
            welcome={welcome} onWelcome={setWelcome} />
        </div>
      )}
    </AgentSettings.Provider>
  );
}
