function add(parent, tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  parent.append(element);
  return element;
}

function button(parent, text, click, className = "") {
  const element = add(parent, "button", text, className);
  element.type = "button";
  element.addEventListener("click", click);
  return element;
}

function icon(parent, name) {
  const element = add(parent, "span", "", "icon icon-" + name);
  element.setAttribute("aria-hidden", "true");
  return element;
}

const achievementIcons = {
  "mastery.first": "terminal-2",
  "mastery.25": "file-description",
  "mastery.50": "settings",
  "mastery.100": "stack-2",
  "mastery.200": "circles",
  "mastery.400": "alert-triangle",
  "hardcore.first": "target",
  "hardcore.5": "hourglass",
  "hardcore.15": "shield",
  "hardcore.30": "alert-triangle",
  "hardcore.50": "refresh",
  "hardcore.100": "circle-check",
};

function units(parent, amount) {
  const label = add(parent, "span", "", "shield-units");
  label.setAttribute("aria-label", amount + (amount === 1 ? " Streak Shield" : " Streak Shields"));
  icon(label, "shield");
  add(label, "span", amount);
  return label;
}

function scoringExplanation(parent, policy) {
  const {bases, base_wins, bonus_step, free_shields, points_per_shield, max_reduction, example} = policy;
  const format = value => value.toLocaleString("en-US");
  const details = add(parent, "details", "", "reward-calculation");
  add(details, "summary", "How Hardcore MMR is calculated");
  add(details, "p", `In Hardcore, base MMR (B) is ${format(bases[0])} for Standard difficulty and ${format(bases[1])} for Difficult. R is your Hardcore win streak including this win. S is the number of protected defeats in that streak.`, "muted");
  const steps = add(details, "ol");
  for (const [label, formula] of [
    ["Extra streak bonus (A)", `B × max(0, R − ${base_wins}) × ${bonus_step}`],
    ["Streak bonus reduction (P)", `min(${max_reduction}%, max(0, S − ${free_shields}) × ${points_per_shield}%)`],
    ["MMR earned", "floor(B + A × (1 − P))"],
  ]) {
    const step = add(steps, "li");
    add(step, "strong", label);
    add(step, "code", formula);
  }
  add(details, "p", `The original multiplier is 1 + max(0, R − ${base_wins}) × ${bonus_step}. The reduction applies only to the extra streak bonus. The base reward stays whole and the final MMR award rounds down.`, "muted");
  add(details, "p", `Example · Difficult win ${example.wins} after ${example.used} protected defeats. ${format(example.base)} base + ${format(example.bonus)} bonus × (1 − ${example.reduction}%) = ${format(example.mmr)} MMR.`);
}

function shieldGuide(parent, policy) {
  const {protection_costs, free_shields, points_per_shield, max_reduction} = policy;
  const details = add(parent, "details", "", "surface guide-disclosure shield-guide");
  add(details, "summary", "How Streak Shields work");
  const columns = add(details, "div", "", "shield-guide-body");
  const use = add(columns, "div");
  const cost = add(columns, "div");
  const topic = (column, title, copy) => {
    add(column, "h3", title);
    add(column, "p", copy, "muted");
  };
  topic(use, "Earn and claim", "Earn Shields from Rapid Fire, Daily Challenges, Achievements, eligible Hardcore streak milestones, promotions, and curriculum milestones. Awards start pending. Claim them between competitive attempts to move them into Inventory. Shields have no expiry or inventory cap.");
  topic(use, "Protect a timeout", "When a Hardcore attempt times out, Workspace quotes the MMR loss and Shield cost. Use Streak Shield requires enough available Shields. Accept defeat applies the timeout loss. You can close the dialog and return to the pending choice. Resolve it before starting another attempt or claiming rewards. Abandoning before time expires settles immediately without a protection option.");
  topic(use, "What protection preserves", "A Protected Defeat preserves earned MMR, the Hardcore win streak and its original multiplier. It adds one protected defeat to the current streak’s counter, even without a win between timeouts. It adds no win or academic completion, counts as a defeat for win rate and breaks perfect victory sequences. Validate the exercise afterward to earn academic completion.");
  topic(cost, "Cost per protected defeat", "Read the table by the ordinal number of the protection you are about to use in this streak.");
  const costs = add(cost, "dl", "", "shield-costs");
  let first = 1;
  for (const [last, cost] of protection_costs) {
    add(costs, "dt", last === null ? first + "+" : first + "–" + last);
    add(costs, "dd", cost + (cost === 1 ? " shield" : " shields"));
    first = last + 1;
  }
  topic(cost, "How the bonus changes", `The first ${free_shields} protections keep the full bonus. Each further protection reduces only the extra streak bonus on future wins by ${points_per_shield} percentage point, up to ${max_reduction}%. The base win reward stays the same.`);
  add(cost, "p", "For example, if you have protected five defeats, protecting the next timeout spends 2 Shields. The counter becomes six and the extra bonus is reduced by 1%. With 55 protected defeats, the reduction reaches 50%. Further protections still spend Shields.", "muted");
  topic(use, "When the counter resets", "An unprotected defeat or a win with Hardcore off clears the counter. Starting an ordinary attempt temporarily displays a zero win streak. A technical void restores the previous streak and preserves the count. Hardcore wins, claims, practice, mode changes, Finish & Exit, inactivity decay, sign-out and restart leave the counter intact.");
}

