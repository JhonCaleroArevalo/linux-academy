function add(parent, tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  parent.append(element);
  return element;
}

function action(parent, label, handler, primary = false) {
  const button = add(parent, "button", label, primary ? "primary" : "");
  button.type = "button";
  button.addEventListener("click", handler);
  return button;
}

function icon(parent, name) {
  const glyph = add(parent, "span", "", "icon icon-" + name);
  glyph.setAttribute("aria-hidden", "true");
  return glyph;
}

export function rapidFireView({request}) {
  const panel = document.querySelector("#rapid-content");
  const feedback = document.querySelector("#rapid-status");
  const endpoint = "/course/rapid-fire";
  let current, timer, generation = 0;
  let writes = Promise.resolve();
  let saving = false;

  const post = (operation, body) => request(endpoint + "/" + operation, "POST", new URLSearchParams(body));
  const shieldCount = amount => amount + (amount === 1 ? " Streak Shield" : " Streak Shields");

  function show(data, {review = true, focusResult = panel.contains(document.activeElement)} = {}) {
    clearTimeout(timer);
    current = data;
    feedback.textContent = "";
    panel.replaceChildren();
    if (data.round === null || (!review && data.score !== null)) lobby(data);
    else if (data.score === null) active(data);
    else result(data, focusResult);
  }

  async function open(identifier = null) {
    clearTimeout(timer);
    const session = ++generation;
    try {
      await writes.catch(() => {});
      if (session !== generation) return;
      const data = await request(identifier ? endpoint + "?" + new URLSearchParams({round: identifier}) : endpoint);
      if (session === generation) {
        const review = identifier !== null || (current?.score === null && current.round === data.round);
        show(data, {review});
      }
    } catch (error) {
      if (session === generation) {
        feedback.textContent = error.message;
        timer = setTimeout(() => open(identifier), 1800);
      }
    }
  }

  async function start(button, previous) {
    button.disabled = true;
    const session = generation;
    try {
      const data = await post("start", {previous});
      if (session === generation) {
        show(data);
        window.scrollTo(0, 0);
      }
    } catch (error) {
      if (session === generation) {
        feedback.textContent = error.message;
        button.disabled = false;
      }
    }
  }

  function lobby(data) {
    const layout = add(panel, "div", "", "rapid-lobby");
    const startPanel = add(layout, "section", "", "surface rapid-start");
    const title = add(startPanel, "h2", "", "reward-heading");
    title.tabIndex = -1;
    icon(title, "hourglass");
    title.append("Rapid Fire");
    add(startPanel, "p", "Use this optional Linux quiz to practice quick recall between Bash sessions. Recalling an answer from memory, checking the explanation and meeting the topic again helps it stick.", "muted");
    const facts = add(startPanel, "dl", "", "rapid-facts");
    for (const [label, value, glyph] of [
      ["Questions per round", "5", "list-details"], ["Seconds per round", "40", "hourglass"],
      ["Questions in the bank", data.count.toLocaleString("en-US"), "stack-2"],
    ]) {
      const fact = add(facts, "div");
      const term = add(fact, "dt", "", "reward-heading");
      icon(term, glyph);
      term.append(label);
      add(fact, "dd", value);
    }
    const rewards = add(layout, "section", "", "surface reward-side");
    const rewardTitle = add(rewards, "h2", "", "reward-heading");
    icon(rewardTitle, "shield");
    rewardTitle.append("Rewards per round");
    const table = add(rewards, "table", "", "progress-table rapid-rewards");
    const heading = table.createTHead().insertRow();
    for (const label of ["Correct answers", "Streak Shields"]) add(heading, "th", label).scope = "col";
    const body = table.createTBody();
    [["0–1", 0], ["2", 1], ["3–4", 2], ["5", 3]].forEach(([score, award]) => {
      const row = body.insertRow();
      row.insertCell().textContent = score;
      row.insertCell().textContent = award;
    });
    const button = action(startPanel, "Start Rapid Fire", event => start(event.currentTarget, data.round ?? ""), true);
    icon(button, "player-play");
    button.disabled = data.blocked;
    if (data.blocked) {
      add(startPanel, "p", "Finish the competitive attempt before starting Rapid Fire.", "muted");
      timer = setTimeout(() => open(), 2000);
    }
    const guide = add(startPanel, "details", "", "guide-disclosure");
    add(guide, "summary", "How rounds work");
    for (const [title, copy] of [
      ["What you reinforce", "Recall Linux and Bash behavior, permissions, processes, networking, storage, services and troubleshooting. Questions can cover topics you have yet to reach in Learning Path. Use the explanations to learn those concepts and Workspace to practice them in Bash."],
      ["Play and review", "Answer in any order and change choices until you submit or the shared timer runs out. Unanswered items score zero. Each result shows your choice, the correct answer and a short explanation. Play again to revisit topics with another round."],
      ["Timing and eligibility", "One round can be active at a time. Returning to it restores saved answers and keeps the original deadline. Resolve a competitive attempt or a pending evaluation before starting a new round. A round already underway keeps running if you start a Workspace attempt."],
      ["Rewards", "Repeated questions can earn the same rewards. Awards go to Rewards as pending Streak Shields. Claim them between competitive attempts. Quiz results leave Learning Path progress, competitive MMR and streaks unchanged."],
    ]) {
      add(guide, "h3", title);
      add(guide, "p", copy, "muted");
    }

  }

  function active(data) {
    const session = generation;
    const stopAt = performance.now() + data.remaining_ms;
    const toolbar = add(panel, "div", "", "rapid-toolbar spread");
    const counters = add(toolbar, "div", "", "actions");
    const clockDisplay = add(counters, "div", "", "rapid-clock");
    icon(clockDisplay, "hourglass");
    const clock = add(clockDisplay, "span", "", "mono");
    clock.setAttribute("role", "timer");
    clock.setAttribute("aria-label", "Time remaining");
    const count = add(counters, "span", "", "muted");
    count.setAttribute("aria-live", "polite");
    const updateCount = () => { count.textContent = data.questions.filter(q => q.selected !== null).length + " of 5 answered"; };

    const disableOptions = disabled => {
      for (const radio of grid.querySelectorAll('input[type="radio"]')) radio.disabled = disabled;
    };
    const submit = action(toolbar, "Submit answers", async () => {
      submit.disabled = true;
      saving = true;
      disableOptions(true);
      try {
        await writes;
        if (current !== data || session !== generation) return;
        const reply = await post("submit", {round: data.round});
        if (current === data && session === generation) show(reply, {focusResult: true});
      } catch (error) {
        if (current !== data || session !== generation) return;
        feedback.textContent = error.message;
        submit.disabled = false;
        if (performance.now() < stopAt) disableOptions(false);
      } finally {
        saving = false;
      }
    }, true);
    icon(submit, "circle-check");

    const grid = add(panel, "div", "", "rapid-grid");
    for (const [index, item] of data.questions.entries()) {
      const group = add(grid, "section", "", "rapid-question");
      group.setAttribute("role", "group");
      const heading = add(group, "h2", "", "rapid-prompt");
      heading.id = "rapid-prompt-" + index;
      group.setAttribute("aria-labelledby", heading.id);
      add(heading, "span", String(index + 1).padStart(2, "0"), "rapid-number");
      add(heading, "span", item.prompt, "rapid-prompt-text");
      const options = add(group, "div", "", "rapid-options");
      const radios = [];
      const select = choice => {
        if (saving || performance.now() >= stopAt) return;
        writes = writes.catch(() => {}).then(async () => {
          const reply = await post("answer", {round: data.round, question: index, choice: choice ?? "", version: item.version});
          if (reply.score === null) {
            item.selected = reply.questions[index].selected;
            item.version = reply.questions[index].version;
          }
          if (current !== data || session !== generation) return;
          if (reply.score !== null) show(reply);
          else {
            updateCount();
            feedback.textContent = "";
          }
        });
        writes.catch(error => {
          if (current !== data || session !== generation) return;
          for (const radio of radios) radio.checked = radio.value === item.selected;
          feedback.textContent = error.message + " Reloading saved answers.";
          clearTimeout(timer);
          timer = setTimeout(() => open(data.round), 1000);
        });
      };
      for (const [position, option] of item.options.entries()) {
        const label = add(options, "label", "", "rapid-option");
        const radio = add(label, "input");
        radios.push(radio);
        radio.type = "radio";
        radio.name = "rapid-question-" + index;
        radio.value = option.id;
        radio.checked = item.selected === option.id;
        add(label, "span", "ABCD"[position], "rapid-option-key").setAttribute("aria-hidden", "true");
        add(label, "span", option.text);
        radio.addEventListener("change", () => select(option.id));
      }

    }
    updateCount();

    function tick() {
      const remaining = Math.max(0, Math.ceil((stopAt - performance.now()) / 1000));
      clock.textContent = "0:" + String(remaining).padStart(2, "0");
      clockDisplay.classList.toggle("rapid-time-low", remaining <= 10);
      if (remaining) timer = setTimeout(tick, 150);
      else {
        disableOptions(true);
        submit.disabled = true;
        timer = setTimeout(() => open(data.round), 250);
      }
    }
    tick();
  }

  function result(data, focusResult) {
    const layout = add(panel, "div", "", "rapid-result");
    const recap = add(layout, "section", "", "surface rapid-recap");
    const title = add(recap, "h2", data.score + "/5 correct · " + data.score * 20 + "%");
    title.tabIndex = -1;
    if (focusResult) {
      window.scrollTo(0, 0);
      title.focus({preventScroll: true});
    }
    add(recap, "p", (data.duration_ms / 1000).toFixed(1) + " seconds · " + shieldCount(data.shields) + " earned", "muted");
    const outcomes = add(layout, "div", "", "surface rapid-outcomes");
    for (const [index, item] of data.questions.entries()) {
      const entry = add(outcomes, "article", "", "rapid-outcome");
      const selected = item.options.find(option => option.id === item.selected);
      const answer = item.options.find(option => option.id === item.answer);
      const right = item.selected === item.answer;
      const question = add(entry, "div");
      const status = add(question, "p", "", right ? "rapid-correct" : "rapid-incorrect");
      add(status, "span", "", "icon " + (right ? "icon-circle-check" : "icon-alert-circle")).setAttribute("aria-hidden", "true");
      status.append(right ? " Correct" : selected ? " Incorrect" : " Unanswered");
      add(question, "h3", (index + 1) + ". " + item.prompt);
      const answers = add(entry, "dl");
      add(answers, "dt", "Your answer", "muted");
      add(answers, "dd", selected?.text ?? "No answer");
      if (!right) {
        add(answers, "dt", "Correct answer", "muted");
        add(answers, "dd", answer.text);
      }
      add(entry, "p", item.explanation, "muted");
    }
    const rail = add(layout, "section", "", "surface reward-side");
    const titleReward = add(rail, "h2", "", "reward-heading");
    icon(titleReward, "shield");
    titleReward.append(shieldCount(data.shields));
    if (data.shields) add(rail, "p", "Added to pending rewards.", "muted");
    const actions = add(rail, "div", "", "actions rapid-result-actions");
    const replay = action(actions, "Play again", event => start(event.currentTarget, data.round), true);
    replay.disabled = data.blocked;
    action(actions, "Back to Rapid Fire", () => {
      generation++;
      show(data, {review: false});
      window.scrollTo(0, 0);
      panel.querySelector(".rapid-start h2").focus({preventScroll: true});
    });
    const balances = add(rail, "dl");
    for (const [label, amount] of [["Pending rewards", data.rewards.pending], ["Available", data.rewards.inventory]]) {
      const row = add(balances, "div", "", "spread");
      add(row, "dt", label);
      add(row, "dd", amount.toLocaleString("en-US"));
    }
    if (data.blocked) {
      add(panel, "p", "Finish the competitive attempt before starting another round.", "muted");
      timer = setTimeout(() => open(data.round), 2000);
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !panel.closest("[data-panel]").hidden && !panel.closest("[role=tabpanel]").hidden && current?.score === null) open();
  });
  return {
    open,
    leave() {
      generation++;
      clearTimeout(timer);
      panel.replaceChildren();
      feedback.textContent = "";
    },
  };
}
