"use strict";

const workspace = document.querySelector(".workspace");
const host = document.querySelector("#terminal");
const status = document.querySelector("#status");
const reconnect = document.querySelector("#reconnect");
const expand = document.querySelector("#expand");
const terminalPanel = document.querySelector("#terminal-panel");
const toggleLesson = document.querySelector("#toggle-lesson");
const zoomValue = document.querySelector("#zoom-value");
const zoomReset = document.querySelector("#zoom-reset");
const zoomOut = document.querySelector("#zoom-out");
const zoomIn = document.querySelector("#zoom-in");
const dimensions = document.querySelector("#terminal-dimensions");
const styles = getComputedStyle(document.documentElement);
const token = name => styles.getPropertyValue(name).trim();
const terminal = new Terminal({
  fontFamily: token("--font-mono"),
  fontSize: 15,
  allowProposedApi: false,
  scrollback: 2000,
  theme: {
    background: token("--terminal"), foreground: token("--text"), cursor: token("--accent-light"),
    selectionBackground: token("--selection"), green: token("--success"),
  },
});
const fit = new FitAddon.FitAddon();
const encoder = new TextEncoder();
let connection;

terminal.loadAddon(fit);
terminal.open(host);

function resize() {
  if (!host.offsetWidth || !host.offsetHeight) return;
  fit.fit();
  const cols = Math.min(500, Math.max(2, terminal.cols));
  const rows = Math.min(300, Math.max(2, terminal.rows));
  if (cols !== terminal.cols || rows !== terminal.rows) terminal.resize(cols, rows);
  dimensions.textContent = `${cols} × ${rows}`;
  if (connection?.readyState !== WebSocket.OPEN) return;
  const frame = new DataView(new ArrayBuffer(5));
  frame.setUint8(0, 1);
  frame.setUint16(1, rows);
  frame.setUint16(3, cols);
  connection.send(frame);
}

function sendInput(bytes) {
  if (connection?.readyState !== WebSocket.OPEN) return;
  if (connection.bufferedAmount + bytes.length > 65536) {
    status.textContent = "Input paused. Wait for the connection or reconnect.";
    status.dataset.tone = "warning";
    return;
  }
  for (let offset = 0; offset < bytes.length; offset += 4095) {
    const part = bytes.subarray(offset, offset + 4095);
    const frame = new Uint8Array(part.length + 1);
    frame.set(part, 1);
    connection.send(frame);
  }
}

terminal.onData(data => sendInput(encoder.encode(data)));
terminal.onBinary(data => sendInput(Uint8Array.from(data, char => char.charCodeAt(0))));

let selectingLines = false;
host.addEventListener("pointerdown", () => { selectingLines = false; });

function extendLineSelection(direction) {
  const buffer = terminal.buffer.active;
  const selection = selectingLines ? terminal.getSelectionPosition() : undefined;
  const end = selection?.end.y ?? Math.min(buffer.baseY + buffer.cursorY - 1,
    buffer.viewportY + terminal.rows - 1);
  const start = selection ? selection.start.y + direction : end;
  if (start < 0 || (!selection && direction > 0)) return;
  if (start > end) {
    terminal.clearSelection();
    selectingLines = false;
    return;
  }
  terminal.selectLines(start, end);
  selectingLines = true;
  if (start < buffer.viewportY) terminal.scrollToLine(start);
  if (start >= buffer.viewportY + terminal.rows) terminal.scrollToLine(start - terminal.rows + 1);
}

terminal.attachCustomKeyEventHandler(event => {
  if (event.type !== "keydown" || event.altKey || event.metaKey) return true;
  if (event.key === "Escape" && selectingLines && terminal.hasSelection()) {
    event.preventDefault();
    terminal.clearSelection();
    selectingLines = false;
    return false;
  }
  if (!event.ctrlKey) return true;
  if (event.shiftKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
    event.preventDefault();
    extendLineSelection(event.key === "ArrowUp" ? -1 : 1);
    return false;
  }
  // Let the browser emit the clipboard events handled by xterm.
  const key = event.key.toLowerCase();
  if (key === "v" || (key === "c" && terminal.hasSelection() && !event.shiftKey)) return false;
  if (key === "c" && event.shiftKey && terminal.hasSelection() && navigator.clipboard) {
    navigator.clipboard.writeText(terminal.getSelection()).catch(() => {});
    return false;
  }
  return true;
});
new ResizeObserver(resize).observe(host);

