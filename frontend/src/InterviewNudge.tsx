import { useEffect, useState } from "react";
import type { RecentItem } from "./api";
import { localDay } from "./BusyText";
import type { DeskAssistantProps } from "./DeskHome";
import type { Round } from "./interviewApi";
import { Icon } from "./ui";
import "./InterviewNudge.css";

type Scheduled = Round & { start: string };

// 台历和岗位进度也显示正在进行的场次。准备建议只取尚未开始的场次。
export function upcomingRounds(rounds: Round[] | undefined, now: Date) {
  const minute = Math.floor(now.getTime() / 60000) * 60000;
  return (rounds ?? []).filter((r): r is Scheduled => r.status === "confirmed" && !!r.start &&
    (Date.parse(r.start) >= minute || (!!r.end && Date.parse(r.end) > minute)))
    .sort((a,b) => a.start.localeCompare(b.start));
}

export function useDeskTime() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const tick = () => setNow(new Date());
    tick();
    const clock = window.setInterval(tick, 60000);
    window.addEventListener("focus", tick);
    return () => {
      window.clearInterval(clock);
      window.removeEventListener("focus", tick);
    };
  }, []);
  return now;
}

interface Props {
  rounds?: Round[];
  onCalendar: DeskAssistantProps["onCalendar"];
  disabled: boolean;
  last?: RecentItem;
  resume?: (item: RecentItem) => void;
  inPlan?: boolean;
}

export function InterviewNudge({rounds, onCalendar, disabled, last, resume, inPlan}: Props) {
  const now = useDeskTime();
  const today = localDay(now);
  // 晚上打开书桌要能准备次日上午的面试，今日计划只显示当天。
  const next = upcomingRounds(rounds, now).find(r => Date.parse(r.start) > now.getTime() &&
    (inPlan ? r.start.startsWith(today) : Date.parse(r.start) <= now.getTime() + 24 * 3600000));
  const resumeButton = last && resume && <button disabled={disabled} onClick={()=>resume(last)}
    title={last.title} aria-label={`继续上次的「${last.title}」`}>
    {next && onCalendar ? "继续上次" : `继续上次的「${last.title}」`}
  </button>;
  if (!next || !onCalendar) return resumeButton ? <div className="desk-nudge">{resumeButton}</div> : null;
  const date = next.start.slice(0,10);
  const time = (date === today ? "今天 " : "明天 ") + next.start.slice(11,16);
  const job = [next.company, next.title, next.label].filter(Boolean).join(" · ");
  return <div className={inPlan ? "plan-upcoming" : "desk-nudge desk-upcoming"}>
    <button className="upcoming-link" title={time + " " + job} disabled={disabled}
      aria-label={`准备这场面试 · ${time} ${job}`}
      onClick={()=>onCalendar({date, week:true, id:next.id, nonce:crypto.randomUUID()})}>
      <time dateTime={next.start}>{time}</time>
      <span>{inPlan ? job : [next.company || next.title, next.label].filter(Boolean).join(" · ")}</span>
      <b>准备这场<Icon name="arrow" size={14}/></b>
    </button>
    {resumeButton}
  </div>;
}
