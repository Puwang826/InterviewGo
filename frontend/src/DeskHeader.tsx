import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { Icon } from "./ui";
import { FeedbackLinks } from "./Feedback";
import "./DeskHeader.css";

export type Section = "home" | "jobs" | "files" | "prep" | "history" | "interviews";

interface DeskHeaderProps {
  section: Section;
  navigate: (to: Section) => void;
  onSettings: () => void;
  onPair: () => void;
  onKnowledge: () => void;
  onControl: () => void;
  onWelcome?: () => void;
  refresh: () => void;
  disabled: boolean;
  arrange: () => void;
  overview: () => void;
  onImport: () => void;
  arranging: boolean;
}

export function DeskHeader({ section, navigate, onSettings, onPair, onKnowledge, onControl, onWelcome, refresh, disabled, arranging, arrange, overview, onImport }: DeskHeaderProps) {
  const [start, setStart] = useState<"first" | "last" | null>(null);
  const open = start !== null && !disabled;
  const tools = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (disabled) {
      setStart(null);
      return;
    }
    if (!start) return;
    menu.current?.querySelector<HTMLButtonElement>(`button:${start}-child`)?.focus();
    function dismissOutside(event: Event) {
      if (!tools.current?.contains(event.target as Node)) setStart(null);
    }
    document.addEventListener("pointerdown", dismissOutside, true);
    document.addEventListener("focusin", dismissOutside);
    return () => {
      document.removeEventListener("pointerdown", dismissOutside, true);
      document.removeEventListener("focusin", dismissOutside);
    };
  }, [start, disabled]);

  function closeMenu() {
    setStart(null);
    // 弹窗打开前还原焦点，关闭弹窗后浏览器才能回到仍在页面上的按钮。
    trigger.current?.focus();
  }

  function handleKeys(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape" && open) {
      event.preventDefault();
      closeMenu();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const down = event.key === "ArrowDown";
      const items = Array.from(menu.current?.querySelectorAll<HTMLElement>("button, a") ?? []);
      const index = items.findIndex(item => item === event.target);
      if (!items.length) setStart(down ? "first" : "last");
      else if (index < 0) items[down ? 0 : items.length - 1].focus();
      else items[(index + (down ? 1 : -1) + items.length) % items.length].focus();
    }
  }

  return (
    <header className="desk-header">
      <button type="button" className="desk-brand" aria-label="回到首页" title="回到首页"
        aria-current={section === "home" ? "page" : undefined} disabled={disabled}
        onClick={() => navigate("home")}>
        <span>InterviewGo</span>
      </button>
      <div className="desk-tools">
        {section==="home" && <button type="button" className="desk-arrange" disabled={disabled}
          aria-pressed={arranging} onClick={arrange}>
          <svg width="17" height="17" viewBox="0 0 24 24" stroke="currentColor" fill="none" aria-hidden>
            <path d="M3 7h4m4 0h10M3 17h10m4 0h4"/><circle cx="9" cy="7" r="2.3"/><circle cx="15" cy="17" r="2.3"/>
          </svg>布置桌面
        </button>}
        <button type="button" aria-label="最近记录" title="最近记录"
          aria-current={section === "history" ? "page" : undefined}
          disabled={disabled} onClick={() => navigate("history")}>
          <Icon name="history" size={19} />
        </button>
        <div ref={tools} className="desk-more" onKeyDown={handleKeys}>
          <button type="button" ref={trigger} aria-label="更多" title="更多"
            aria-expanded={open} aria-controls={open ? menuId : undefined}
            disabled={disabled} onClick={() => setStart(open ? null : "first")}>
            <svg width="20" height="20" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
              <circle cx="4" cy="10" r="1.4" />
              <circle cx="10" cy="10" r="1.4" />
              <circle cx="16" cy="10" r="1.4" />
            </svg>
          </button>
          {open && (
            <div className="desk-more-list" id={menuId} ref={menu} role="group" aria-label="工作台选项">
              <button type="button" onClick={() => { closeMenu(); overview(); }}>
                <Icon name="calendar" size={16}/>今日计划
              </button>
              <button type="button" onClick={() => { closeMenu(); onImport(); }}>
                <Icon name="upload" size={16}/>导入资料
              </button>
              <button type="button" onClick={() => { closeMenu(); onKnowledge(); }}>
                <Icon name="chat" size={16} />Agent 对我的了解
              </button>
              <button type="button" onClick={() => { closeMenu(); onControl(); }}>
                <Icon name="lock" size={16} />助手权限与记忆
              </button>
              <button type="button" onClick={() => { closeMenu(); onSettings(); }}>
                <Icon name="settings" size={16} />模型设置
              </button>
              <button type="button" onClick={() => { closeMenu(); onPair(); }}>
                <Icon name="link" size={16} />浏览器插件
              </button>
              {onWelcome && <button type="button" onClick={() => { closeMenu(); onWelcome(); }}>
                <Icon name="compass" size={16} />开始引导
              </button>}
              <FeedbackLinks onOpen={closeMenu} />
              <button type="button" onClick={() => { closeMenu(); refresh(); }}>
                <Icon name="refresh" size={16} />刷新工作台
              </button>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
