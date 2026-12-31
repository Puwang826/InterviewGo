import { useState } from "react";
import { api, ApiError, errorMessage, parseAddress, type Settings, type Profile, type AccessChoice } from "./api";
import { AutoTerms } from "./AgentMode";
import { Companion, Header, Icon, Notice } from "./ui";
import { FeedbackLinks } from "./Feedback";
import "./models.css";
import "./Welcome.css";

interface SetupProps {
  settings: Settings;
  fromWelcome?: boolean;
  intent?: AccessChoice;
  savingAccess?: boolean;
  onBack: () => void;
  onSave: (value: Settings) => void;
  onUpdate: (value: Settings) => void;
}

// 型号共用平台目录中的地址、取钥入口和说明。
const featuredModels = [
  { provider: "deepseek", model: "deepseek-flash", name: "DeepSeek Flash", reason: "省钱，回复快" },
  { provider: "kimi", model: "kimi-k3.2-flash", name: "Kimi K3.2 Flash", reason: "日常均衡" },
  { provider: "kimi", model: "kimi-k3.1-pro", name: "Kimi K3.1 Pro", reason: "实测通过率高" },
  { provider: "deepseek", model: "deepseek-v4-pro", name: "DeepSeek V4 Pro" },
];

function availablePresets(settings: Settings, profile: Profile | null) {
  // 仅在编辑原百炼配置时允许选回原服务，保留已保存的地域和业务空间。
  if (profile?.provider !== "aliyun") return settings.presets;
  return [...settings.presets, {
    id: "aliyun", name: "阿里云百炼", model: profile.model, base_url: profile.base_url,
    key_url: "https://help.aliyun.com/zh/model-studio/get-api-key",
    hint: "选择与你的业务空间相同的地域，创建 API Key。", review: null,
  }];
}

function displayName(entry: Profile, settings: Settings) {
  const preset = availablePresets(settings, entry).find(item => item.id === entry.provider);
  return preset && entry.name === preset.model ? preset.name : entry.name;
}

function suggestedName(settings: Settings, service: string) {
  const used = new Set(settings.profiles.map(item => displayName(item, settings).toLowerCase()));
  if (!used.has(service.toLowerCase())) return service;
  let n = 2;
  while (used.has((service + " " + n).toLowerCase())) n++;
  return service + " " + n;
}

function parseConfig(raw: string) {
  try {
    const value = JSON.parse(raw);
    if (Object.keys(value).length === 2 && typeof value.base_url === "string"
      && typeof value.model === "string" && parseAddress(value.base_url)
      && value.model.trim() && !/^sk-/i.test(value.model.trim())) {
      return { base_url: value.base_url, model: value.model.trim() };
    }
  } catch {
    // Avoid echoing a pasted credential through a parser error.
  }
  return null;
}

export function Setup(props: SetupProps) {
  const {settings, onUpdate, onSave} = props;
  const [id, select] = useState<number | null>(settings.profile?.id ?? null);
  const profile = settings.profiles.find(entry => entry.id === id) ?? null;
  const [feedback, setFeedback] = useState("");
  function change(nextId: number | null) {
    setFeedback("");
    select(nextId);
  }
  function saved(next: Settings) {
    if (!settings.profile || next.profile?.id === id) {
      onSave(next);
      return;
    }
    const created = next.profiles.find(entry => !settings.profiles.some(old => old.id === entry.id));
    onUpdate(next);
    select(created?.id ?? id);
    setFeedback("已保存。点击「切换使用」即可启用。");
  }
  return <ModelForm {...props} key={(id ?? "new") + "-" + settings.profile?.revision}
    profile={profile} change={change} feedback={feedback} saved={saved} />;
}

