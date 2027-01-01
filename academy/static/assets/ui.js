"use strict";

const confirmDialog = document.querySelector("#confirm-dialog");

function confirmAction({title, message, action, destructive = false}) {
  confirmDialog.querySelector("#confirm-title").textContent = title;
  confirmDialog.querySelector("#confirm-message").textContent = message;
  const button = confirmDialog.querySelector("#confirm-action");
  button.textContent = action;
  button.className = destructive ? "danger" : "primary";
  confirmDialog.returnValue = "";
  return new Promise(resolve => {
    confirmDialog.addEventListener("close", () => resolve(confirmDialog.returnValue === "confirm"), {once: true});
    confirmDialog.showModal();
  });
}

const skillsPhilosophy = document.querySelector("#skills-philosophy");
document.querySelector("#overview-philosophy").replaceChildren(
  ...Array.from(skillsPhilosophy.children, paragraph => paragraph.cloneNode(true))
);

const referenceTabs = Array.from(document.querySelectorAll(".reference-tabs [role=tab]"));

function openReference(tab, focus = false) {
  for (const item of referenceTabs) {
    const selected = item === tab;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    document.getElementById(item.getAttribute("aria-controls")).hidden = !selected;
  }
  if (focus) tab.focus();
}

referenceTabs.forEach(tab => {
  tab.addEventListener("click", () => openReference(tab));
  tab.addEventListener("keydown", event => {
    const available = referenceTabs.filter(item => !item.hidden);
    const index = available.indexOf(tab);
    const last = available.length - 1;
    const movement = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: last};
    if (!(event.key in movement)) return;
    event.preventDefault();
    openReference(available[(movement[event.key] + last + 1) % (last + 1)], true);
  });
});

const splitLayout = document.querySelector("#lesson-layout");
const splitter = document.querySelector("#workspace-splitter");
const studyPane = document.querySelector("#lesson-side");
const bashPane = document.querySelector("#terminal-panel");
const terminalSide = document.querySelector("#workspace-terminal-side");
const sidePreference = "academy.workspace.terminalSide";
let split = 35;

function positionWorkspace(side) {
  terminalSide.value = side;
  splitLayout.dataset.terminalSide = side;
  if (side === "left") {
    splitLayout.prepend(bashPane);
    splitLayout.append(studyPane);
  } else {
    splitLayout.prepend(studyPane);
    splitLayout.append(bashPane);
  }
}
if (localStorage.getItem(sidePreference) === "left") positionWorkspace("left");
terminalSide.addEventListener("change", () => {
  positionWorkspace(terminalSide.value);
  localStorage.setItem(sidePreference, terminalSide.value);
});

function setSplit(value) {
  const width = splitLayout.clientWidth - splitter.offsetWidth;
  if (width <= 0) return;
  const minimum = Math.max(25, Math.min(42, Math.ceil(310 / width * 100)));
  const maximum = Math.max(minimum, Math.min(60, Math.floor((width - 380) / width * 100)));
  split = Math.max(minimum, Math.min(maximum, Math.round(value)));
  splitLayout.style.setProperty("--split", `${split / 100}fr`);
  splitLayout.style.setProperty("--split-other", `${1 - split / 100}fr`);
  splitter.setAttribute("aria-valuemin", String(minimum));
  splitter.setAttribute("aria-valuemax", String(maximum));
  splitter.setAttribute("aria-valuenow", String(split));
  splitter.setAttribute("aria-valuetext", `${split}% reference, ${100 - split}% terminal`);
}

splitter.addEventListener("pointerdown", event => {
  if (event.button !== 0) return;
  splitter.setPointerCapture(event.pointerId);
  splitter.dataset.dragging = "true";
  event.preventDefault();
});
splitter.addEventListener("pointermove", event => {
  if (!splitter.hasPointerCapture(event.pointerId)) return;
  const layout = splitLayout.getBoundingClientRect();
  const fromEdge = terminalSide.value === "left" ? layout.right - event.clientX : event.clientX - layout.left;
  setSplit(fromEdge / layout.width * 100);
});
splitter.addEventListener("lostpointercapture", () => { delete splitter.dataset.dragging; });
splitter.addEventListener("dblclick", () => setSplit(35));
splitter.addEventListener("keydown", event => {
  const step = terminalSide.value === "left" ? -3 : 3;
  const values = {
    ArrowLeft: split - step, ArrowRight: split + step,
    Home: Number(splitter.getAttribute("aria-valuemin")), End: Number(splitter.getAttribute("aria-valuemax")),
    Enter: 35,
  };
  if (!(event.key in values)) return;
  event.preventDefault();
  setSplit(values[event.key]);
});
new ResizeObserver(() => setSplit(split)).observe(splitLayout);

for (const tip of document.querySelectorAll(".workspace-tip")) {
  tip.addEventListener("keydown", event => {
    if (event.key === "Escape") tip.dataset.dismissed = "";
  });
  for (const event of ["focusout", "pointerleave"]) {
    tip.addEventListener(event, () => { delete tip.dataset.dismissed; });
  }
}

for (const disclosure of document.querySelectorAll("#workspace-auto, #terminal-zoom")) {
  disclosure.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !disclosure.open) return;
    event.preventDefault();
    disclosure.open = false;
    disclosure.querySelector("summary").focus();
  });
  document.addEventListener("pointerdown", event => {
    if (disclosure.open && !disclosure.contains(event.target)) disclosure.open = false;
  });
}

const supportEmail = document.querySelector("#support-email");
const emailFeedback = document.querySelector("#support-email-feedback");

async function copyAcademyText(text) {
  if (navigator.clipboard) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const previous = document.activeElement;
  const field = document.createElement("textarea");
  field.value = text;
  field.readOnly = true;
  field.style.position = "fixed";
  field.style.opacity = "0";
  document.body.append(field);
  try {
    field.select();
    if (!document.execCommand("copy")) throw new Error("Clipboard unavailable.");
  } finally {
    field.remove();
    previous?.focus({preventScroll: true});
  }
}

document.querySelector("#copy-support-email")?.addEventListener("click", async () => {
  try {
    await copyAcademyText(supportEmail.textContent);
    emailFeedback.textContent = "Email address copied.";
  } catch {
    emailFeedback.textContent = "Clipboard unavailable. Select the address to copy it manually.";
  }
});
