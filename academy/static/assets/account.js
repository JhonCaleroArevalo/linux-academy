export async function accountSettings({request, updateName}) {
  const nameForm = document.querySelector("#account-name-form");
  const passwordForm = document.querySelector("#account-password-form");
  const choices = document.querySelector("#appearance-choices");
  const appearanceStatus = document.querySelector("#appearance-feedback");
  const nameInput = document.querySelector("#account-display-name");
  const state = await request("/account");
  document.querySelector("#account-username").value = state.username;
  nameInput.value = state.display_name;
  updateName(state.display_name);

  function appearance(mode) {
    document.documentElement.dataset.appearance = mode;
    choices.querySelector(`input[value="${mode}"]`).checked = true;
    document.dispatchEvent(new Event("academy-appearance"));
  }

  function feedback(status, message, error = false) {
    status.textContent = message;
    status.dataset.tone = error ? "error" : "success";
  }

  function bind(form, path, success, complete) {
    const button = form.querySelector("button");
    const status = form.querySelector('[role="status"]');
    button.disabled = false;
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (button.disabled) return;
      button.disabled = true;
      feedback(status, "");
      try {
        const result = await request(path, "POST", JSON.stringify(Object.fromEntries(new FormData(form))));
        complete(result);
        feedback(status, success);
      } catch (error) {
        feedback(status, error.message, true);
      } finally {
        button.disabled = false;
      }
    });
  }

  bind(nameForm, "/account", "Display name saved.", result => {
    nameInput.value = result.display_name;
    updateName(result.display_name);
  });
  bind(passwordForm, "/account/password", "Password changed.", () => passwordForm.reset());
  appearance(state.appearance);
  choices.disabled = false;
  choices.addEventListener("change", async event => {
    const mode = event.target.value;
    choices.disabled = true;
    feedback(appearanceStatus, "");
    appearance(mode);
    try {
      const result = await request("/account", "POST", JSON.stringify({appearance: mode}));
      state.appearance = result.appearance;
      feedback(appearanceStatus, "Appearance saved.");
    } catch (error) {
      appearance(state.appearance);
      feedback(appearanceStatus, error.message, true);
    } finally {
      choices.disabled = false;
      if (document.activeElement === document.body) choices.querySelector(":checked").focus({preventScroll: true});
    }
  });
}
