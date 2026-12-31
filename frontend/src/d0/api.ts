export interface Job {
  id: string;
  title: string;
  revision: number;
  submitted: boolean;
}

export interface Snapshot {
  jobs: Job[];
  task: {
    id: string;
    status: "waiting" | "completed" | "conflict";
    job_id: string | null;
  } | null;
  sqlite_version: string;
}

export class RequestError extends Error {
  constructor(message: string, readonly needsRefresh: boolean) {
    super(message);
  }
}

async function request(path = "", method = "GET", body?: object): Promise<Snapshot> {
  const headers = new Headers();
  if (method !== "GET") headers.set("X-InterviewGo", "d0");
  if (body) headers.set("Content-Type", "application/json");

  const response = await fetch("/api/d0" + path, {
    method, headers, cache: "no-store", body: JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const detail = typeof data?.detail === "string"
      ? data.detail
      : `本机服务返回错误（HTTP ${response.status}）`;
    throw new RequestError(detail, response.status === 409 || response.status >= 500);
  }
  return response.json();
}

export const api = {
  read: () => request(),
  start: () => request("/tasks", "POST"),
  resume: (taskId: string, jobId: string) =>
    request(`/tasks/${encodeURIComponent(taskId)}/resume`, "POST", { job_id: jobId }),
  rename: (job: Job, title: string) =>
    request(`/jobs/${encodeURIComponent(job.id)}`, "PATCH", { title, revision: job.revision }),
};
