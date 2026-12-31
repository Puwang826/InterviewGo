export interface Profile {
  id: number;
  name: string;
  provider: string;
  base_url: string;
  model: string;
  revision: number;
  has_key: boolean;
  persistent: boolean;
}

export interface Preset {
  id: string;
  name: string;
  base_url: string;
  model: string;
  key_url: string;
  hint: string;
  review: string | null;
}

export type AgentMode = "auto" | "ask" | "local" | "custom";
export type AccessChoice = Exclude<AgentMode, "custom">;

export interface Settings {
  agent_mode?: AgentMode;
  permission_revision?: number;
  model_revision?: number;
  profile: Profile | null;
  profiles: Profile[];
  presets: Preset[];
  can_store_key: boolean;
}

export interface Job {
  id: string;
  company: string;
  title: string;
  revision: number;
  submitted: boolean;
  status: "submitted" | "unknown" | "planned";
  stage?: "active" | "draft";
  url: string | null;
  applied_on: string | null;
  resume_id?: string | null;
}

type ExportScope = { scope: "all" } | {
  scope: "filtered";
  query: string;
  status: "all" | Job["status"];
};

export type FileKind = "resume" | "material";
export interface FileItem {
  id: string;
  series_id?: string | null;
  kind: FileKind;
  name: string;
  size: number;
  version: number;
  created_at: string;
}

export interface ImportSummary {
  id: string;
  name: string;
  sheet: string | null;
  revision: number;
  total: number;
  saved: number;
  skipped?: number;
}

// 首页只取定位所需的摘要，详情和正文随用户打开目标后再读取。
export interface RecentItem {
  kind: "job" | "file" | "project" | "question";
  id: string;
  title: string;
  subtitle: string;
  at: string;
  question_id?: string | null;
  revision?: number | null;
}

export interface WorkspaceData {
  jobs: Job[];
  leads: { id: string; company: string; url: string | null }[];
  imports: ImportSummary[];
  files: FileItem[];
  task: {
    id: string;
    status: "waiting" | "completed" | "needs_input" | "failed" | "cancelled" | "conflict" | "running";
    message: string;
    choices: (Job & { source?: string })[];
    resume_id?: string;
    new_job?: Pick<Job, "company" | "title" | "applied_on" | "url"> | null;
    job: Job | null;
  } | null;
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) {
    super(message);
  }
}

export type ModelUsage = { input_tokens?: number | null; output_tokens?: number | null };
export function withUsage(detail: string, usage?: ModelUsage) {
  const input = usage?.input_tokens, output = usage?.output_tokens;
  const known = [
    Number.isSafeInteger(input) && `输入 ${input}`,
    Number.isSafeInteger(output) && `输出 ${output}`,
  ].filter(Boolean);
  return known.length ? detail + " 本次调用" + known.join("、") + " tokens。" : detail;
}

async function requestResponse(path: string, method: string, data?: object, signal?: AbortSignal) {
  const headers = new Headers();
  if (method !== "GET") headers.set("X-InterviewGo", "d1");
  if (data && !(data instanceof FormData)) headers.set("Content-Type", "application/json");
  const response = await fetch("/api/v1" + path, {
    method, headers, signal, cache: "no-store", redirect: "error",
    body: data instanceof FormData ? data : JSON.stringify(data),
  });
  if (!response.ok) {
    const value = await response.json().catch(() => null);
    const detail = typeof value?.detail === "string" ? value.detail : "本机服务未返回有效结果。";
    throw new ApiError(
      value?.model_error ? withUsage(detail, value.usage) : detail,
      response.status,
      typeof value?.code === "string" ? value.code : undefined,
    );
  }
  return response;
}

export async function request<T>(path: string, method = "GET", data?: object, signal?: AbortSignal): Promise<T> {
  const response = await requestResponse(path, method, data, signal);
  const value = await response.json().catch(() => null);
  // 请求可能已送达。按没有收到回执处理，让各业务入口提示核对，禁止自动重试。
  if (!value) throw new TypeError("本机服务未返回完整结果。");
  return value;
}

