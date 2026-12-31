// 表格走投递核对。笔记与其余资料保存在同一个「知识文档」里。
export const acceptedFiles = ".xlsx,.xmind,.pdf,.doc,.docx,.md,.txt,.png,.jpg,.jpeg";
export type Category = "resume" | "note" | "material" | "excel";
export type WelcomeFile = {
  id: number;
  file: File;
  category: Category;
  error?: string;
  blocked?: boolean;
  uncertain?: boolean;
};

async function classify(file: File): Promise<Category> {
  const title = file.name.normalize("NFKC").replace(/\.[^.]+$/, "");
  if (/\.xmind$/i.test(file.name)) return "note";
  if (/\.xlsx$/i.test(file.name)) {
    if (/投递|网申|应聘记录|岗位清单|(?:求职|面试|校招|实习|招聘|申请)(?:.*)(?:进度|进展|跟踪|跟进|记录)/.test(title)) return "excel";
    if (/卡|题|学习|笔记|知识|面经|讲义|复盘|八股|复习|问答|背诵|练习|flashcards?|notes?|quiz|anki|study|learning/i.test(title)) return "material";
    return "excel";
  }
  if (/笔记|知识|面经|题库|讲义|复盘|面试题|刷题|错题|八股|(?:^|[^a-z])notes?(?:$|[^a-z])/i.test(title)) return "note";
  if (/岗位描述|职位描述|招聘简章|(?:^|[^a-z])jd(?:$|[^a-z])/i.test(title)) return "material";
  if (/简历|履历|(?:^|[^a-z])(?:résumé|resume|cv)(?:$|[^a-z]|v\d)/i.test(title)) return "resume";
  // 姓名、学校、求职方向组合命名的投递版，单凭学校或公司名不判断。
  const fields = title.split(/[\s_\-—·+【】()]+/).filter(Boolean);
  if (fields.length >= 3 && fields.some(v => /大学|学院|University/i.test(v))
    && fields.some(v => /^[\u3400-\u9fff]{2,4}$/.test(v) && !/大学|学院|实习|校招|招聘/.test(v))
    && /实习|校招|应聘|工程师|开发|算法|产品|运营|分析师|设计师|研究员/.test(title)) return "resume";

  // 只有看不出分类的纯文本文件才在浏览器内读取开头，不上传选段。
  if (/\.(md|txt)$/i.test(file.name)) {
    const text = await file.slice(0, 8192).text().catch(() => "");
    if (/^[#\s*]*(?:个人简历|求职简历|简历|résumé|resume|curriculum vitae)(?:$|[\s:：*])/i.test(text)) return "resume";
    const sections = [
      /教育经历|教育背景|教育信息|\beducation\b/i, /项目经历|项目经验|\bprojects\b/i,
      /实习经历|工作经历|工作经验|\bwork experience\b/i, /求职意向|个人技能|专业技能|\bskills\b/i,
    ].filter(pattern => pattern.test(text));
    if (sections.length >= 3 || (sections.length >= 2 && /邮箱|联系方式|手机号|电话|[\w.]+@[\w.-]+\.\w+/.test(text))) return "resume";
    if (/\.md$/i.test(file.name) || /笔记|知识点|面经|复盘|面试题|错题|刷题/.test(text)) return "note";
  }
  return "material";
}

export async function prepareFile(file: File, id: number): Promise<WelcomeFile> {
  const extension = file.name.match(/\.[^.]+$/)?.[0].toLowerCase();
  const excel = extension === ".xlsx";
  const limit = excel ? 10 : 20;
  const error = !extension || !acceptedFiles.split(",").includes(extension)
    ? "暂不支持这种格式。表格请另存为 .xlsx，文档可转成 PDF 或 TXT。"
    : !file.size ? "文件为空，请换一份。"
    : file.size > limit * 1024 * 1024 ? "超过 " + limit + " MiB，请换一份小些的文件。" : "";
  if (error) return { id, file, category: excel ? "excel" : "material", error, blocked: true };
  return { id, file, category: await classify(file) };
}
