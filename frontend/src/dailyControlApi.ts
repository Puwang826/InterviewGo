import { request } from "./api";
import type { MemoryKind } from "./prepApi";

type Permission = {
  enabled: boolean;
  revision: number;
  model_revision: number;
  host: string;
  model: string;
  max_calls: number;
  max_tokens: number;
  message: string;
};

export type DailyTool = "calendar" | "jobs" | "prep" | "memory";
export type Autonomy = Permission & {
  tools: DailyTool[]; include_jd: boolean; use_pending: boolean; max_chars: number;
  memory_enabled: boolean; memory_scope: string | null;
  recommended_tokens?: number; timeout_seconds?: number;
};
type Line = { id: string; revision: number; text: string };
type Priority = "urgent" | "high" | "normal" | "low";
export type DailySource = Line & { at: string; pending: boolean; priority: Priority };
export type DailyMemory = Permission & {
  version: number;
  day: string;
  reserve_last: boolean;
  used: number;
  extra_used: number;
  running: "organize" | "reflect" | null;
  pending: number;
  priority: Priority | null;
  changed: number;
  reflect: boolean;
  feedback?: string;
  sources: DailySource[];
  notes: (Line & { kind: MemoryKind; source_id: string })[];
  insights: (Line & { level: "topic" | "pattern" | "profile"; source_ids: string[] })[];
};
export type MemoryPart = "source" | "note" | "insight";

const assistant = "/assistant/autonomy";
const memory = "/daily-memory";

export const readAutonomy = (signal?: AbortSignal) => request<Autonomy>(assistant, "GET", undefined, signal);
export const readDailyMemory = (signal?: AbortSignal) => request<DailyMemory>(memory, "GET", undefined, signal);

export function setAutonomy(state: Autonomy, grant?: Pick<Autonomy, "tools" | "include_jd" | "use_pending" | "max_calls" | "max_tokens">) {
  const { revision, model_revision } = state;
  return request<Autonomy>(assistant, "POST", grant
    ? { ...grant, revision, model_revision, enabled:true, confirm:true }
    : { revision, enabled:false });
}

export function setDailyMemory(state: DailyMemory, calls?: number, reserveLast = false) {
  const { revision, model_revision } = state;
  return request<DailyMemory>(memory, "POST", calls === undefined
    ? { revision, enabled:false }
    : { revision, model_revision, max_calls:calls, reserve_last:reserveLast, enabled:true, confirm:true });
}

export function runDailyMemory(state: DailyMemory, extra: boolean) {
  const { revision, model_revision, version, day } = state;
  return request<DailyMemory>(memory + "/run", "POST", {
    revision, model_revision, version, day, request_id:crypto.randomUUID(), extra, confirm:true,
  });
}

export function deleteDailyItem(type: MemoryPart, { id, revision }: Line) {
  return request<DailyMemory>(memory + "/change", "POST", { type, id, revision, action:"delete", confirm:true });
}

export function correctDailySource({ id, revision }: DailySource, text: string) {
  return request<DailyMemory>(memory + "/change", "POST", {
    type:"source", id, revision, action:"correct", text, confirm:true,
  });
}
