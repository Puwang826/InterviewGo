import { request, type FileItem } from "./api";
import type { Insight } from "./interviewApi";

export type Source = {
  id:string; kind:string; text:string;
  resume_id?:string; resume_label?:string; resume_version?:number;
  library_id?:string; library_revision?:number; library_title?:string; library_file?:boolean;
  library_url?:string; link_only?:boolean; unavailable?:boolean;
};
export type Evidence = {source:string; quote:string};
export type InsightKind = "context"|"contribution"|"detail"|"team"|"idea"|"inference"|"open";
export type EntryFact = {
  id:string; kind:InsightKind; text:string; evidence:Evidence[]; corrected?:boolean;
};
export type EntrySuggestion = {id:string; text:string; reason:string; next:string; evidence:Evidence[]};
export type Understanding = {facts:EntryFact[]; suggestions:EntrySuggestion[]; resolved?:EntrySuggestion[]; updated_at?:string};
export type MemoryKind = "personal"|"team"|"idea"|"difficulty"|"method"|"preference"|"episode";
export type MemoryChange = "correct"|"resolve"|"disable"|"delete";
// 仅跨轮查询和本题预览附带完整的轮次信息，单轮日记内的片段不一定有。
export type ReviewInsight = Required<Insight>;
type Adopted = {text:string; turn_id:string} & (
  {kind:MemoryKind; effect:"personal"|"team"|"idea"|"followup"|"personalize"} |
  ({effect:"review"} & Pick<ReviewInsight, "kind"|"label"|"round_id"|"created_at">)
);
export type Fragment = {
  id:string; turn_id:string; kind:MemoryKind; text:string; active:boolean; created_at:string;
  status:"active"|"unavailable"|"disable"|"resolve"|"correct";
};
export type Hypothesis = {
  status:"active"|"withdrawn"|"invalidated"|"confirmed"; statement:string;
  evidence:{kind:MemoryKind; text:string; turn_id:string}[];
};
export type MemoryResult = {status:"saved"|"already_applied"|"no_change"; added:number; changed:number};
export type Receipt = {
  operation_id:string; project_id:string; prior_calls?:number; status:"saved"|"unknown"|"no_change";
  calls:{id:string; stage:"memory"|"discussion"|"coach_memory"|"coach_practice"|LearningMode|Action["mode"]; received_at:string|null;
    input_tokens:number|null; output_tokens:number|null}[];
};
export type ReceiptSummary = Pick<Receipt, "operation_id"|"status"> & {
  question_id:string|null; created_at:string;
};
export type Turn = {
  id:string; role:"user"|"assistant"; text:string; created_at:string;
  source_unavailable?:boolean;
  ordinal?:number;
  style:string; used_memory:string|null;
  sent_count?:number; adopted_count?:number;
  adopted?:Adopted[];
};
export type Answer = {
  id:string; text:string; created_at:string; evidence:Evidence[]; needs_review?:boolean;
  edited?:boolean; draft_evidence?:Evidence[];
};
export type Memory = {id:string; turn_id:string; text:string; active:boolean; created_at:string};
export type Question = {
  id:string; topic:string; text:string; kind:"experience"|"scenario"|"custom";
  depth:"overview"|"explain"|"deep"|null; reason:string; criteria:string;
  evidence:Evidence[]; turns:Turn[]; memories:Memory[]; answers:Answer[]; draft:Answer|null;
  fragments?:Fragment[]; blocked_turns?:string[]; hypothesis?:Hypothesis|null;
  unprocessed?:{id:string; turn_id:string; text:string}[];
};
export type Project = {
  id:string; name:string; category:string; revision:number; updated_at:string;
  resume_label:string|null; resume_id:string|null;
  sources:Source[]; interview:Turn[]; questions:Question[]; current_id:string|null;
  understanding?:Understanding|null; summary_updated?:boolean;
  memory_result?:MemoryResult; last_experience_request?:string;
};
export type Entry = { category:string; name:string; project:string; reuse_id?:string; reuse_revision?:number };
export type Candidate = Entry & { existing_id:string|null };
export type Selection = {
  text:string; items:Candidate[]; latest_versions?:Record<string,number>; overlaps?:Record<number,string[]>;
};
export type SavedEntry = Omit<Entry, "project"> & { id:string; created:boolean };
export type ReferenceChoice = {
  source_ids?: string[]; include_context?: boolean; source_excerpt?: string;
  added_reference_id?:string;
};
export type SummaryChoice = ReferenceChoice & {
  history_ids?:string[]; summary_assistant_ids?:string[];
};
export type Action = SummaryChoice & {
  previous_answer_id?:string;
  mode:"prep_chat"|"prep_interview"|"prep_checklist"|"prep_discuss"|"prep_answer";
  question_id?:string; goal?:string; style?:"try"|"explain"|"followup"|"together";
  message?:string; use_memory?:boolean; use_history?:boolean; materials_only?:boolean;
  with_experience?:boolean; memory_only?:boolean;
  summarize?:boolean;
  review_ids?:string[];
  personalize?:boolean; allow_hypothesis?:boolean;
  lookup_request_id?:string;
};
export type Preview = {
  summary_scope?:{context:boolean;rows:{id:string;turn_id:string;question_id:string|null;kind:string}[]};
  previous_answer?:string;
  needs_selection?:boolean;
  over_limit?:boolean;
  token:string; request_id:string; host:string; model:string; characters:number; max_tokens:number;
  timeout_seconds?:number;
  sources:Source[]; goal?:string; question?:string; message?:string; style?:string; memory_id?:string;
  category?:string; name?:string; questions?:string[]; has_draft?:boolean;
  understanding?:{facts:Omit<EntryFact,"id">[]; suggestions:Omit<EntrySuggestion,"id">[];
    resolved?:Omit<EntrySuggestion,"id">[]};
  experience?:Source[]; max_calls?:number; partial?:boolean;
  reviews?:ReviewInsight[];
  hypothesis_allowed?:boolean; prior_hypothesis?:string;
  prior_calls?:number;
};
export type LearningMode = "organize"|"reflect"|"practice";
export type LearningTask = {question_id:string; mode:LearningMode; goal?:string};
export type LearningEvidence = {text:string; kind:MemoryKind; at:string; turn_id:string};
export type LearningInsight = {
  id:string; revision:number; level:"topic"|"pattern"|"profile"; text:string; evidence:LearningEvidence[];
};
export type LearningState = {pending:number; changed:number; insights:LearningInsight[]};
export type LearningPreview = Pick<Preview,"token"|"request_id"|"host"|"model"|"characters"|"max_tokens"> & {
  max_calls:number; sources:{kind:string; text:string}[];
};
export type LearningResult = {message:string; evidence:LearningEvidence[]};
export type RetireInsight = {
  question_id:string; id:string; insight_revision:number; action:"disable"|"delete";
};
export type Command = {
  op:"supplement"|"amend"|"remove"|"link"|"revise_fact"|"dismiss"|"restore_tip"|"question"|"select"|"memory"|"correct"|"resolve"|"confirm"|"discard"|"fragment"|"withdraw"|"revise_answer";
  answer_id?:string;
  library_id?:string; library_revision?:number; library_file?:boolean; insight_id?:string; insight_kind?:InsightKind;
  question_id?:string; source_id?:string; turn_id?:string; memory_id?:string; text?:string;
  kind?:"supplement"|"jd"|"experience"; action?:MemoryChange; new_kind?:MemoryKind; reviewed_draft_id?:string;
};
export type Recent = Pick<Project, "id"|"name"|"category"|"revision"|"updated_at"|"resume_label"|"resume_id"|"current_id"> & {
  latest_resume_id?:string|null;
  title:string|null; topic:string|null; count:number; discussed:number; organized:number;
  last_turn:string|null; has_draft:boolean; saved_answer:string|null;
};
export type DirectoryTitles = Pick<Project, "id"|"revision"> & {
  questions: Pick<Question,"id"|"text">[]; materials: {id:string; title:string}[];
};
export type DirectoryTarget = {questionId?:string; materialId?:string};