export function rewardsView({request}) {
  const content = document.querySelector("#reward-content");
  const feedback = document.querySelector("#reward-feedback");
  let current;
  let body;
  let generation = 0;
  let claiming = false;
  let dayTimer;
  const openRows = new Set();
  const retryKeys = new Map();

  const visible = () => !content.closest("[data-panel]").hidden && !content.closest("[role=tabpanel]").hidden;

  function notice(message, error = false) {
    feedback.textContent = message;
    feedback.dataset.tone = error ? "error" : "";
  }

  function summary(data, name) {
    content.dataset.rewardView = name;
    body = add(content, "div", "", "reward-main");
    const rail = add(content, "aside", "", "reward-rail");
    const card = add(rail, "section", "", "surface reward-side");
    const heading = add(card, "h2", "", "reward-heading");
    icon(heading, name === "inventory" ? "lock" : "shield");
    heading.append(name === "inventory" ? "Hardcore protection" : "Streak Shields");
    const values = add(card, "dl");
    const stats = data.protection;
    const cost = stats.next_protection_cost;
    const nextProtection = cost + (cost === 1 ? " shield" : " shields");
    const facts = name === "inventory" ? [
      ["Protected defeats", stats.streak_shields_used], ["Next protection", nextProtection],
      ["Streak bonus reduction", stats.streak_bonus_reduction + "%"],
    ] : [["Available", data.inventory], ["Pending rewards", data.pending]];
    for (const [label, value] of facts) {
      const item = add(values, "div", "", "spread");
      add(item, "dt", label);
      add(item, "dd", typeof value === "number" ? value.toLocaleString("en-US") : value);
    }
    if (name === "achievements" || name === "inventory") {
      const protection = name === "inventory" ? card : add(rail, "section", "", "surface reward-side");
      if (name !== "inventory") {
        add(protection, "h2", "Hardcore protection");
        add(protection, "p", `${stats.streak_shields_used} protected defeats · ${nextProtection} for the next protection · ${stats.streak_bonus_reduction}% bonus reduction`, "muted");
      }
      scoringExplanation(protection, data.streak_bonus_policy);
    }
  }

  function achievements(data) {
    add(body, "p", data.unlocked + " of " + data.achievements.length + " unlocked", "reward-count");
    add(body, "p", "Claim Streak Shields from learning and competitive milestones in Rewards.", "reward-note");
    shieldGuide(body, data.streak_bonus_policy);
    const groups = new Map();
    for (const item of data.achievements) {
      if (!groups.has(item.category)) {
        const group = add(body, "section", "", "reward-group");
        add(group, "h2", item.category);
        groups.set(item.category, add(group, "div", "", "achievement-grid"));
      }
      const row = add(groups.get(item.category), "details", "", "achievement-row");
      row.open = openRows.has(item.id);
      row.addEventListener("toggle", () => {
        if (row.open) openRows.add(item.id);
        else openRows.delete(item.id);
      });
      row.toggleAttribute("data-unlocked", item.unlocked);
      const summary = add(row, "summary");
      const label = add(summary, "span", "", "achievement-label");
      const badge = add(label, "span", "", "reward-icon");
      const glyph = achievementIcons[item.id] ?? item.icon;
      badge.dataset.icon = glyph;
      icon(badge, glyph);
      add(label, "strong", item.name);
      const state = add(summary, "span", "", "achievement-state");
      icon(state, item.unlocked ? "circle-check" : "lock");
      state.append(item.unlocked ? "Unlocked" : "Locked");
      units(summary, item.shields);
      add(row, "p", item.requirement, "achievement-requirement muted");
    }
  }

  function daily(data) {
    add(body, "p", data.day + " UTC · Resets at 00:00 UTC", "reward-note");
    const guide = add(body, "details", "", "guide-disclosure");
    add(guide, "summary", "What counts toward a daily challenge?");
    add(guide, "p", "Daily Login requires a new credential sign-in. The other challenges use new required completions or verified timed wins, according to the listed requirements. Optional reviews and replays do not count. Hints and guided Pipeline count as assistance. Theory, generic examples and local documentation are available for independent study. Earned rewards remain claimable after the UTC reset.", "muted");
    if (data.blocked) add(body, "p", "Finish the competitive attempt before claiming rewards.", "reward-note");
    const group = add(body, "section", "", "surface reward-daily");
    for (const challenge of data.daily) {
      const row = add(group, "div", "", "reward-row");
      const label = add(row, "div", "", "achievement-label");
      const badge = add(label, "span", "", "reward-icon");
      const glyph = {
        "Daily Login": "history", "Warm Up": "player-play", "Quick Thinker": "hourglass",
        "Self-Reliant": "terminal-2", "Daily Duty": "target",
      }[challenge.name] ?? "circle-check";
      badge.dataset.icon = glyph;
      icon(badge, glyph);
      const description = add(label, "div");
      add(description, "strong", challenge.name);
      add(description, "p", challenge.requirement);
      add(row, "span", challenge.progress + "/" + challenge.goal, "mono");
      units(row, challenge.shields);
      const claimed = challenge.award != null && !challenge.pending;
      const control = button(row, claimed ? "Claimed" : "Claim", () => claim(challenge.award));
      control.dataset.rewardClaim = challenge.award ?? "";
      control.disabled = claiming || claimed || !challenge.pending || !data.claimable;
      if (!claimed) control.setAttribute("aria-label", "Claim " + challenge.name);
    }
  }

  function inventory(data) {
    const group = add(body, "section", "", "surface inventory-card");
    const row = add(group, "div", "", "spread inventory-balance");
    const name = add(row, "h2", "", "achievement-label");
    const badge = add(name, "span", "", "reward-icon");
    badge.dataset.icon = "shield";
    icon(badge, "shield");
    name.append("Streak Shields");
    const label = add(row, "span", "", "shield-units");
    add(label, "strong", data.inventory.toLocaleString("en-US") + " available");
    const pending = add(group, "p", "", "reward-heading muted");
    icon(pending, "stack-2");
    pending.append("Pending rewards · " + data.pending.toLocaleString("en-US"));
    const details = add(group, "details", "", "reward-inventory");
    add(details, "summary", "Shield details");
    for (const resource of [{type: "streak_shield", name: "Streak Shield", count: data.inventory,
      description: "Spend shields to protect your earned MMR and Hardcore streak after a timeout."}]) {
      const item = add(details, "div");
      item.dataset.resource = resource.type;
      add(item, "strong", resource.name + " ×" + resource.count);
      add(item, "p", resource.description, "muted");
    }
    shieldGuide(body, data.streak_bonus_policy);
  }

  function claimToken() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16),
      hex.slice(16, 20), hex.slice(20)].join("-");
  }

  async function claim(award) {
    if (claiming) return;
    claiming = true;
    const key = award ?? "all";
    const token = retryKeys.get(key) ?? claimToken();
    retryKeys.set(key, token);
    content.querySelectorAll("[data-reward-claim]").forEach(control => { control.disabled = true; });
    const body = new URLSearchParams({request: token});
    if (award != null) body.set("award", award);
    let message;
    let error = false;
    try {
      const result = await request("/course/rewards/claim", "POST", body);
      retryKeys.delete(key);
      message = result.moved === 0 ? "No shields moved." :
        result.moved + (result.moved === 1 ? " Streak Shield claimed." : " Streak Shields claimed.");
    } catch (failure) {
      error = true;
      message = failure.message;
    } finally {
      claiming = false;
      if (!visible()) return;
      const refresh = open(current);
      const token = generation;
      await refresh;
      if (token !== generation || !visible()) return;
      notice(message, error);
      if (!content.querySelector("[data-reward-claim]:enabled")) {
        content.closest("[role=tabpanel]").focus({preventScroll: true});
      } else {
        (content.querySelector('[data-reward-claim="' + key + '"]:enabled') ??
          content.querySelector("[data-reward-claim]:enabled"))?.focus({preventScroll: true});
      }
    }
  }

  async function showAwards(group, source, data, token, after) {
    const query = new URLSearchParams({source, status: "pending"});
    if (after != null) query.set("after", after);
    const result = await request("/course/rewards/pending?" + query);
    if (token !== generation || !result.awards.length) return false;
    group.hidden = false;
    for (const award of result.awards) {
      const row = add(group, "div", "", "reward-row reward-claim-row");
      const details = add(row, "details", "", "reward-award-detail");
      const label = award.score == null ? award.label : award.label + " · " + award.score +
        "/5 correct answers · " + award.units + (award.units === 1 ? " Streak Shield" : " Streak Shields");
      add(details, "summary", label);
      add(details, "p", data.sources[source] + " · " + award.reason, "muted");
      add(details, "p", "Originally awarded " + award.units + " · Pending " + award.pending);
      units(row, award.pending);
      const control = button(row, "Claim", () => claim(award.id));
      control.dataset.rewardClaim = award.id;
      control.disabled = claiming || !data.claimable;
      control.setAttribute("aria-label", "Claim " + award.label);
    }
    if (result.next != null) {
      const more = button(group, "Show more", async () => {
        more.disabled = true;
        try {
          const last = group.lastElementChild;
          const loaded = await showAwards(group, source, data, token, result.next);
          const firstAdded = last.nextElementSibling;
          more.remove();
          if (loaded && token === generation) {
            if (firstAdded) {
              firstAdded.tabIndex = -1;
              firstAdded.focus({preventScroll: true});
            }
          }
        } catch (error) {
          more.disabled = false;
          notice(error.message, true);
        }
      });
    }
    return true;
  }

  async function rewards(data, token) {
    const main = body;
    const header = add(main, "div", "", "spread reward-claim-header");
    const status = add(header, "div");
    add(status, "strong", data.pending + " pending · " + data.claimable + " claimable");
    const all = button(header, "Claim All", () => claim(), "primary");
    all.dataset.rewardClaim = "all";
    all.disabled = claiming || !data.claimable;
    add(main, "p", "Claim an individual award or use Claim All to move pending Shields into Inventory. Pending awards have no expiry.", "reward-note");
    if (data.blocked) add(main, "p", "Finish the competitive attempt before claiming rewards.", "reward-note");
    const present = data.pending ? await Promise.all(Object.entries(data.sources).map(([source, title]) => {
      const group = add(main, "section", "", "reward-group");
      group.hidden = true;
      add(group, "h2", title);
      return showAwards(group, source, data, token);
    })) : [];
    if (token !== generation) return;
    if (!present.some(Boolean)) add(main, "p", "No pending rewards.", "empty");
  }

  async function open(name = current) {
    current = name;
    clearTimeout(dayTimer);
    const token = ++generation;
    notice("");
    content.replaceChildren();
    content.setAttribute("aria-busy", "true");
    try {
      const data = await request("/course/rewards");
      if (token !== generation) return;
      summary(data, name);
      if (name === "achievements") achievements(data);
      else if (name === "daily") {
        daily(data);
        dayTimer = window.setTimeout(() => {
          if (visible() && current === "daily") open();
        }, data.day_seconds_remaining * 1000 + 250);
      }
      else if (name === "inventory") inventory(data);
      else await rewards(data, token);
    } catch (error) {
      if (token === generation) notice(error.message, true);
    } finally {
      if (token === generation) content.setAttribute("aria-busy", "false");
    }
  }

  return {open, leave() {
    generation++;
    clearTimeout(dayTimer);
  }};
}

