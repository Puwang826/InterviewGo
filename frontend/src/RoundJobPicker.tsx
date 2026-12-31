import { useMemo } from "react";
import type { Job } from "./api";
import { Picker } from "./Picker";

const normalize = (s:string) => s.normalize("NFKC").trim().toLowerCase();
type Position = Pick<Job,"id"|"company"|"title"|"url"|"applied_on"> & {status: Job["status"] | "lead"};
const progress = {lead:"公司线索",planned:"待投", submitted:"已投", unknown:"进度未知"};

// 同名且同日才看入口。不展示查询串，也不把链接里的缩写猜成城市。
function origin(job:Position) {
  if (!job.url) return "";
  try {
    const url = new URL(job.url);
    const host = url.hostname.replace(/^www\./,"");
    const code = url.pathname.split("/").filter(s=>/^\d{4,}$/.test(s)).at(-1);
    return code ? "编号 "+(code.length>6 ? "…"+code.slice(-6) : code) : host.length>18 ? host.slice(0,16)+"…" : host;
  } catch { return ""; }
}

export function positions<T extends Position>(jobs:T[]) {
  const names = new Map<string,number>();
  const groups = new Map<string,T[]>();
  const rows = jobs.map(job=>{
    const key = normalize(job.company)+"\n"+normalize(job.title);
    const date = job.applied_on || progress[job.status];
    const group = key+"\n"+date;
    names.set(key,(names.get(key) ?? 0)+1);
    if (!groups.has(group)) groups.set(group,[]);
    groups.get(group)!.push(job);
    return {job,key,date};
  });
  const hints = new Map<string,string>();
  for (const group of groups.values()) {
    if (group.length===1) continue;
    const labels = group.map(origin);
    const counts = new Map<string,number>();
    for (const label of labels) counts.set(label,(counts.get(label) ?? 0)+1);
    group.forEach((job,i)=>{
      const label=labels[i];
      hints.set(job.id,label && counts.get(label)===1 ? label : "记录 "+(i+1));
    });
  }
  return rows.map(({job,key,date})=>{
    const duplicate = names.get(key)!>1;
    const detail = duplicate ? [date,hints.get(job.id)].filter(Boolean).join(" · ") : job.applied_on;
    const label = job.company+" · "+(job.title || "公司线索")+(duplicate ? " · "+detail : "");
    return {job, label, detail, key};
  });
}

export function RoundJobPicker({jobs,id,select}:{
  jobs:Job[]; id:string; select:(id:string)=>void;
}) {
  const rows = useMemo(()=>positions(jobs).map(({job,label,detail})=>({
    value:job.id, company:job.company, label:job.title, selectedLabel:label, detail:detail || undefined,
  })),[jobs]);
  return <label>岗位
    <Picker label="岗位" value={id} onChange={select} options={rows} placeholder="搜索公司或岗位"
      action={{value:"create",label:"添加岗位"}}/>
  </label>;
}
