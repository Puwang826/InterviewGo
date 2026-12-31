import { parseAddress, type Profile } from "./api";
import { Icon } from "./ui";

export interface HeaderSample {
  sample: {
    headers: { row: number; columns: { id: string; label: string; types: string[] }[] }[];
  };
  token: string;
}
const typeLabels: Record<string, string> = {
  text: "文字", formula: "公式", number: "数字", date: "日期", link: "链接", boolean: "是或否",
};

export function modelAvailable(profile: Profile) {
  return profile.has_key || !!parseAddress(profile.base_url)?.local;
}

export function ModelTarget({ profile }: { profile: Profile }) {
  return <strong>{profile.model} · {parseAddress(profile.base_url)?.host ?? profile.base_url}</strong>;
}

interface ConsentProps {
  profile: Profile;
  sample: HeaderSample["sample"];
  identify: () => void;
  decline: () => void;
}

export function ImportConsent({ profile, sample, identify, decline }: ConsentProps) {
  const enabled = modelAvailable(profile);
  return (
    <section className="import-consent" aria-labelledby="import-consent-title">
      <h2 id="import-consent-title">让 AI 先整理投递表</h2>
      <p>AI 会识别公司、岗位、投递进度等列，整理成草稿供你核对。</p>
      <p>只把表头片段和各列的数据类型发给 <ModelTarget profile={profile} />。
        调用一次，可能计费。</p>
      <details>
        <summary>查看将发送的内容</summary>
        <p className="hint">如果其中含有不想分享的信息，请选择「仅本机核对」。</p>
        {sample.headers.map(header => (
          <div key={header.row} className="import-sample">
            <strong>第 {header.row} 行</strong>
            {header.columns.map(column => (
              <span key={column.id}>{column.id} · {column.label}
                <small>{column.types.map(type => typeLabels[type] ?? type).join("、") || "没有类型信息"}</small>
              </span>
            ))}
          </div>
        ))}
        <details>
          <summary>查看原始片段</summary>
          <pre dir="ltr">{JSON.stringify(sample, null, 2)}</pre>
        </details>
      </details>
      <div className="import-permission">
        <p className="hint"><Icon name="lock" size={15} />{enabled
          ? "不会向模型上传工作簿。"
          : "模型密钥尚未配置，仍可在本机核对。"}</p>
        <div className="actions">
          <button onClick={decline}>仅本机核对</button>
          <button className="primary" onClick={identify} disabled={!enabled}>同意并识别</button>
        </div>
      </div>
    </section>
  );
}