export function shieldControl({request, resume, openInventory}) {
  const trigger = document.querySelector("#workspace-shields");
  const counter = document.querySelector("#workspace-shield-count");
  const dialog = document.querySelector("#shield-dialog");
  const basicConfirm = document.querySelector("#confirm-dialog");
  const feedback = document.querySelector("#shield-feedback");
  const quote = document.querySelector("#shield-quote");
  const economy = document.querySelector("#shield-economy");
  const actions = [...dialog.querySelectorAll("[data-shield-choice]")];
  const format = value => BigInt(value).toLocaleString("en-US");
  let currentChoice;
  let prompted;
  let saving = false;

  function show() {
    if (currentChoice && !dialog.open && !basicConfirm.open) {
      feedback.textContent = "";
      prompted = currentChoice.attempt_id;
      dialog.showModal();
    }
  }

  function render(state) {
    trigger.hidden = !state;
    if (!state) return;
    counter.textContent = state.shields;
    currentChoice = state.shield_choice;
    trigger.toggleAttribute("data-choice", Boolean(currentChoice));
    trigger.setAttribute("aria-label", currentChoice ? "Protect your streak" :
      state.shields + " Streak Shields available. View inventory.");
    if (currentChoice) {
      const before = currentChoice.streak_bonus_reduction;
      const after = currentChoice.streak_bonus_reduction_after;
      actions.find(action => action.dataset.shieldChoice === "protect").disabled = saving || !currentChoice.can_protect;
      economy.textContent = !currentChoice.can_protect ?
        `You need ${currentChoice.cost} ${currentChoice.cost === 1 ? "Streak Shield" : "Streak Shields"} to protect this defeat.` :
        currentChoice.streak_bonus_at_cap && before === after ?
        `Streak bonus reduction stays at ${before}%. This protection adds no further reduction.` :
        after === 0 ? "Full protection. The streak bonus stays at 0% reduction." :
          `Streak bonus reduction: ${before}% → ${after}%.${currentChoice.streak_bonus_at_cap ? " The reduction reaches its limit." : ""}`;
      quote.replaceChildren();
      for (const [label, value] of [
        ["Current MMR", format(currentChoice.mmr)], ["Current Hardcore streak", "×" + currentChoice.streak],
        ["Timeout penalty", "−" + format(currentChoice.penalty) + " MMR"],
        ["MMR lost if you accept defeat", format(currentChoice.effective_loss)],
        ["Protection cost", format(currentChoice.cost) + (currentChoice.cost === 1 ? " shield" : " shields")],
        ["Streak Shields available", format(currentChoice.inventory)],
        ["Remaining after protection", currentChoice.remaining === null ? "—" : format(currentChoice.remaining)],
        [currentChoice.can_protect ? "Protected defeats after protection" : "Protected defeats",
          format(currentChoice.protected_defeats + Number(currentChoice.can_protect))],
      ]) {
        const row = add(quote, "div");
        add(row, "dt", label);
        add(row, "dd", value);
      }
      if (prompted !== currentChoice.attempt_id) show();
    } else if (dialog.open && !saving) {
      dialog.close();
    }
  }

  function leave() {
    prompted = undefined;
    currentChoice = undefined;
    if (dialog.open) dialog.close();
  }

  trigger.addEventListener("click", () => currentChoice ? show() : openInventory());
  basicConfirm.addEventListener("close", () => {
    if (currentChoice && prompted !== currentChoice.attempt_id) show();
  });
  document.querySelector("#shield-close").addEventListener("click", () => dialog.close());
  for (const action of actions) {
    action.addEventListener("click", async () => {
      if (!currentChoice || saving || (action.dataset.shieldChoice === "protect" && !currentChoice.can_protect)) return;
      saving = true;
      actions.forEach(item => { item.disabled = true; });
      try {
        await request("/course/ranked/shield", "POST", new URLSearchParams({
          attempt: currentChoice.attempt_id, mmr: currentChoice.mmr, decision: action.dataset.shieldChoice,
        }));
        dialog.close();
      } catch (error) {
        feedback.textContent = error.message;
      } finally {
        saving = false;
        actions.forEach(item => { item.disabled = item.dataset.shieldChoice === "protect" && !currentChoice?.can_protect; });
        resume();
      }
    });
  }
  return {render, leave};
}
