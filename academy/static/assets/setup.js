"use strict";

const form = document.querySelector("#setup-form");
const submit = form.querySelector("button");
const status = document.querySelector("#setup-feedback");
const key = new URLSearchParams(location.hash.slice(1)).get("setup");
if (location.hash) history.replaceState(null, "", location.pathname);

function feedback(message, tone) {
  status.textContent = message;
  status.dataset.tone = tone;
  status.hidden = false;
}

submit.disabled = !key;
if (!key) feedback("Open the private setup link provided by the installation owner to continue.", "warning");

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!key || submit.disabled) return;
  submit.disabled = true;
  status.hidden = true;
  try {
    const credentials = Object.fromEntries(new FormData(form));
    const response = await fetch(form.action, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...credentials, key}),
    });
    if (response.status === 201) {
      form.reset();
      location.replace("/?welcome=1");
      return;
    }
    if (response.status === 409) {
      location.replace("/?sign-in=1");
      return;
    }
    feedback(await response.text(), "error");
  } catch {
    feedback("Could not reach Linux Academy. Try again.", "error");
  }
  submit.disabled = false;
});
