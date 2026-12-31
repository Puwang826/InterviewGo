import { request } from "./api";

export type Slot = { start: string; end: string };
export type Conflict = {
  kind: "busy" | "confirmed" | "hold" | "unknown";
  id: string; company: string; title: string; label: string;
  start: string; end: string | null; minutes: number | null;
};
export type Busy = Slot & { id: string; revision: number; conflicts: Conflict[] };
export interface Round {
  id: string; job_id: string; application_id: string; job_revision: number;
  company: string; title: string; revision: number; invitation: string;
  label: string; format: string; location: string; result: string; follow_up: string;
  status: "invited" | "confirmed" | "finished" | "cancelled";
  start: string | null; end: string | null;
  holds: Slot[]; history: { start: string; end: string | null }[]; conflicts: Conflict[];
}
export type Schedule = { rounds: Round[]; busy: Busy[] };
export type Suggestion = Slot & { available: boolean; conflicts: Conflict[]; daily_count: number; reason: string };
export const interviews = "/interviews";
export const ivPost = <T,>(path: string, data: object) => request<T>(interviews + path, "POST", data);
export const schedule = () => request<Schedule>(interviews + "/calendar");
export const stages = { invited: "待商量", confirmed: "已约", finished: "已结束", cancelled: "已取消" };
export const moment = (value: string | null) => value?.replace("T", " ") ?? "时间待商量";
export function interval({start, end}: {start: string | null; end: string | null}) {
  return moment(start) + (end ? " – " + (start?.slice(0,10) === end.slice(0,10) ? end.slice(11) : moment(end)) : "");
}
export function roundName(r: Round) {
  return [r.company, r.title, r.label].filter(Boolean).join(" · ");
}


export interface Recording { id:string; filename:string; size:number; media_type:string; created_at:string }
export interface Segment {
  id:string; kind:"note"|"transcript"; speaker:"candidate"|"interviewer"|"unknown";
  uncertain:boolean; recording_id:string|null; start_ms:number|null; end_ms:number|null; text:string;
}
export interface Insight {
  id:string; source:string; text:string; kind:"difficulty"|"method"; created_at:string;
  label?:string; round_id?:string;
}
export type Material = {kind:string;label:string;text?:string};
export type Evidence = {ref:string;quote:string};
export interface Activity {
  id:string; mode:"review_outline"|"review_report"|"review_discuss"|"session_prep"|"feedback";
  created_at:string; goal:string; refs?:Record<string,{id:string;kind:string;label?:string}>;
  result?:{
    partial?:boolean; question?:string; answer?:string; improved?:string; used_refs?:string[];
    timeline?:{ref:string; role:string; parent:string|null}[];
    focus?:{refs:string[]; title:string; reason:string}[];
    sections?:{direction:string; observation:string; advice:string; evidence:Evidence[]}[];
    limitations?:string[]; evidence?:Evidence[];
    items?:{focus:string; action:string; advice:string; evidence:Evidence[]}[];
  };
}
export interface Journal {
  round_id:string; revision:number; recordings:Recording[]; segments:Segment[]; fragments:Insight[];
  materials:Record<string,Material>; activity:Activity[];
}
