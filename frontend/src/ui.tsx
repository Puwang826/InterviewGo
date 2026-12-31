import type { ReactNode } from "react";

const paths = {
  home: "M3 10 12 3l9 7v10H3zM9 20v-7h6v7",
  briefcase: "M4.5 7h15A1.5 1.5 0 0 1 21 8.5v10a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5v-10A1.5 1.5 0 0 1 4.5 7ZM8.5 7V4h7v3M3 11l7 2h4l7-2M12 12v3",
  calendar: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM8 3v4m8-4v4M3 10h18M8 14h2m4 0h2m-8 3h2",
  book: "M3 5q4-2 9 1 5-3 9-1v14q-4-2-9 1-5-3-9-1ZM12 6v14",
  chat: "M3 7a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H9l-5 3v-4a3 3 0 0 1-1-2ZM8 9h8m-8 4h5",
  history: "M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2",
  file: "M5 2.5h9l5 5v14H5zM14 3v5h5M9 12h6m-6 4h4",
  upload: "M12 16V3m-5 5 5-5 5 5M4 16v4h16v-4",
  spark: "M10 4c1 5 3 7 8 8-5 1-7 3-8 8-1-5-3-7-8-8 5-1 7-3 8-8ZM19 2v5m-2.5-2.5h5",
  pin: "m15 3 6 6-3 1-4 5v4l-9-9h4l5-4zM4 20l5.5-5.5",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-9-5v5l3.5 2",
  stack: "m3 7 9-4 9 4-9 4zM3 12l9 4 9-4M3 17l9 4 9-4",
  compass: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM8 16l2-6 6-2-2 6z",
  bookmark: "M6 3h12a1 1 0 0 1 1 1v17l-7-4-7 4V4a1 1 0 0 1 1-1Z",
  search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l5 5",
  sort: "M8 20V4L4 8m4-4 4 4m4-4v16l-4-4m4 4 4-4",
  chevron: "m6 9 6 6 6-6",
  left: "m15 6-6 6 6 6",
  right: "m9 6 6 6-6 6",
  lock: "M7 10V7a5 5 0 1 1 10 0v3M5 10h14v11H5zM12 14v3",
  back: "M20 12H4m7-7-7 7 7 7",
  arrow: "M4 12h16m-7-7 7 7-7 7",
  send: "M12 20V4m-7 7 7-7 7 7",
  plus: "M12 4v16M4 12h16",
  refresh: "M20 10a8 8 0 1 0-1.8 7M20 4v6h-6",
  settings: "M4 7h5m5 0h6M4 17h9m5 0h2 M9 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0M13 17a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0",
  external: "M14 4h6v6M20 4 9 15M9 5H4v15h15v-5",
  table: "M3 4h18v16H3zM3 9h18M3 14.5h18M9 9v11",
  resume: "M5 2h10l4 4v16H5zM15 2v5h4M9 13a3 3 0 0 1 6 0M10.2 8.8a1.8 1.8 0 1 0 3.6 0 1.8 1.8 0 1 0-3.6 0M9 17h6",
  folder: "M2.5 6a2 2 0 0 1 2-2h5l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2zM3 10h18",
  download: "M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4",
  edit: "M15 5l4 4M4 20l4.5-1 12-12-3.5-3.5-12 12z",
  check: "M4 12l5 5L20 6",
  close: "m6 6 12 12M6 18 18 6",
  link: "M9 15l6-6M11 6l2-2a5 5 0 1 1 7 7l-2 2M6 11l-2 2a5 5 0 1 0 7 7l2-2",
};

export function Icon({ name, size = 18 }: { name: keyof typeof paths; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={paths[name]} />
    </svg>
  );
}

export function Companion({ className = "companion", size = 50 }: { className?: string; size?: number }) {
  return <svg className={className} viewBox="0 0 68 50" width={size} height={size * 50 / 68} fill="none"
    stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path fill="#fffefa" d="M10 39Q7 34 11 24L12 6Q12 3 15 5L26 13Q34 11 42 13L53 5Q56 3 56 7L57 24Q61 33 58 39"/>
    <path fill="#f2b671" stroke="none" d="M27 14Q25 25 11 26L12 23L13 6L14 5Z"/>
    <path d="M25 25v2.6M43 25v2.6" strokeWidth="3.4"/>
    <path d="M32 28l2 1.5 2-1.5M3 28l11 2M4 35l9-1m52-6-11 2m10 5-9-1" strokeWidth="1.75"/>
    <path d="M11 40h46" strokeWidth="1"/>
    <g fill="#fffefa">
      <path d="M14 42Q14 36 20 36T26 42Q26 47 20 47T14 42Z"/>
      <path d="M42 42Q42 36 48 36T54 42Q54 47 48 47T42 42Z"/>
    </g>
  </svg>;
}

export function Header({ children }: { children?: ReactNode }) {
  return (
    <header className="topbar">
      <div className="brand">InterviewGo</div>
      {children}
    </header>
  );
}

export function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <div className={error ? "notice warning" : "notice"} role={error ? "alert" : "status"}>{children}</div>;
}
