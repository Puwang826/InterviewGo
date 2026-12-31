import { useEffect, useState } from "react";
import { errorMessage } from "./api";
import { localTime } from "./Drawer";
import { deleteRecord, getRecord, updateRecord, type Assessment, type Evidence, type ProfileRecord } from "./intakeApi";
import "./IntakeRecords.css";

const subjects = {
  goal: "求职目标", progress: "求职进度", experience: "个人经历",
  coverage: "材料覆盖", performance: "实际表现", preference: "个人偏好", plan: "后续计划",
};
const certainty = { known: "有记录", inferred: "助手推测", unknown: "尚不清楚" };

function Sources({ evidence }: { evidence: Evidence[] }) {
  if (!evidence.length) return null;
  return <details className="intake-sources">
    <summary>查看出处 · {evidence.length}
      {evidence.some(source => source.stale) && <span className="intake-expired">来源有变动</span>}
    </summary>
    {evidence.map(({ ref, label, quote, stale, start, end }, i) => <blockquote key={ref + "-" + i}>
      <cite>{label}{start != null && end != null && ` · 第 ${start+1}–${end} 字`}{stale && " · 已失效"}</cite>
      <p>{quote}</p>
    </blockquote>)}
  </details>;
}

export function AssessmentView({ value, hideQuestion }: { value: Assessment; hideQuestion?: boolean }) {
  const { priority, findings, question } = value;
  return <div className="intake-assessment">
    <section className="intake-priority">
      <small>建议先做</small>
      <strong>{priority.text}</strong>
      <p>{priority.reason}</p>
      <Sources evidence={priority.evidence} />
    </section>
    {findings.map(({ area, status, text, evidence }, i) => <article key={i}>
      <div className="intake-line">
        <strong>{subjects[area]}</strong>
        <span className={"intake-status " + status}>{certainty[status]}</span>
      </div>
      <p>{text}</p>
      <Sources evidence={evidence} />
    </article>)}
    {!hideQuestion && question && <div className="intake-question">
      <strong>还想确认</strong>
      <p>{question}</p>
    </div>}
  </div>;
}

type Edit = { index: number; text: string };

export function IntakeRecords({onAssess}: {onAssess?:()=>void}) {
  const [record, setRecord] = useState<ProfileRecord>();
  const [edit, setEdit] = useState<Edit | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let active = true;
    getRecord().then(result => {
      if (active) setRecord(result);
    }).catch(e => {
      if (active) setError(errorMessage(e, "暂时读不到求职概况。"));
    });
    return () => { active = false; };
  }, [reload]);

  async function save(change?: { index: number; text: string | null }) {
    if (!record || saving) return;
    if (!change && !window.confirm("删除整份求职概况和其中已确认的内容？原始资料和投递记录会保留。")) return;
    if (change?.text === null && !window.confirm("从求职概况中删除这条已确认的内容？")) return;
    setSaving(true);
    setError("");
    try {
      setRecord(await (change ? updateRecord(record.revision, [change]) : deleteRecord(record.revision)));
      setEdit(null);
    } catch (e) {
      setError(errorMessage(e, "未收到保存结果，请重新读取后核对。"));
    } finally {
      setSaving(false);
    }
  }

  const assessment = record?.assessment;
  return <section className="intake-records" aria-label="求职概况" aria-busy={saving}>
    {error && <div className="intake-line" role="alert">{error}
      <button type="button" onClick={() => {
        if (edit && !window.confirm("重新读取会放弃未保存的修改，继续吗？")) return;
        setEdit(null);
        setError("");
        setRecord(undefined);
        setReload(n => n + 1);
      }}>重新读取</button>
    </div>}
    {!record && !error && <p role="status">正在读取求职概况…</p>}
    {record && !assessment && <div className="intake-line">
      <p>还没有求职概况。</p>
      {onAssess && <button type="button" onClick={onAssess}>用已有资料评估</button>}
    </div>}
    {record && assessment && <>
      <div className="intake-line">
        <h3>我确认的内容</h3>
        {record.updated_at && <small>更新于 {localTime(record.updated_at)}</small>}
      </div>
      {!assessment.memories.length && <p>暂无已确认的内容。</p>}
      {assessment.memories.map((memory, index) => {
        const stale = memory.stale || memory.evidence.some(source => source.stale);
        const editing = edit?.index === index;
        return <article key={record.revision + "-" + index}>
          <div className="intake-line">
            <strong>{subjects[memory.kind]}</strong>
            {memory.edited && <small>本人修改</small>}
            {stale && <span className="intake-expired">来源已失效，不再用于记忆</span>}
          </div>
          {editing && edit ? <>
            <textarea aria-label={"修改" + subjects[memory.kind]} autoFocus rows={3} maxLength={1000} value={edit.text}
              disabled={saving} onChange={e => setEdit({ index, text: e.target.value })} />
            <small>修改只作用于这条记录，原始资料和当时的评估保持不变。</small>
            <div className="intake-line">
              <button type="button" className="primary" onClick={() => void save({ index, text: edit.text.trim() })}
                disabled={saving || !edit.text.trim() || edit.text.trim() === memory.text}>保存修改</button>
              <button type="button" className="quiet" disabled={saving} onClick={() => setEdit(null)}>取消</button>
            </div>
          </> : <>
            <p>{memory.text}</p>
            {memory.edited && memory.evidence.length > 0 && <small>引文仅供核对修改前的依据。</small>}
          </>}
          <div className="intake-record-tools">
            <Sources evidence={memory.evidence} />
            {!editing && <div className="intake-line">
              {!stale && <button type="button" className="quiet" disabled={saving || !!edit}
                onClick={() => setEdit({ index, text: memory.text })}>修改</button>}
              <button type="button" className="quiet intake-remove" disabled={saving || !!edit}
                onClick={() => void save({ index, text: null })}>删除</button>
            </div>}
          </div>
        </article>;
      })}
      <details open={!assessment.memories.length}>
        <summary>当时的助手评估</summary>
        <AssessmentView value={assessment} />
      </details>
      <button type="button" className="quiet intake-remove" onClick={() => void save()}
        disabled={saving || !!edit}>删除整份求职概况</button>
    </>}
  </section>;
}
