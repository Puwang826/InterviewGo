import { installDesktop } from "./desktop.js";
import { createReader } from "./reader.mjs";

const PORT = 8000;
const desktop = installDesktop(PORT, createReader);
chrome.action.onClicked.addListener(() => desktop.connect(true));