const path = (id:string) => "/prep/" + encodeURIComponent(id);
export const prep = {
  documentPreview(p:Project, file:File, signal?:AbortSignal) {
    const form = new FormData();
    form.append("file", file);
    return request<{text:string; fingerprint:string; existing:FileItem|null}>(
      path(p.id)+"/document/preview", "POST", form, signal);
  },
  linkDocument(p:Project, file:File, fingerprint:string, text:string, operationId:string) {
    const form = new FormData();
    form.append("file", file);
    form.append("revision", String(p.revision));
    form.append("operation_id", operationId);
    form.append("fingerprint", fingerprint);
    form.append("text", text);
    return request<{project:Project; file:FileItem}>(path(p.id)+"/document/link", "POST", form);
  },
  reviews: (signal:AbortSignal) => request<ReviewInsight[]>("/interviews/insights", "GET", undefined, signal),
  recent: () => request<{items:Recent[];categories:string[]}>("/prep"),
  directory: (ids:string[], signal:AbortSignal) =>
    request<{items:DirectoryTitles[]}>("/prep/directory", "POST", {ids}, signal),
  read: (id:string) => request<Project>(path(id)),
  candidates: (id:string, signal:AbortSignal) => request<Selection>(
    "/prep/resume/" + encodeURIComponent(id) + "/entries", "GET", undefined, signal),
  add: (items:Entry[], resume_id?:string) => request<{items:SavedEntry[]}>("/prep/entries", "POST",
    {operation_id:crypto.randomUUID(), resume_id, items}),
  organize: (item:Recent, name:string, category:string) => request<Project>(path(item.id) + "/organize", "POST",
    {operation_id:crypto.randomUUID(), revision:item.revision, name, category}),
  category: (name:string, previous?:string) => request<{categories:string[]}>("/prep/categories", "POST",
    {operation_id:crypto.randomUUID(), name, previous}),
  edit: (p:Project, command:Command) => request<Project>(path(p.id) + "/edit", "POST",
    {revision:p.revision, operation_id:crypto.randomUUID(), ...command}),
  preview: (p:Project, action:Action, signal?:AbortSignal) => request<Preview>(path(p.id) + "/preview", "POST",
    {revision:p.revision,...action}, signal),
  run: (p:Project, action:Action, preview:Preview, signal?:AbortSignal) => request<Project>(path(p.id) + "/run", "POST",
    {revision:p.revision,...action, confirm:true, token:preview.token, request_id:preview.request_id}, signal),
  learning: (p:Project, question:string, signal:AbortSignal) =>
    request<LearningState>(path(p.id) + "/learning/" + encodeURIComponent(question), "GET", undefined, signal),
  previewLearning: (p:Project, task:LearningTask) =>
    request<LearningPreview>(path(p.id) + "/learning/preview", "POST", {revision:p.revision, ...task}),
  runLearning: (p:Project, task:LearningTask, preview:LearningPreview, signal:AbortSignal) =>
    request<Project & {learning_result?:LearningResult; last_experience_request:string}>(
      path(p.id) + "/learning/run", "POST",
      {revision:p.revision, ...task, confirm:true, token:preview.token, request_id:preview.request_id}, signal),
  retireInsight: (p:Project, change:RetireInsight) => request<Project>(path(p.id) + "/learning/retire", "POST",
    {revision:p.revision, ...change, operation_id:crypto.randomUUID()}),
  revoke: (p:Project, preview:Pick<Preview,"token"|"request_id">) => request<{revoked:true}>(path(p.id) + "/revoke", "POST",
    {token:preview.token, request_id:preview.request_id}),
  receipt: (p:Project, id:string) => request<Receipt>(path(p.id) + "/receipt/" + encodeURIComponent(id)),
  receipts: (p:Project) => request<{items:ReceiptSummary[]}>(path(p.id) + "/receipts"),
};