async function exportExcel(scope: ExportScope, signal: AbortSignal) {
  const response = await requestResponse("/exports/excel", "POST", scope, signal);
  const count = Number(response.headers.get("X-InterviewGo-Job-Count"));
  const file = await response.blob();
  if (!Number.isSafeInteger(count) || count < 1 || !file.size ||
      !file.type.startsWith("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")) {
    throw new ApiError("未收到有效的 Excel 文件，请刷新工作台后重试。", response.status);
  }
  const encoded = response.headers.get("Content-Disposition")?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const filename = encoded ? decodeURIComponent(encoded) : "投递记录.xlsx";
  const importLimit = response.headers.get("X-InterviewGo-Import-Limit") === "1";
  return { file, filename, count, importLimit };
}

export function errorMessage(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback;
}

type ModelInput = Omit<Profile, "has_key" | "id"> & { api_key: string | null; profile_id: number | null };
const jobPath = (id: string) => "/jobs/" + encodeURIComponent(id);
const taskPath = (id: string) => "/intake/" + encodeURIComponent(id);

export const api = {
  settings: () => request<Settings>("/settings"),
  permissions: (settings:Settings, mode:AccessChoice) => request<Settings>("/settings/permissions", "POST", {
    mode, revision:settings.permission_revision, model_revision:settings.model_revision, confirm:true,
  }),
  save: (data: ModelInput) => request<Settings>("/settings", "PUT", data),
  forget: (id: number, revision: number) =>
    request<Settings>("/settings/key/" + revision + "?profile_id=" + id, "DELETE"),
  activate: (id: number, revision: number) =>
    request<Settings>("/settings/profiles/" + id + "/activate", "POST", { revision }),
  remove: (id: number, revision: number) =>
    request<Settings>("/settings/profiles/" + id + "?revision=" + revision, "DELETE"),
  test: (data: ModelInput) => request<{ message: string }>("/settings/test", "POST", data),
  workspace: () => request<WorkspaceData>("/workspace"),
  recent: () => request<{ items: RecentItem[] }>("/workspace/recent"),
  exportExcel,
  submit: (task_id: string, text: string, revision: number) =>
    request<WorkspaceData>("/intake", "POST", { task_id, text, revision }),
  choose: (id: string, job_id: string) =>
    request<WorkspaceData>(taskPath(id) + "/choose", "POST", { job_id }),
  cancel: (id: string) => request<WorkspaceData>(taskPath(id) + "/cancel", "POST"),
  add: (company: string, title: string, applied_on: string | null, resume_id?: string) =>
    request<WorkspaceData>("/jobs", "POST", { operation_id: crypto.randomUUID(), company, title, applied_on, resume_id }),
  updateJob: (job: Job, fields: Pick<Job, "company" | "title" | "status" | "applied_on" | "url" | "resume_id">) =>
    request<WorkspaceData>(jobPath(job.id), "PATCH", { ...fields, revision: job.revision }),
  upload(kind: FileKind, file: File, previousId?: string) {
    const form = new FormData();
    form.append("kind", kind);
    if (kind === "resume") {
      if (previousId) form.append("previous_id",previousId);
      else form.append("new_series","true");
    }
    form.append("file", file);
    return request<WorkspaceData>("/files", "POST", form);
  },
  download: (id: string) => "/api/v1/files/" + encodeURIComponent(id),
};

export function parseAddress(value: string) {
  try {
    if (/[{}\s?#]/.test(value)) return null;
    const url = new URL(value);
    if (url.username || url.password) return null;
    const local = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
    if (url.protocol !== "https:" && !(url.protocol === "http:" && local)) return null;
    return { local, host: url.host };
  } catch {
    return null;
  }
}
