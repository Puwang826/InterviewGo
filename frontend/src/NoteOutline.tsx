import {useId, useState} from "react";
import {errorMessage, parseAddress, request, type Profile} from "./api";
import {Notice} from "./ui";

interface Props {
  profile: Profile;
  body: string;
  apply: (body:string) => void;
  pending: (value:boolean) => void;
}

// 助手只提议在哪一段前加标题。正文、缩进及段间换行始终取自本机的编辑稿。
export function addHeadings(original:string, headings:{start:number;heading:string}[]) {
  // 只分离开头的空白行。首行的空格和制表符属于原文，不能移到标题前。
  const prefix = original.match(/^(?:[ \t]*\r?\n)*/)?.[0] ?? "";
  const suffix = original.match(/\s*$/)?.[0] ?? "";
  const parts = original.slice(prefix.length).trimEnd().split(/(\r?\n(?:[ \t]*\r?\n)+)/);
  const nl = original.includes("\r\n") ? "\r\n" : "\n";
  for (const {start,heading} of headings) {
    const index=(start-1)*2;
    if (!Number.isInteger(start) || parts[index] === undefined) throw new Error();
    parts[index]="## "+heading+nl+nl+parts[index];
  }
  return prefix+parts.join("")+suffix;
}

export function NoteOutline({profile,body,apply,pending}:Props) {
  const picker = useId();
  const [error,setError]=useState("");
  const [draft,setDraft]=useState<{original:string; revised:string}>();
  const [working,setWorking]=useState(false);
  const long = body.trim().length > 12000;
  const codeBlock = /^(?:\s*\x60{3}|\s*~~~)/m.test(body);
  const valid = !!body.trim() && !long && !codeBlock;

  async function suggest() {
    if(!valid || working) return;
    pending(true);setWorking(true);setError("");setDraft(undefined);
    try {
      const result=await request<{sections:{start:number;heading:string}[]}>("/library/outline","POST",{
        request_id:crypto.randomUUID(),model_revision:profile.revision,confirm:true,text:body,
      });
      setDraft({original:body,revised:addHeadings(body,result.sections)});
    } catch(e) {
      setError(errorMessage(e,"没有收到有效的建议，可能已计费。未自动重试，请先核对用量。"));
    } finally {pending(false);setWorking(false);}
  }

  async function read(file?:File) {
    if(!file) return;
    setError("");
    if(!/\.(md|txt)$/i.test(file.name) || file.size>192000) {setError("请选 4.8 万字以内的 UTF-8 Markdown 或 TXT。");return;}
    pending(true);
    try {
      const text=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());
      if(text.length>48000 || text.includes("\0")) throw new Error();
      apply(text);
    } catch {setError("无法完整读取，请核对 UTF-8 编码和 4.8 万字上限。");}
    finally {pending(false);}
  }

  return <div className="note-outline">
    {!body && <>
      <input type="file" id={picker} hidden accept=".md,.txt"
        onChange={event=>{void read(event.target.files?.[0]); event.target.value="";}}/>
      <button type="button" className="quiet" onClick={()=>document.getElementById(picker)?.click()}>从本机读取一份笔记</button>
      <p className="hint">保存到资料库时，原文件保持不变。</p>
    </>}
    {error && <Notice error>{error}</Notice>}
    {!!body && <details><summary>让助手为笔记分节</summary>
      <p>仅将上方正文（约 {body.trim().length} 字）交给 {parseAddress(profile.base_url)?.host} 的 {profile.model}。调用一次，预计数十秒，最多输出 768 tokens，可能计费。助手建议小标题，本机保留原文和段落顺序。</p>
      {(long || codeBlock) && <p>当前支持 1.2 万字以内、不含代码围栏的正文。长笔记或代码可手工整理。</p>}
      <button disabled={!valid || working} onClick={suggest}>{working?"整理中…":"同意并建议分节"}</button>
      {draft && draft.original===body && <>
        <p className="raw-description">{draft.revised}</p>
        <button disabled={draft.revised.length>48000} onClick={()=>{apply(draft.revised);setDraft(undefined);}}>带入分节稿，暂不保存</button>
      </>}
    </details>}
  </div>;
}
