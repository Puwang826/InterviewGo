import { useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, request } from "./api";
import { interviews, type Recording, type Segment } from "./interviewApi";
import { Icon, Notice } from "./ui";
import { Picker } from "./Picker";
import { localTime } from "./Drawer";
import "./RecordingNotes.css";

type Clip = { id: string; start: number; end?: number };
type Props = {
  roundId: string;
  revision: number;
  recordings: Recording[];
  refresh: () => void;
  cue?: Clip;
};
const maxBytes = 256 * 1024 * 1024;

function stamp(ms: number) {
  const minutes = Math.floor(ms / 60000);
  const seconds = Math.floor(ms / 1000) % 60;
  const fraction = ms % 1000;
  return String(minutes).padStart(2, "0") + ":" + String(seconds).padStart(2, "0")
    + (fraction ? "." + String(fraction).padStart(3, "0") : "");
}

function milliseconds(value: string) {
  const parts = /^(\d{1,4}):([0-5]\d)(?:\.(\d{1,3}))?$/.exec(value.trim());
  if (!parts) return NaN;
  return Number(parts[1]) * 60000 + Number(parts[2]) * 1000 + Number((parts[3] ?? "").padEnd(3, "0"));
}

function RecordingPlayer({ url, cue, link }: {
  url: string; cue?: Clip; link: (start: number, end?: number) => void;
}) {
  const player = useRef<HTMLAudioElement>(null);
  const until = useRef<number | undefined>(undefined);
  const [from, startAt] = useState("00:00");
  const [to, endAt] = useState("");
  const [length, setLength] = useState<number>();
  const [error, setError] = useState("");
  const start = milliseconds(from);
  const end = to.trim() ? milliseconds(to) : undefined;
  const invalid = !Number.isFinite(start) || start > 86400000
    || (end != null && (!Number.isFinite(end) || end <= start || end > 86400000))
    || (length != null && (start >= length || (end ?? 0) > length));

  useEffect(() => {
    const audio = player.current;
    if (!audio || !cue) return;
    // 时间线重复点击同一段也要重新定位。仅定位，不在首次查看时自动播放。
    audio.pause();
    until.current = cue.end;
    startAt(stamp(cue.start));
    endAt(cue.end == null ? "" : stamp(cue.end));
    audio.scrollIntoView({ block: "nearest" });
    const startSeconds = cue.start / 1000;
    function seek() {
      if (audio && (!Number.isFinite(audio.duration) || audio.duration > startSeconds)) {
        audio.currentTime = startSeconds;
      }
    }
    if (audio.readyState) seek();
    else audio.addEventListener("loadedmetadata", seek, { once: true });
    return () => audio.removeEventListener("loadedmetadata", seek);
  }, [cue]);

  function mark(edge: "start" | "end") {
    const current = Math.round((player.current?.currentTime ?? 0) * 1000);
    until.current = undefined;
    if (edge === "start") {
      startAt(stamp(current));
      if (end != null && end <= current) endAt("");
    } else endAt(stamp(current));
  }

  async function play() {
    const audio = player.current;
    if (!audio || invalid) return;
    setError("");
    try {
      audio.currentTime = start / 1000;
      until.current = end;
      await audio.play();
    } catch {
      setError("暂时无法回听，请尝试播放器或下载原件。");
    }
  }

  return <div className="rn-player">
    <audio controls ref={player} src={url} preload="metadata" aria-label="本轮录音"
      onLoadedMetadata={e => {
        const duration = e.currentTarget.duration;
        if (Number.isFinite(duration)) setLength(Math.round(duration * 1000));
      }}
      onTimeUpdate={e => {
        const audio = e.currentTarget;
        if (until.current != null && audio.currentTime * 1000 >= until.current) {
          const boundary = until.current;
          until.current = undefined;
          audio.pause();
          audio.currentTime = boundary / 1000;
        }
      }}
      onError={() => setError("浏览器无法播放这份录音，可下载原件在本机回听。")} />
    {error && <p role="alert">{error}</p>}
    <div className="rn-range">
      <label>起点<input value={from} maxLength={11} onChange={e => {
        until.current = undefined; startAt(e.target.value);
      }} /></label>
      <button type="button" onClick={() => mark("start")}>取当前起点</button>
      <label>终点（可空）<input placeholder="分:秒" value={to} maxLength={11}
        onChange={e => { until.current = undefined; endAt(e.target.value); }} /></label>
      <button type="button" onClick={() => mark("end")}>取当前终点</button>
    </div>
    {invalid && <p role="alert">请填写录音范围内的分和秒，如 02:30。终点需晚于起点。</p>}
    <div className="rn-actions">
      <button type="button" disabled={invalid} onClick={() => void play()}>
        {end == null ? "从起点回听" : "回听选段"}
      </button>
      <button type="button" disabled={invalid} onClick={() => link(start, end)}>
        <Icon name="link" size={15} />关联到下方文字
      </button>
      <a href={url} download><Icon name="download" size={15} />下载原件</a>
    </div>
  </div>;
}

// 更换轮次时，不沿用上一场的音频、定位、未保存文字和回执。
export function RecordingNotes(props: Props) {
  return <Notes key={props.roundId} {...props} />;
}

