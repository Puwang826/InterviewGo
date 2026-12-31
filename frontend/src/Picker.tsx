import { useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "./ui";
import "./Picker.css";

export type PickerOption = {
  value: string;
  label: string;
  detail?: string;
  selectedLabel?: string;
  keywords?: string;
  disabled?: boolean;
  company?: string;
};

type Props = {
  label: string;
  value: string;
  options: PickerOption[];
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  searchable?: boolean;
  allowCustom?: boolean;
  maxLength?: number;
  action?: PickerOption;
};

const normalize = (s:string) => s.normalize("NFKC").toLowerCase().trim();
const description = (o:PickerOption)=>o.keywords || [o.company,o.label,o.detail].filter(Boolean).join(" · ");

// 长文件名、题目及列名的区别常在末尾。完整文字保留在搜索和悬停提示中。
function caption(label:string) {
  if (label.length <= 36) return label;
  const chars=Array.from(label);
  return chars.slice(0,20).join("")+"…"+chars.slice(-12).join("");
}

// 浮层留在所属 dialog 的模态层内，避开表格、抽屉及滚动面板的裁剪。
function place(field: HTMLInputElement, menu: HTMLDivElement) {
  const rect = field.getBoundingClientRect();
  const viewport = window.visualViewport;
  const top = viewport?.offsetTop ?? 0;
  const left = viewport?.offsetLeft ?? 0;
  const bottom = top + (viewport?.height ?? window.innerHeight);
  const right = left + (viewport?.width ?? document.documentElement.clientWidth);
  const width = Math.min(Math.max(240, rect.width), right - left - 16);
  const above = rect.top - top - 13;
  const below = bottom - rect.bottom - 13;
  const up = below < 240 && above > below;
  Object.assign(menu.style, {
    width: width + "px",
    left: Math.max(left+8, Math.min(rect.left, right-width-8)) + "px",
    top: up ? "auto" : rect.bottom+5 + "px",
    bottom: up ? document.documentElement.clientHeight-rect.top+5 + "px" : "auto",
    maxHeight: Math.min(278, up ? above : below) + "px",
  });
}

export function Picker({ label, value, options, onChange, placeholder, className, disabled,
  searchable=true, allowCustom=false, maxLength, action }: Props) {
  const menu = useId();
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [query, search] = useState<string|null>(null);
  const [active, highlight] = useState(-1);
  const open = query!==null && !disabled;
  const selected = action?.value===value ? action : options.find(o=>o.value===value);
  const display = allowCustom ? value : selected?.selectedLabel ?? caption(selected?.label ?? "");
  const words = normalize(query ?? "").split(/\s+/);
  const matches = !words[0] ? options : options.filter(o => {
    const key = normalize([o.company,o.label,o.detail,o.keywords,o.selectedLabel].join(" "));
    return words.every(word=>key.includes(word));
  });
  const rows = action ? [...matches,action] : matches;
  const index = rows[active]?.disabled || active>=rows.length ? -1 : active;
  const visible = open && (!allowCustom || rows.length>0);
  const optionId = (i:number) => menu+"-"+i;
  function expand() {
    if (open || input.current?.matches(":disabled")) return;
    search("");
    highlight(allowCustom ? -1 : selected && !selected.disabled ? (action===selected ? options.length : options.indexOf(selected)) : options.findIndex(o=>!o.disabled));
  }
  function commit(row:PickerOption) {
    if (row.disabled || input.current?.matches(":disabled")) return;
    search(null);
    if (row.value!==value) onChange(row.value);
  }
  useLayoutEffect(()=>{
    const box = list.current, field = input.current;
    if (!visible || !box || !field) return;
    const position=(event?:Event)=>{
      if (event?.target!==box) place(field,box);
    };
    position();
    const viewport=window.visualViewport;
    window.addEventListener("scroll",position,true);
    window.addEventListener("resize",position);
    viewport?.addEventListener("resize",position);
    viewport?.addEventListener("scroll",position);
    return ()=>{
      window.removeEventListener("scroll",position,true);
      window.removeEventListener("resize",position);
      viewport?.removeEventListener("resize",position);
      viewport?.removeEventListener("scroll",position);
    };
  },[visible]);
  useLayoutEffect(()=>{
    const box=list.current;
    if (!box) return;
    const item=box.querySelector<HTMLElement>("[data-current]");
    if (!item || item.classList.contains("picker-action")) { box.scrollTop=0; return; }
    const bottom=item.offsetTop+item.offsetHeight;
    const height=box.clientHeight-(box.querySelector<HTMLElement>(".picker-action")?.offsetHeight ?? 0);
    if (item.offsetTop<box.scrollTop) box.scrollTop=item.offsetTop;
    else if (bottom>box.scrollTop+height) box.scrollTop=bottom-height;
  },[visible,query,index]);

  return <span className={"picker"+(className ? " "+className : "")}>
    <input ref={input} role="combobox" autoComplete="off" aria-label={label} data-value={value}
      aria-autocomplete={searchable ? "list" : "none"} aria-expanded={visible}
      aria-controls={visible ? menu : undefined}
      aria-activedescendant={visible && index>=0 ? optionId(index) : undefined}
      disabled={disabled} readOnly={!searchable} maxLength={maxLength}
      placeholder={placeholder ?? ("搜索"+label)}
      title={open ? undefined : selected ? description(selected) : display}
      value={open && searchable && !allowCustom ? query : display}
      onFocus={expand} onClick={expand} onBlur={()=>search(null)}
      onChange={event=>{
        const text=event.target.value;
        search(text);
        highlight(allowCustom ? -1 : 0);
        if (allowCustom) onChange(text);
      }}
      onKeyDown={e=>{
        if (e.nativeEvent.isComposing || e.keyCode===229) return;
        if (e.key==="ArrowDown" || e.key==="ArrowUp") {
          e.preventDefault();
          if (!open) { expand(); return; }
          const step=e.key==="ArrowDown" ? 1 : -1;
          let i=index<0 && step<0 ? 0 : index;
          for (let n=0; n<rows.length; n++) {
            i=(i+step+rows.length)%rows.length;
            if (!rows[i].disabled) { highlight(i); break; }
          }
        } else if (e.key==="Enter") {
          if (allowCustom && (!visible || index<0)) { search(null); return; }
          e.preventDefault();
          if (!open) expand();
          else if (index>=0) commit(rows[index]);
        } else if (open && e.key==="Escape") {
          e.preventDefault(); e.stopPropagation(); search(null);
        } else if (!open && !allowCustom && !e.ctrlKey && !e.metaKey && e.key.length===1) e.currentTarget.select();
      }}/>
    <span className="picker-toggle" aria-hidden="true" onMouseDown={e=>e.preventDefault()} onClick={e=>{
      e.preventDefault();
      if (visible) search(null);
      else { input.current?.focus(); expand(); }
    }}><Icon name="chevron" size={16}/></span>
    {visible && input.current && createPortal(
      <div className="picker-list" role="listbox" ref={list} id={menu} aria-label={"可选"+label}
        onMouseDown={e=>e.preventDefault()} onClick={e=>e.stopPropagation()}>
        {!matches.length && <div className="picker-empty">没有匹配项</div>}
        {rows.map((row,i)=><div key={row.value} role="option" id={optionId(i)}
          className={row===action ? "picker-action" : undefined}
          data-value={row.value} data-current={i===index || undefined}
          aria-selected={value===row.value} aria-disabled={row.disabled}
          title={description(row)}
          onClick={()=>commit(row)}>
          {row===action && <Icon name="plus" size={16}/>}
          {row.company ? <span className="picker-job"><strong>{row.company}</strong><span>{row.label}</span></span>
            : <span className="picker-primary">{caption(row.label)}</span>}
          {row.detail && <span className="picker-detail">{row.detail}</span>}
          {value===row.value && row!==action && <Icon name="check" size={15}/>}
        </div>)}
      </div>, input.current.closest("dialog") ?? document.body)}
  </span>;
}
