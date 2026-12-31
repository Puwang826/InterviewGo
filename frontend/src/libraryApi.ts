import { type FileItem, request } from "./api";

export const kinds = {resume: "简历", material: "资料", note: "笔记", web: "网页"};
export type Kind = keyof typeof kinds;
export interface Entry {
  id: string; title: string; kind: Kind; revision: number;
  body: string; url: string | null; folder_id: string | null;
  tags: string[]; related: string[]; job_ids: string[]; updated_at: string;
}
export type Folder = {id: string; name: string};
export type Catalog = {scope:string; folders: Folder[]; entries: Entry[]};
export const emptyEntry = (kind: Kind, folder_id: string | null = null): Entry => ({
  id: crypto.randomUUID().replaceAll("-", ""), kind, title:"", revision:0, url:null, body:"",
  folder_id, tags:[], related:[], job_ids:[], updated_at:"",
});

export function mergeFiles(catalog: Catalog, files: FileItem[]) {
  const stored = new Map(catalog.entries.map(entry => [entry.id,entry]));
  return [...catalog.entries.filter(item => item.kind === "note" || item.kind === "web"),
    ...files.map(f => stored.get(f.id) ?? { ...emptyEntry(f.kind), id:f.id, title:f.name, updated_at:f.created_at })
  ].sort((a,b) => b.updated_at.localeCompare(a.updated_at));
}

export type Linked = Pick<Entry, "id" | "title">;
export async function linkedToJob(id: string, files: FileItem[]) {
  const result = await request<{entries:Linked[]}>("/library/linked/"+id);
  const versions = new Map(files.map(f=>[f.id, f.version]));
  return result.entries.map(e=>versions.has(e.id) ? {...e, title:e.title+" · V"+versions.get(e.id)} : e);
}