function connect() {
  if (connection && connection.readyState < WebSocket.CLOSING) return;
  reconnect.disabled = true;
  status.textContent = "Connecting…";
  status.dataset.state = "loading";
  delete status.dataset.tone;
  terminal.reset();
  connection = new WebSocket(`wss://${location.host}/terminal`);
  connection.binaryType = "arraybuffer";
  connection.addEventListener("open", () => {
    status.textContent = "Connected to Bash";
    status.dataset.state = "connected";
    status.dataset.tone = "success";
    resize();
    if (host.offsetWidth) terminal.focus();
    document.dispatchEvent(new Event("academy:terminal-ready"));
  });
  connection.addEventListener("message", event => {
    terminal.write(new Uint8Array(event.data));
  });
  connection.addEventListener("close", () => {
    status.textContent = "Disconnected";
    status.dataset.state = "disconnected";
    status.dataset.tone = "warning";
    reconnect.disabled = false;
  });
}

reconnect.addEventListener("click", connect);
expand.addEventListener("click", async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await workspace.requestFullscreen();
  } catch {
    status.textContent = "Full screen is unavailable in this browser.";
  }
});
document.addEventListener("fullscreenchange", () => {
  const full = Boolean(document.fullscreenElement);
  const label = full ? "Exit full screen" : "Full screen";
  expand.setAttribute("aria-label", label);
  expand.title = label;
  expand.firstElementChild.className = `icon icon-${full ? "minimize" : "maximize"}`;
  resize();
});
connect();

const fontControl = document.querySelector("#terminal-font");
const fontOutput = document.querySelector("#terminal-font-value");
const fontPreference = "academy.terminal.fontSize";
const minimumFontSize = Number(fontControl.min);
const maximumFontSize = Number(fontControl.max);
function applyFontSize(size) {
  terminal.options.fontSize = size;
  fontControl.value = String(size);
  fontOutput.value = `${size} px`;
  zoomValue.value = fontOutput.value;
  zoomOut.disabled = size <= minimumFontSize;
  zoomIn.disabled = size >= maximumFontSize;
  document.querySelector(".font-preview").style.setProperty("--preview-size", `${size}px`);
  resize();
}
function saveFontSize(size) {
  const bounded = Math.max(minimumFontSize, Math.min(maximumFontSize, size));
  applyFontSize(bounded);
  localStorage.setItem(fontPreference, String(bounded));
}

const savedSize = Number(localStorage.getItem(fontPreference));
if (Number.isInteger(savedSize) && savedSize >= minimumFontSize && savedSize <= maximumFontSize) {
  applyFontSize(savedSize);
}
fontControl.addEventListener("input", () => saveFontSize(Number(fontControl.value)));
zoomOut.addEventListener("click", () => saveFontSize(terminal.options.fontSize - 1));
zoomIn.addEventListener("click", () => saveFontSize(terminal.options.fontSize + 1));
zoomReset.addEventListener("click", () => saveFontSize(Number(fontControl.defaultValue)));
terminalPanel.addEventListener("keydown", event => {
  if (!event.ctrlKey || event.altKey || event.metaKey) return;
  const sizes = {"=": terminal.options.fontSize + 1, "+": terminal.options.fontSize + 1,
    "-": terminal.options.fontSize - 1, "0": Number(fontControl.defaultValue)};
  if (!Object.hasOwn(sizes, event.key)) return;
  event.preventDefault();
  event.stopPropagation();
  saveFontSize(sizes[event.key]);
}, {capture: true});

toggleLesson.addEventListener("click", () => {
  const side = document.querySelector("#lesson-side");
  const collapsed = !side.hidden;
  side.hidden = collapsed;
  document.querySelector("#workspace-splitter").hidden = collapsed;
  const label = collapsed ? "Show lesson" : "Hide lesson";
  toggleLesson.setAttribute("aria-label", label);
  toggleLesson.firstElementChild.className = "icon icon-" + (collapsed ? "eye" : "eye-off");
  document.getElementById("lesson-tip").textContent = label;
  toggleLesson.setAttribute("aria-expanded", String(!collapsed));
});

document.fonts.load('15px "JetBrains Mono"').then(() => {
  terminal.options.fontFamily = "monospace";
  terminal.options.fontFamily = token("--font-mono");
  resize();
});
