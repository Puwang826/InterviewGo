import { createRoot } from "react-dom/client";

const isDemo = ["/d0", "/d0/"].includes(window.location.pathname);
if (isDemo) document.title = "投递核对 · InterviewGo";
const page = isDemo ? import("./d0/App") : import("./App");
void page.then(({ default: App }) => createRoot(document.getElementById("root")!).render(<App />));
