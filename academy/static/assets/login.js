"use strict";

const form = document.querySelector("#login-form");
const username = document.querySelector("#username");
const password = document.querySelector("#password");
const reveal = document.querySelector("#show-password");
const loginError = document.querySelector("#login-error");
const submit = document.querySelector("#login-submit");
const label = submit.lastElementChild;
reveal.hidden = false;
if (new URLSearchParams(location.search).has("welcome")) {
  history.replaceState(null, "", location.pathname);
  const notice = document.querySelector("#login-notice");
  notice.textContent = "Your account is ready. Sign in to start learning.";
  notice.hidden = false;
}

reveal.addEventListener("click", () => {
  const show = password.type === "password";
  password.type = show ? "text" : "password";
  reveal.setAttribute("aria-label", show ? "Hide password" : "Show password");
  reveal.title = reveal.getAttribute("aria-label");
  reveal.firstElementChild.className = `icon icon-${show ? "eye-off" : "eye"}`;
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  submit.disabled = true;
  label.textContent = "Signing in…";
  loginError.hidden = true;
  password.removeAttribute("aria-invalid");
  username.removeAttribute("aria-invalid");
  try {
    const response = await fetch(form.action, {
      method: "POST", body: new URLSearchParams(new FormData(form)),
      credentials: "same-origin", redirect: "manual",
    });
    if (response.type === "opaqueredirect" || response.status === 303) {
      location.replace("/");
      return;
    }
    if (response.status === 400 || response.status === 401) {
      username.setAttribute("aria-invalid", "true");
      password.setAttribute("aria-invalid", "true");
    }
    const errors = {
      400: "Enter a username and password.",
      401: "Incorrect username or password. Try again.",
      409: "An exercise operation is finishing. Try again shortly.",
      429: "Too many attempts. Wait briefly and try again.",
    };
    loginError.textContent = errors[response.status] ?? "Sign-in failed. Try again.";
  } catch {
    loginError.textContent = "Could not reach Linux Academy. Try again.";
  }
  loginError.hidden = false;
  submit.disabled = false;
  label.textContent = "Sign in";
  password.focus();
});
