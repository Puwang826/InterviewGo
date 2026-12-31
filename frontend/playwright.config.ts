import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import { defineConfig } from "@playwright/test";

const url = "http://127.0.0.1:18307";
const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";

export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  retries: 0,
  reporter: "list",
  use: {
    baseURL: url,
    channel: process.env.INTERVIEWGO_BROWSER,
    screenshot: "only-on-failure",
  },
  webServer: [18307, 18308, 18309, 18310].map(port => ({
    cwd: resolve("../backend"),
    command: python + " -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port " + port,
    env: { INTERVIEWGO_DATA_DIR: resolve("../.tools", "browser-" + randomUUID()) },
    url: "http://127.0.0.1:" + port + "/api/d0",
    reuseExistingServer: false,
    timeout: 45000,
  })),
});
