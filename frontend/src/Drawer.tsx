import { type ReactNode, useEffect, useRef } from "react";
import { Icon } from "./ui";
import "./WorkPanel.css";

type Props = {
  children: ReactNode;
  title: string;
  subtitle?: string;
  close: () => void;
  locked?: boolean;
  paper?: boolean;
};

export function Drawer({ title, subtitle, children, close, locked, paper }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const current = ref.current!;
    // 书桌上的文档编辑留在资料夹内。授权及不可逆操作仍使用各自的模态确认。
    if (current.closest(".open-desk .desk-files")) current.show();
    else current.showModal();
    return () => current.close();
  }, []);
  return (
    <dialog ref={ref} className={paper ? "work-panel work-paper" : "work-panel"} aria-label={title} onCancel={e => {
      e.preventDefault();
      if (!locked) close();
    }}>
      <header>
        <div>{subtitle && <small>{subtitle}</small>}<h2>{title}</h2></div>
        <button className="quiet" aria-label="关闭侧栏" disabled={locked} onClick={close}>
          <Icon name="close" size={22} />
        </button>
      </header>
      <div className="work-body">{children}</div>
    </dialog>
  );
}

export function versionName(name: string, version: number) {
  return name + " · V" + version;
}

export function localTime(time: string) {
  return new Date(time).toLocaleString("zh-CN", { hour12: false });
}
