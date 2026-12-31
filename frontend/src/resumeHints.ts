import type { FileItem } from "./api";
import { localTime, versionName } from "./Drawer";

export const resumeSeries = (item: FileItem) => item.series_id ?? item.name.toLowerCase();

// 只供本机界面区分同名同版的简历。分组标识、同组的其他文件名都不进入请求。
export function resumeHints(files: FileItem[]) {
  const latest = new Map<string, FileItem>();
  const groups = new Map<string, FileItem[]>();
  for (const file of files) {
    if (file.kind !== "resume") continue;
    const series = resumeSeries(file);
    if ((latest.get(series)?.version ?? 0) < file.version) latest.set(series, file);
    const key = versionName(file.name.normalize("NFKC").trim().toLowerCase(), file.version);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(file);
  }
  const hints = new Map<string,string>();
  for (const rows of groups.values()) {
    if (rows.length < 2) continue;
    // 优先用各份简历当前的文件名和版本。仍同名时展示上传时间，区分同秒上传。
    const labels = rows.map(file => {
      const head = latest.get(resumeSeries(file))!;
      return head === file ? "本组最新" : "同组最新 " + versionName(head.name, head.version);
    });
    const times = rows.map(file => localTime(file.created_at));
    const ordered = [...rows].sort((a,b) => a.created_at.localeCompare(b.created_at));
    rows.forEach((file,i) => {
      const parts = [labels[i]];
      if (labels.indexOf(labels[i]) !== labels.lastIndexOf(labels[i])) {
        parts.push(times[i] + " 上传");
        if (times.indexOf(times[i]) !== times.lastIndexOf(times[i])) {
          parts.push(file.size.toLocaleString("zh-CN") + " 字节", "第 " + (ordered.indexOf(file) + 1) + " 份");
        }
      }
      hints.set(file.id, " · " + parts.join(" · "));
    });
  }
  return hints;
}
