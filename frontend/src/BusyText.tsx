import { useEffect, useRef, useState } from "react";
import { TaskPrompt } from "./TaskPrompt";
import "./CalendarChat.css";

type Range = { date: string | null; start: string | null; end: string | null; quote: string };
type Result = { ranges: Range[]; question: string | null };
export type BusyInput = {
  date: string; start: string; endDate: string; end: string;
  quote?: string; onSaved?: () => void;
};

const two = (n: number) => String(n).padStart(2, "0");
export function localDay(value: Date) {
  return [String(value.getFullYear()).padStart(4, "0"), two(value.getMonth() + 1), two(value.getDate())].join("-");
}
export function shiftDay(day: string, amount: number) {
  const date = new Date(day + "T12:00");
  date.setDate(date.getDate() + amount);
  return localDay(date);
}

// 只换算已核对的时间原话。没有周次的星期、没有年份的月日留给本人指定。
function dateValue(raw: string, base: string) {
  if (["今天", "明天", "后天"].includes(raw)) return shiftDay(base, ["今天", "明天", "后天"].indexOf(raw));
  const week = raw.match(/^(这|本|下)(?:周|星期)([一二三四五六日天])$/);
  if (week) {
    const weekday = (new Date(base + "T12:00").getDay() + 6) % 7;
    const day = "一二三四五六日".indexOf(week[2].replace("天", "日"));
    return shiftDay(base, day - weekday + (week[1] === "下" ? 7 : 0));
  }
  const iso = raw.match(/^(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})日?$/);
  if (!iso) return "";
  const day = [iso[1], two(+iso[2]), two(+iso[3])].join("-");
  return localDay(new Date(day + "T12:00")) === day ? day : "";
}

const period = /^(凌晨|早上|上午|中午|下午|晚上)/;
function numberOf(raw: string): number {
  if (/^\d+$/.test(raw)) return Number(raw);
  if (raw === "两") return 2;
  const digits = "零一二三四五六七八九";
  if (raw.length === 1 && digits.includes(raw)) return digits.indexOf(raw);
  const match = raw.match(/^([一二三四五]?)十([一二三四五六七八九]?)$/);
  if (!match) return NaN;
  return (match[1] ? digits.indexOf(match[1]) : 1) * 10 + digits.indexOf(match[2]);
}

function clock(raw: string | null, inherited: string) {
  if (!raw) return "";
  const text = raw.replace(/\s+/g, "");
  const part = text.match(period)?.[0] ?? inherited;
  const value = text.replace(period, "");
  const numeric = value.match(/^(\d{1,2})[:：](\d{2})$/);
  const parts = numeric ?? value.match(/^(.{1,3})[点时](半|.{1,3}分)?$/);
  if (!parts) return "";
  let hour = numberOf(parts[1]);
  const minute = parts[2] === "半" ? 30 : numberOf((parts[2] || "0").replace(/分$/, ""));
  if (!Number.isInteger(hour) || hour > 23 || !Number.isInteger(minute) || minute > 59) return "";
  if (part === "下午" || part === "晚上") {
    if (!hour || hour === 12) return "";
    if (hour < 12) hour += 12;
  } else if (part === "中午") {
    if (hour !== 12) return "";
  } else if (part && hour >= 12) return "";
  else if (!part && !numeric && hour > 0 && hour < 12) return "";
  return two(hour) + ":" + two(minute);
}

function convert(range: Range, base: string): BusyInput {
  const raw = (range.date ?? "").replace(/\s+/g, "");
  const suffix = raw.match(/(凌晨|早上|上午|中午|下午|晚上)$/)?.[0] ?? "";
  const date = dateValue(raw.slice(0, raw.length - suffix.length), base);
  const start = clock(range.start, suffix);
  const end = clock(range.end, range.start?.match(period)?.[0] ?? suffix);
  return { date, start, endDate: end && start && end <= start ? "" : date, end, quote: range.quote };
}

type Clarification = { text: string; question: string; base: string };
type Batch = { inputs: BusyInput[]; saved: number[]; next?: number };

export function CalendarChat({ edit }: { edit: (input: BusyInput) => void }) {
  const [text, setText] = useState("");
  const [pending, ask] = useState<Clarification>();
  const [batch, setBatch] = useState<Batch>();
  const [usage, setUsage] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const anchor = useRef("");
  // 只携带仍在界面上显示的本次补充，不带助手的问句或日历内容。
  const message = pending ? pending.text + "\n" + text : text;

  useEffect(() => {
    if (!batch || batch.next === undefined) return;
    const { inputs, saved, next } = batch;
    setBatch({ inputs, saved });
    edit({
      ...inputs[next],
      onSaved: () => {
        // 外层会关闭刚保存的抽屉。下一段等关闭后再打开，每段都由本人确认。
        const done = [...saved, next];
        const remaining = inputs.findIndex((_, i) => !done.includes(i));
        setBatch(remaining < 0 ? undefined : { inputs, saved: done, next: remaining });
      },
    });
  }, [batch, edit]);

  return <div className="calendar-chat" role="group" aria-label="日历助手">
    {pending && <div className="calendar-followup">
      <div><small>{pending.text}</small><p role="status">{pending.question}</p></div>
      <button className="quiet" type="button" onClick={() => {
        ask(undefined); setText(""); setUsage(""); input.current?.focus();
      }}>取消</button>
    </div>}
    <div className="calendar-compose" onClickCapture={event => {
      if ((event.target as Element).closest(".task-prompt > button")) {
        anchor.current = pending?.base ?? localDay(new Date());
      }
    }}>
      <input ref={input} type="text" maxLength={1500} aria-label="告诉日历助手不可用的时间"
        placeholder={pending ? "补充时间" : "哪段时间不方便？"} enterKeyHint="send"
        value={text} onChange={event => { setText(event.target.value); setUsage(""); }}
        onKeyDown={event => {
          if (event.key !== "Enter" || event.nativeEvent.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          // Enter 只触发范围预览，不能同意一次可能收费的调用。
          event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(".task-prompt > button")?.click();
        }}/>
      <TaskPrompt<Result> mode="busy" label="发送" payload={{ text: message }}
        disabled={!text.trim()} onResult={({ ranges, question }, receipt) => {
          const base = anchor.current || localDay(new Date());
          setUsage(receipt.input_tokens == null || receipt.output_tokens == null
            ? "本次用量请查看平台。" : "本次用量 " + receipt.input_tokens + " 输入 · " + receipt.output_tokens + " 输出 tokens");
          setText("");
          if (question) {
            setBatch(undefined);
            ask({ text: message, question, base });
            input.current?.focus();
            return;
          }
          ask(undefined);
          setBatch({ inputs: ranges.map(range => convert(range, base)), saved: [], next: 0 });
        }}/>
    </div>
    {batch && <div className="calendar-remaining">
      {batch.inputs.length > 1 && <small>已登记 {batch.saved.length}/{batch.inputs.length} 段</small>}
      {batch.inputs.map((item, i) => !batch.saved.includes(i) &&
        <button key={i} type="button" onClick={() => setBatch({ ...batch, next: i })}>
          继续核对 {item.quote}
        </button>)}
    </div>}
    {usage && <small role="status">{usage}</small>}
  </div>;
}

export { CalendarChat as BusyText };