function Notes({ roundId, revision, recordings, refresh, cue }: Props) {
  const path = interviews + "/rounds/" + encodeURIComponent(roundId);
  const picker = useRef<HTMLInputElement>(null);
  const live = useRef(false);
  const lock = useRef(false);
  const [activeId, choose] = useState(cue?.id);
  const [jump, seek] = useState(cue);
  const [clip, link] = useState<Clip>();
  const [kind, setKind] = useState<Segment["kind"]>("note");
  const [speaker, setSpeaker] = useState<Segment["speaker"]>("unknown");
  const [uncertain, mark] = useState(false);
  const [text, setText] = useState("");
  const [feedback, tell] = useState<{ text: string; error?: boolean; check?: boolean }>();
  const [pending, setPending] = useState<"audio" | "segment">();
  const active = recordings.find(item => item.id === activeId) ?? recordings[0];
  const attached = recordings.find(item => item.id === clip?.id);
  const blocked = !!pending || !!feedback?.check;
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  useEffect(() => {
    if (cue) {
      choose(cue.id);
      seek(cue);
    }
  }, [cue]);

  async function save(file?: File) {
    if (blocked || lock.current) return;
    if (file && (!file.size || file.size > maxBytes)) {
      tell({ text: "请选非空录音，单份不超过 256 MiB。", error: true });
      return;
    }
    lock.current = true;
    setPending(file ? "audio" : "segment");
    tell(undefined);
    try {
      if (file) {
        const form = new FormData();
        form.append("file", file);
        const item = await request<Recording>(path + "/recordings", "POST", form);
        if (!live.current) return;
        choose(item.id);
        seek(undefined);
        tell({ text: recordings.some(r => r.id === item.id)
          ? "这份录音已在本轮，未重复保存。" : "录音已存到本轮，之后可以回来复盘。" });
      } else {
        await request(path + "/journal", "POST", {
          operation_id: crypto.randomUUID(), action: "segment", revision, kind, text: text.trim(),
          speaker, uncertain, recording_id: clip?.id, start_ms: clip?.start, end_ms: clip?.end,
        });
        if (!live.current) return;
        setText(""); setSpeaker("unknown"); mark(false); link(undefined);
        tell({ text: kind === "note" ? "已保存本轮笔记。" : "已保存这段转写。" });
      }
      refresh();
    } catch (cause) {
      if (!live.current) return;
      const check = !(cause instanceof ApiError) || [404, 409].includes(cause.status) || cause.status >= 500;
      tell({ error: true, check, text: errorMessage(cause, "未收到回执，请先核对本轮记录。没有自动重试。") });
    } finally {
      lock.current = false;
      if (live.current) setPending(undefined);
    }
  }
  return <section className="recording-notes" aria-label="本轮录音与文字">
    <div className="rn-heading">
      <h3>录音与笔记</h3>
      <input ref={picker} type="file" hidden accept=".mp3,.m4a,.mp4,.wav,.flac,.ogg,.webm"
        onChange={e => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) void save(file);
        }} />
      <button type="button" disabled={blocked} onClick={() => picker.current?.click()}>
        <Icon name="plus" size={16} />{pending === "audio" ? "保存中…" : "导入录音"}
      </button>
    </div>
    <p className="hint">录音保存在本机，单份最多 256 MiB。</p>
    {jump && jump.id !== active?.id && <p role="alert">本轮未找到对应录音，无法定位这段对话。</p>}
    {active && <>
      <Picker label="选择本轮录音" value={active.id} placeholder="搜索文件名或录入日期"
        searchable={recordings.length>1} onChange={id=>{choose(id);seek(undefined);}}
        options={recordings.map((item,index)=>({
          value:item.id, label:(index+1)+" · "+item.filename,
          detail:localTime(item.created_at)+" · "+Math.max(1, Math.round(item.size / 1024))+" KiB",
        }))}/>
      <RecordingPlayer key={active.id}
        url={"/api/v1" + path + "/recordings/" + encodeURIComponent(active.id)}
        cue={jump?.id === active.id ? jump : undefined}
        link={(start, end) => link({id: active.id, start, end})} />
    </>}
    <fieldset className="rn-editor" disabled={!!pending}>
      <div className="rn-fields">
        <label>文字来源<select value={kind} onChange={e => setKind(e.target.value as Segment["kind"])}>
          <option value="note">面后笔记</option><option value="transcript">已有转写</option>
        </select></label>
        <label>说话人<select value={speaker} onChange={e => setSpeaker(e.target.value as Segment["speaker"])}>
          <option value="unknown">不确定或不适用</option>
          <option value="interviewer">面试官</option><option value="candidate">本人</option>
        </select></label>
      </div>
      <textarea rows={3} value={text} aria-label={kind === "note" ? "面后笔记" : "已有转写"}
        placeholder={kind === "note" ? "记下当时的问题、回答或感受" : "粘贴现场转写，建议按说话人分段保存"}
        onChange={e => setText(e.target.value)} />
      {text.length > 40000 && <p role="alert">每段至多 40000 字，请分段保存。</p>}
      {clip && <div className="rn-actions">
        <span>已关联 · {attached ? (recordings.indexOf(attached) + 1) + " · " + attached.filename : "录音不可用"} · {stamp(clip.start)}
          {clip.end != null && " – " + stamp(clip.end)}</span>
        <button className="desk-text" type="button" onClick={() => link(undefined)}>取消关联</button>
      </div>}
      <div className="rn-heading">
        <label className="rn-check"><input type="checkbox" checked={uncertain}
          onChange={e => mark(e.target.checked)} />有听不清或不确定的内容</label>
        <button type="button" className="primary"
          disabled={blocked || !text.trim() || text.length > 40000 || (!!clip && !attached)}
          onClick={() => void save()}>{pending === "segment" ? "保存中…" : kind === "note" ? "保存笔记" : "保存转写"}</button>
      </div>
    </fieldset>
    {feedback && <Notice error={feedback.error}>
      <span>{feedback.text}</span>
      {feedback.check && <button type="button" onClick={() => {
        tell(undefined); refresh();
      }}>刷新本轮核对</button>}
    </Notice>}
  </section>;
}
