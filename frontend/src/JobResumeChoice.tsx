import type { FileItem } from "./api";
import { localTime, versionName } from "./Drawer";
import { Picker, type PickerOption } from "./Picker";
import { resumeHints, resumeSeries } from "./resumeHints";

type Props = { files: FileItem[]; value: string; change: (id: string) => void };

export function jobResumeName(files: FileItem[], id?: string | null) {
  if (!id) return "未记录";
  const file = files.find(f => f.kind === "resume" && f.id === id);
  if (!file) return "原版本暂不可用";
  return versionName(file.name, file.version) + (resumeHints(files).get(file.id) ?? "");
}

export function actualResumeHint(files: FileItem[], actual: FileItem) {
  const hint = resumeHints(files).get(actual.id);
  if (hint) return hint.replace(/^ · /, "");
  const latest = files.filter(f => f.kind === "resume" && resumeSeries(f) === resumeSeries(actual))
    .reduce((head,f) => f.version > head.version ? f : head, actual);
  return latest === actual ? "" : "同组最新 " + versionName(latest.name, latest.version);
}

// 同名同版的区分信息仅用于本机选择，投递、对照和备面始终传原件 ID。
export function resumeOptions(files: FileItem[], latestId?: string): PickerOption[] {
  const resumes = files.filter(file => file.kind === "resume");
  const copies = new Map<string, number>();
  const order = new Map<string, number>();
  const heads = new Map<string,FileItem>();
  const identity = (f:FileItem)=>versionName(f.name.normalize("NFKC").trim().toLowerCase(),f.version);
  for (const file of [...resumes].sort((a,b) => a.created_at.localeCompare(b.created_at))) {
    const series=resumeSeries(file);
    if ((heads.get(series)?.version ?? 0)<file.version) heads.set(series,file);
    const key = identity(file);
    const n = (copies.get(key) ?? 0) + 1;
    copies.set(key, n);
    order.set(file.id, n);
  }
  return resumes.map(file => {
    const head = heads.get(resumeSeries(file))!;
    const uploaded = localTime(file.created_at);
    const latest = file.id === latestId;
    const copy = copies.get(identity(file))!>1 && "第 " + order.get(file.id) + " 份";
    const name = Array.from(file.name);
    const short = name.length > 20 ? name.slice(0,8).join("")+"…"+name.slice(-10).join("") : file.name;
    const headName = Array.from(head.name);
    const group = copy && head!==file ? "同组最新 " + versionName(head.name,head.version) : "";
    const brief = group && headName.length>14 ? "同组 …"+versionName(headName.slice(-12).join(""),head.version) : group;
    return {
      value: file.id,
      label: versionName(short, file.version),
      detail: [latest && "最新",copy,brief || uploaded].filter(Boolean).join(" · "),
      keywords: [versionName(file.name,file.version),group,uploaded].filter(Boolean).join(" · "),
      selectedLabel: [latest && "最新", "V"+file.version, copy, short].filter(Boolean).join(" · "),
    };
  });
}

export function JobResumeChoice({ files, value, change }: Props) {
  const resumes = resumeOptions(files);
  if (!resumes.length) return null;
  return <label className="field job-resume-choice">实际使用的简历（选填）
    <Picker label="实际使用的简历" value={value} onChange={change} placeholder="搜索简历或版本"
      options={[
        {value:"", label:"未记录"},
        ...(value && !resumes.some(f => f.value === value)
          ? [{value, label:"原版本暂不可用", disabled:true}] : []),
        ...resumes,
      ]}/>
  </label>;
}