function ModelForm({settings, onBack, onSave, onUpdate, profile, change, feedback, saved, fromWelcome, intent, savingAccess}: SetupProps & {
  profile: Profile | null; change: (id: number | null) => void;
  feedback: string; saved: (value: Settings) => void;
}) {
  const { can_store_key } = settings;
  const presets = availablePresets(settings, profile);
  const current = settings.profile;
  const [name, setName] = useState(profile?.name ?? "");
  const local = settings.agent_mode==="local";
  const [provider, setProvider] = useState(profile?.provider ?? (local&&!intent?"custom":presets[0]?.id) ?? "custom");
  const preset = presets.find(item => item.id === provider);
  const [address, setAddress] = useState(profile?.base_url ?? preset?.base_url ?? "");
  const [model, setModel] = useState(profile?.model ?? preset?.model ?? "");
  const selected = featuredModels.find(item => item.provider === provider && item.model === model.trim()
    && address.trim() === preset?.base_url);
  const otherProviders = presets.filter(item => !featuredModels.some(choice => choice.provider === item.id));
  const [key, setKey] = useState("");
  const [remember, setRemember] = useState(can_store_key && (profile?.persistent ?? true));
  const [advanced, setAdvanced] = useState(false);
  const [changingKey, setChangingKey] = useState(false);
  const [json, setJson] = useState("");
  const [busy, setBusy] = useState<"save" | "test" | "forget" | "switch" | "delete">();
  const [message, setMessage] = useState<{ text: string; error?: boolean; conflict?: boolean } | undefined>(
    feedback ? {text:feedback} : undefined);
  const target = parseAddress(address.trim());
  const reuse = profile?.has_key && address.trim() === profile.base_url && provider === profile.provider;
  const requireKey = !reuse && !target?.local;
  const custom = !preset;
  const showConnection = custom && (!profile || advanced);
  const isOther = !!profile && current?.id !== profile.id;
  const dirty = profile && (!!key || model !== profile.model || provider !== profile.provider ||
    address !== profile.base_url || name !== profile.name || (can_store_key && remember !== profile.persistent));
  const canUse = !!profile && !dirty && (profile.has_key || target?.local);
  const serviceName = preset?.name ?? "自定义服务";
  const nickname = profile ? displayName(profile, settings) : suggestedName(settings, serviceName);

  const connectionFields = (
    <>
      <label className="field">接口地址
        <input type="url" required spellCheck={false} maxLength={512} placeholder="https://…/v1" value={address}
          onChange={event => { setAddress(event.target.value); setKey(""); }} />
      </label>
      <label className="field">模型名称
        <input required maxLength={160} spellCheck={false} value={model} placeholder="填写服务商提供的模型 ID"
          onChange={event => setModel(event.target.value)} />
      </label>
    </>
  );

  async function update(action: "switch" | "delete" | "forget") {
    if (!profile || busy) return;
    if (action === "delete" && !window.confirm("删除配置「" + profile.name + "」及它在本机的密钥？投递与资料会保留。")) return;
    if (action === "forget" && !window.confirm("从本机移除「" + profile.name + "」的密钥？投递和资料会保留，之后可重新填写。")) return;
    setBusy(action);
    try {
      if (action === "switch") {
        onSave(await api.activate(profile.id,profile.revision));
        return;
      }
      const next = action === "delete"
        ? await api.remove(profile.id,profile.revision)
        : await api.forget(profile.id,profile.revision);
      onUpdate(next);
      change(action === "delete" ? next.profile?.id ?? null : profile.id);
    } catch (error) {
      setMessage({ text: errorMessage(error, "无法确认设置结果，请刷新后核对。"), error: true,
        conflict: error instanceof ApiError && error.status === 409 });
    } finally {
      setBusy(undefined);
    }
  }

  function selectProvider(id: string, modelId?: string) {
    const next = presets.find(item => item.id === id);
    if (id !== provider || address.trim() !== next?.base_url) {
      setKey("");
      setChangingKey(false);
    }
    setProvider(id);
    setAddress(next?.base_url ?? "");
    setModel(modelId ?? next?.model ?? "");
    setJson("");
    setMessage(undefined);
  }

  function fillFromJson() {
    const input = parseConfig(json);
    setJson("");
    if (!input) {
      setMessage({ text: "请只填入 base_url 和 model 两个有效字段。请勿粘贴密钥。", error: true });
      return;
    }
    if (address.trim() !== input.base_url.trim()) setKey("");
    setAddress(input.base_url);
    setModel(input.model);
    setMessage({ text: "已填入接口地址和模型名称，请核对后再保存。" });
  }

  async function submit(action: "save" | "test") {
    if (busy || savingAccess) return;
    if (!target || !model.trim() || (requireKey && !key.trim())) {
      if (!model.trim() || !target) setAdvanced(true);
      setMessage({ error: true, text: !target
        ? "请填写完整的 HTTPS 接口地址。本机回环地址也可以使用 HTTP。"
        : !model.trim() ? "请填写模型名称。" : "请先粘贴密钥。" });
      return;
    }
    const input = {
      provider, base_url: address.trim(), model: model.trim(), api_key: key.trim() || null,
      revision: current?.revision ?? 0, persistent: can_store_key && remember,
      profile_id: profile?.id ?? null, name: name.trim() || (preset ? suggestedName(settings, serviceName) : ""),
    };
    setBusy(action);
    setMessage(undefined);
    try {
      if (action === "test") {
        const result = await api.test(input);
        setMessage({ text: result.message });
      } else {
        saved(await api.save(input));
      }
    } catch (error) {
      const text = errorMessage(error, action === "test"
        ? "未收到测试结果，可能已产生费用。请核对后再决定是否重试。"
        : "未收到保存结果，请刷新页面核对配置。");
      setMessage({ error: true, text, conflict: error instanceof ApiError && error.status === 409 });
    } finally {
      setBusy(undefined);
    }
  }

  return (
    <div className="model-screen">
      <Header>
        <FeedbackLinks />
        {current || intent || local ? (
          <button disabled={!!busy||savingAccess} className="quiet" onClick={onBack}>
            <Icon name="back" size={16}/>{intent ? "返回权限选择" : fromWelcome ? "返回引导" : "返回工作台"}
          </button>
        ) : <span className="local"><Icon name="lock" size={16} />本机工作区</span>}
      </Header>
      <main className={current ? "model-settings" : "model-intro"}>
        <div className="intro-title">
          <h1>{current ? "我的模型" : "连接你的求职助手"}</h1>
          <Companion className="intro-companion" size={62} />
        </div>
        <div className="model-content">
          {current && (
              <div className="profile-list">
                <p>已保存的配置</p>
                <div className="profile-options">
                  {settings.profiles.map(item => (
                    <button key={item.id} type="button" disabled={!!busy} aria-pressed={item.id === profile?.id}
                      onClick={() => change(item.id)}>
                      <span><strong>{displayName(item,settings)}</strong>
                        <small>{item.provider === "custom" ? parseAddress(item.base_url)?.host
                          : item.has_key ? item.model : "请补充密钥"}</small>
                      </span>
                      {item.id === current.id && <b>使用中</b>}
                    </button>
                  ))}
                </div>
                <button type="button" className="new-model" disabled={!!busy || !profile}
                  onClick={() => change(null)}><Icon name="plus" />新增配置</button>
              </div>
          )}
          <form className="setup-form" autoComplete="off" onSubmit={event => {
            event.preventDefault();
            void submit("save");
          }}>
            <fieldset disabled={!!busy||savingAccess} onChange={() => setMessage(undefined)}>
              <legend>{profile ? nickname : "选择模型"}</legend>
              {profile && <p className="hint">{isOther ? "已保存，尚未启用" : "当前使用"}</p>}
              {(!profile || advanced) && (
                <div className="providers">
                  {featuredModels.filter(item => presets.some(service => service.id === item.provider)).map(item => (
                    <label key={item.model} className="model-option">
                      <input type="radio" name="provider" value={item.model} checked={selected === item}
                        onChange={() => selectProvider(item.provider, item.model)} />
                      <span><strong>{item.name}</strong>
                        {item.reason && <small><em>推荐</em>{item.reason}</small>}
                      </span>
                    </label>
                  ))}
                  <div className="model-services">
                    {[...otherProviders, { id: "custom", name: "自定义" }].map(item => (
                      <label key={item.id}>
                        <input type="radio" name="provider" value={item.id} checked={provider === item.id}
                          onChange={() => selectProvider(item.id)} />
                        {item.name}
                      </label>
                    ))}
                  </div>
                </div>
              )}
              {preset?.review && model === preset.model && <p className="hint">{preset.review}</p>}
              {showConnection && (
                  <details className="config-json">
                  <summary>粘贴 JSON</summary>
                  <p className="hint">仅支持 OpenAI 兼容接口。只填地址与模型，密钥请单独输入。</p>
                  <textarea aria-label="配置 JSON" spellCheck={false} rows={3} value={json}
                    onPaste={event => {
                      // Validate the complete clipboard value before it can appear in a visible field.
                      event.preventDefault();
                      const config = parseConfig(event.clipboardData.getData("text/plain"));
                      setJson(config ? JSON.stringify(config, null, 2) : "");
                      setMessage(config ? undefined : {
                        text: "未粘贴。请只复制含 base_url 和 model 的完整 JSON，不要包含密钥。",
                        error: true,
                      });
                    }}
                    onChange={event => setJson(event.target.value)}
                    placeholder={'{"base_url":"http://127.0.0.1:11434/v1","model":"your-model"}'} />
                  <button type="button" onClick={fillFromJson}>填入配置</button>
                </details>
              )}
              {showConnection && connectionFields}
              {(requireKey || !profile || advanced || changingKey || !!key) ? (
                <>
                  <div className="key-label">
                    <label htmlFor="key">{preset ? preset.name + " 密钥" : "密钥"}</label>
                    {preset?.key_url.startsWith("https://") && (
                      <a href={preset.key_url} target="_blank" rel="noopener noreferrer">
                        去获取密钥<Icon name="external" size={14} />
                      </a>
                    )}
                  </div>
                  <input type="password" id="key" autoComplete="new-password" spellCheck={false}
                    value={key} onChange={event => setKey(event.target.value)} required={requireKey}
                    placeholder={reuse ? "留空继续使用原密钥" : target?.local ? "本机服务可留空" : "粘贴从平台复制的 API Key"} />
                  {preset && <div className="key-help">
                    <details>
                      <summary>怎么找到密钥？</summary>
                      <ol>
                        <li>点击「去获取密钥」，登录{preset.name}。</li>
                        <li>{preset.hint}</li>
                        <li>复制新密钥，回到这里粘贴。请勿使用登录密码。</li>
                      </ol>
                    </details>
                  </div>}
                  {can_store_key ? (
                    <label className="remember">
                      <input type="checkbox" checked={remember} onChange={event => setRemember(event.target.checked)} />
                      在这台电脑上记住密钥
                    </label>
                  ) : (
                    <p className="hint">这台电脑暂时不能记住密钥，下次启动后需重新填写。</p>
                  )}
                </>
              ) : (
                <div className="saved-service">
                  <span><Icon name="check" size={17} />
                    {target?.local ? "本机服务" : serviceName}
                    {reuse && (profile.persistent ? " · 已记住密钥" : " · 本次已填写密钥")}
                  </span>
                  <button className="quiet" type="button" onClick={() => setChangingKey(true)}>
                    {reuse ? "更换密钥" : "添加密钥"}
                  </button>
                </div>
              )}
              {custom && (
                <p className="hint">{showConnection
                  ? <>请确认你信任 {target?.host ?? "填写的服务地址"}，密钥和请求将发送到这里。</>
                  : <>请求会发给 {target?.host}。</>}</p>
              )}
              <details className="advanced-settings" open={advanced}
                onToggle={event => setAdvanced(event.currentTarget.open)}>
                <summary>高级设置{!advanced && !custom && !selected && model !== preset.model &&
                  <span className="model-id">{model}</span>}</summary>
                {advanced && (
                  <>
                    <label className="field profile-name">配置名称
                      <input maxLength={48} placeholder={custom ? "默认用模型名称" : nickname}
                        value={name} onChange={event => setName(event.target.value)} />
                    </label>
                    {!custom && connectionFields}
                    {(!local || target?.local) && <div className="destination">
                      <span><Icon name="link" size={16} />发送至 <b>{target?.host ?? "请检查地址"}</b></span>
                      <p>测试会发一条虚构的投递描述，可能产生少量费用。</p>
                      <button type="button" onClick={() => void submit("test")}>
                        {busy === "test" ? "测试中…" : "测试连接"}
                      </button>
                    </div>}
                    <div className="profile-actions">
                      {reuse && !key &&
                        <button type="button" className="quiet remove-key" onClick={() => void update("forget")}>移除本机密钥</button>}
                      {isOther &&
                        <button type="button" className="quiet remove-key" onClick={() => void update("delete")}>删除配置</button>}
                    </div>
                  </>
                )}
              </details>
              {message && <Notice error={message.error}>
                {message.text}
                {message.conflict && <button type="button" onClick={() => location.reload()}>刷新配置</button>}
              </Notice>}
              {intent==="auto" && target && model.trim() &&
                <AutoTerms model={model} host={target.host}/>}
              {local&&!intent&&target&&!target.local&&
                <p className="hint">仅在本机使用时，保存云模型配置不会开启云端调用。</p>}
              <div className="setup-actions">
                {isOther && canUse ? (
                  <button type="button" className="primary" onClick={() => void update("switch")}>
                    切换使用<Icon name="arrow" />
                  </button>
                ) : canUse && !isOther && !intent ? (
                  <button type="button" className="primary" onClick={onBack}>完成</button>
                ) : (
                  <button className="primary" type="submit">
                    {busy === "save" || savingAccess ? "保存中…" : intent==="auto"?"保存并开启自动协助":profile ? "保存设置" : current ? "保存配置" : "保存并继续"}<Icon name="arrow" />
                  </button>
                )}
              </div>
              {!profile && intent!=="auto" && !local && <p className="setup-cost">保存配置不会调用模型。发送时可能计费。</p>}
            </fieldset>
          </form>
        </div>
      </main>
    </div>
  );
}
