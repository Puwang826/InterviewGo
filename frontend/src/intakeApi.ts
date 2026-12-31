import { request } from "./api";

export type Material = {
  id: string; kind: "resume" | "jobs" | "note"; type: "job" | "resume" | "material" | "note" | "web";
  label: string; revision: string; available: boolean; reason: string;
  version?: number; stage?: string; applied_on?: string | null; series_id?: string | null;
  created_at?: string; updated_at?: string;
};
export type MaterialText = Material & { text: string };
export type ReviewMode = "quick" | "deep";
export type Arrangement = { id: string; revision: string };
// 原文索引为 Unicode 码点的左闭右开区间。选段不唯一时必须给出精确位置。
export type Part = Arrangement & { text: string; start?: number; end?: number; reason?: string };
export type Recommendations = { items: Material[]; parts: Part[]; mode: ReviewMode; target: number; limit: number };
export type Evidence = {
  ref: string; quote: string; label: string; stale?: boolean;
  source_id?: string; revision?: string; start?: number; end?: number;
};
export type Finding = {
  area: "goal" | "progress" | "experience" | "coverage" | "performance" | "preference" | "plan";
  status: "known" | "inferred" | "unknown"; text: string; evidence: Evidence[];
};
export type Memory = {
  kind: "goal" | "experience" | "performance" | "progress" | "preference" | "plan";
  text: string; evidence: Evidence[]; edited?: boolean; stale?: boolean;
};
export type Assessment = {
  findings: Finding[]; priority: { text: string; reason: string; evidence: Evidence[] };
  question: string | null; memories: Memory[]; reply?: string;
};
export type Prepared = { id: string; name: string; category: string; created: boolean };
export type ProfileRecord = {revision: number; assessment: Assessment | null; updated_at?: string; prepared?: Prepared[]};
export type Reply = { question: string; text: string; correction: boolean };
export type Selection = {index: number; text: string};
export const getRecord = () => request<ProfileRecord>("/intake/record");
export const updateRecord = (revision: number, changes: {index: number; text: string | null}[]) =>
  request<ProfileRecord>("/intake/record", "PATCH", {revision, changes});
export const deleteRecord = (revision: number) =>
  request<ProfileRecord>("/intake/record", "DELETE", {revision});
export const saveRecord = (revision: number, request_id: string, selected: Selection[], assessment: Assessment, arrange?: Arrangement[]) =>
  request<ProfileRecord>("/intake/record", "PUT", {revision, request_id, selected, assessment, arrange});
export const getRecommendations = (mode: ReviewMode) =>
  request<Recommendations>("/intake/recommend", "POST", {mode});
export const getMaterials = () => request<{items: Material[]}>("/intake/catalog");
export const getMaterial = (id: string) => request<MaterialText>("/intake/source/" + encodeURIComponent(id));
