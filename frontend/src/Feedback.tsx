import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { Icon } from "./ui";
import "./Feedback.css";

type Channels = { repository?: string; survey?: string };
const Feedback = createContext<Channels>({});

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const [channels, setChannels] = useState<Channels>({});
  useEffect(() => {
    const controller = new AbortController();
    fetch("/feedback.json", { signal: controller.signal, redirect: "error" })
      .then(res => res.ok ? res.json() : {})
      .then(({ repository, survey }: Channels) => {
        const url = typeof survey === "string" && URL.canParse(survey) ? new URL(survey) : null;
        setChannels({
          repository: typeof repository === "string" && /^[\w-]+\/[\w-][\w.-]*$/.test(repository) ? repository : undefined,
          survey: url?.protocol === "https:" && !url.username && !url.password ? url.href : undefined,
        });
      })
      .catch(() => {}); // 未提供有效地址时隐藏入口。
    return () => controller.abort();
  }, []);
  return <Feedback.Provider value={channels}>{children}</Feedback.Provider>;
}

export function FeedbackLinks({ agent, onOpen }: { agent?: boolean; onOpen?: () => void }) {
  const { repository, survey } = useContext(Feedback);
  if (!repository && !survey) return null;
  const template = agent ? "agent.yml" : "experience.yml";
  return <span className="feedback-links" role="group" aria-label="使用反馈">
    {repository && <a href={`https://github.com/${repository}/issues/new?template=${template}`}
      target="_blank" rel="noopener noreferrer" onClick={onOpen}>
      GitHub 反馈<Icon name="external" size={13}/>
    </a>}
    {survey && <a href={survey} target="_blank" rel="noopener noreferrer" onClick={onOpen}>
      填写问卷<Icon name="external" size={13}/>
    </a>}
  </span>;
}
