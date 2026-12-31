import {immersiveAppearance, rankVisuals, setRankMedal} from "./rank-medal.js";

const crimsonLightning = {
  shadow: "#ed1948", arc: "#920327", channel: "#ff3154", core: "#fff2f4",
  reflectionShadow: "#cb1641", reflection: "#f33958",
};

const skullEvolutions = [
  {threshold: 30, label: "Super Hardcore", ultimate: true, tracks: 16, rate: 1.42, extent: 1.4, branchStep: 3, intensity: 1.25},
  {threshold: 15, label: "Hardcore evolution II", tracks: 12, rate: 1.2, extent: 1.2, branchStep: 4, intensity: 1.12},
  {threshold: 5, label: "Hardcore evolution I", tracks: 9, rate: 1.05, extent: 1.06, branchStep: 5, intensity: 1.04},
];

export function controls({request, showMessage, append, confirmAction, resume, historyTable, refreshRankOverview, starsFor}) {
  const clock = document.querySelector("#terminal-time");
  const difficulty = document.querySelector("#terminal-difficulty");
  const hardcoreBadge = document.querySelector("#terminal-hardcore");
  const status = document.querySelector("#attempt-state");
  const abandon = document.querySelector("#workspace-abandon");
  const abandonTip = document.querySelector("#abandon-tip");
  let selectedKey;
  let submittingAbandonment = false;
  let timer;
  const rankedPath = "/course/ranked";
  const format = value => BigInt(value).toLocaleString("en-US");
  let rankRequest = 0;
  let guide;
  const preview = document.querySelector("#rank-preview");
  let subdivisions;
  let hoveredMedal;
  let focusedMedal;
  let shownMedal;

  function positionPreview() {
    if (!shownMedal) return;
    const anchor = shownMedal.getBoundingClientRect();
    const accountMedal = document.querySelector("#rank-medal");
    const accountWidth = accountMedal.getBoundingClientRect().width;
    const current = rankVisuals[accountMedal.parentElement.dataset.rank];
    const target = rankVisuals[shownMedal.dataset.rank];
    const gap = 8;
    const header = document.querySelector(".app-header").getBoundingClientRect().bottom;
    const viewport = document.documentElement.clientWidth;
    if (!anchor.width || anchor.bottom <= header || anchor.top >= innerHeight) {
      closePreview();
      return;
    }
    const above = anchor.top - Math.max(0, header) - 2 * gap;
    const below = innerHeight - anchor.bottom - 2 * gap;
    const preferred = accountWidth * .9 * Math.min(1, (current?.silhouette ?? target.silhouette) / target.silhouette);
    const width = Math.min(preferred, viewport - 2 * gap, Math.max(above, below));
    if (width < 40) {
      closePreview();
      return;
    }
    const left = Math.max(gap, Math.min(anchor.left + (anchor.width - width) / 2, viewport - width - gap));
    const top = above >= width ? anchor.top - width - gap : anchor.bottom + gap;
    Object.assign(preview.style, {width: width + "px", left: left + "px", top: top + "px"});
  }

  function updatePreview() {
    const trigger = document.documentElement.dataset.appearance === "minimal" ? undefined : hoveredMedal ?? focusedMedal;
    if (trigger === shownMedal) return;
    shownMedal?.removeAttribute("aria-describedby");
    shownMedal = trigger;
    preview.replaceChildren();
    preview.hidden = !trigger;
    if (!trigger) return;
    trigger.setAttribute("aria-describedby", preview.id);
    const name = trigger.dataset.rank;
    const image = append(preview, "", "img");
    image.className = "rank-medal";
    setRankMedal(image, {name}, 120000);
    image.loading = "eager";
    positionPreview();
  }

  function closePreview() {
    hoveredMedal = focusedMedal = undefined;
    updatePreview();
  }

  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && shownMedal) closePreview();
  });
  document.querySelectorAll("[data-view]").forEach(button => button.addEventListener("click", closePreview));
  document.addEventListener("visibilitychange", () => { if (document.hidden) closePreview(); });
  document.addEventListener("academy-appearance", closePreview);
  window.addEventListener("scroll", positionPreview, {passive: true});
  window.addEventListener("resize", positionPreview);

  async function overviewRank(isCurrent) {
    const generation = ++rankRequest;
    const {account, workspace} = await request(rankedPath);
    if (!account || generation !== rankRequest || !isCurrent()) return;
    drawAccountRank(account);
    guide ??= request(`${rankedPath}/guide`).catch(error => {
      guide = undefined;
      throw error;
    });
    const rules = await guide;
    if (generation === rankRequest && isCurrent()) {
      if (!subdivisions) drawGuide(rules);
      document.querySelector("#hardcore-state").textContent =
        workspace.hardcore ? "Enabled for this study session." : "Off for this study session.";
      document.querySelector("#overview-guide").hidden = false;
    }
  }

  function drawGuide(rules) {
    const ladder = document.querySelector("#rank-ladder");
    subdivisions = rules.subdivisions;
    for (const item of subdivisions.filter(({stars}) => stars === 1)) {
      const tier = append(ladder, "", "li");
      tier.className = "rank-tier";
      tier.dataset.minimum = item.minimum;
      const trigger = append(tier, "", "button");
      trigger.type = "button";
      trigger.className = "rank-tier-medal";
      trigger.dataset.rank = item.name;
      trigger.setAttribute("aria-label", `${item.name} medal preview`);
      const medal = append(trigger, "", "img");
      medal.src = `/assets/medal-academy-${rankVisuals[item.name].art}.webp`;
      medal.loading = "lazy";
      medal.decoding = "async";
      medal.alt = "";
      append(tier, item.name, "strong");
      append(tier, `${format(item.minimum)} MMR`, "span").className = "muted";
      trigger.addEventListener("pointerenter", () => { hoveredMedal = trigger; updatePreview(); });
      trigger.addEventListener("pointerleave", () => { hoveredMedal = undefined; updatePreview(); });
      trigger.addEventListener("focus", () => {
        if (trigger.matches(":focus-visible")) { focusedMedal = trigger; updatePreview(); }
      });
      trigger.addEventListener("blur", () => { focusedMedal = undefined; updatePreview(); });
      trigger.addEventListener("click", event => {
        if ((event.detail === 0 || event.pointerType === "touch") && shownMedal !== trigger) {
          focusedMedal = trigger;
          updatePreview();
        }
      });
    }
    const scores = rules.scores.map(({difficulty, hardcore, win, expiry, abandon}) => [
      hardcore ? `${difficulty} Hardcore` : difficulty, `+${format(win)}`,
      `−${format(expiry)}`, `−${format(abandon)}`,
    ]);
    document.querySelector("#overview-rules")?.removeAttribute("hidden");
    const scoreTable = document.querySelector("#assessment-scores");
    historyTable(scoreTable, "MMR per attempt before streaks and the 0 MMR floor",
      ["Assessment", "Base win", "Timeout", "Abandon"], scores);
    const minimum = rules.early_minimum_seconds;
    document.querySelector("#assessment-time").textContent =
      "Workspace shows the limit for each exercise. " +
      (minimum == null ? "" : `The first 20 required exercises have a base limit of at least ${duration(minimum)}. `) +
      "The clock starts with the attempt and keeps running through reloads, disconnects and sign-out. " +
      "A verified result captured before the deadline wins. You can retry an incorrect result while time remains. " +
      "Finishing after a timeout still earns academic completion. Streak Shields can protect MMR and a Hardcore streak after a timeout.";
    document.querySelector("#assessment-decay").textContent =
      `MMR has a floor of 0. Each full day after ${rules.decay_grace_days} days of inactivity costs ${format(rules.decay_per_day)} MMR. ` +
      "Sign in or interact with Academy to reset the inactivity clock. A technical void carries no MMR penalty.";
    const gain = document.querySelector("#hardcore-gain");
    gain.textContent = `×${rules.hardcore_gain}`;
    document.querySelector("#hardcore-reward").textContent = `${gain.textContent} base MMR rewards`;
    syncOutlines();
    markSubdivision(document.querySelector("#rank-mmr").dataset.mmr);
  }

  function markSubdivision(mmr) {
    if (!subdivisions) return;
    const balance = BigInt(mmr);
    const upcoming = item => BigInt(item.minimum) > balance;
    const next = subdivisions.find(upcoming);
    const nextTier = subdivisions.find(item => item.stars === 1 && upcoming(item));
    const distance = item => format(BigInt(item.minimum) - balance);
    const subdivision = next ? `${distance(next)} MMR to ${next.name} ${next.subdivision}.` :
      "You have reached the highest subdivision.";
    const tier = nextTier && nextTier !== next ? ` ${distance(nextTier)} MMR to ${nextTier.name}.` : "";
    document.querySelector("#rank-next-threshold").textContent = subdivision + tier;
  }

  function drawAccountRank({rank, mmr, peak, streak, longest}) {
    const name = `${rank.name} ${rank.subdivision}`;
    const medal = document.querySelector("#rank-medal");
    setRankMedal(medal, rank, mmr);
    medal.closest(".rank-display").hidden = false;
    document.querySelector("#rank-name").textContent = name;
    starsFor(document.querySelector("#rank-stars"), rank);
    const rating = document.querySelector("#rank-mmr");
    rating.textContent = `${format(mmr)} MMR`;
    rating.hidden = false;
    rating.dataset.mmr = mmr;
    markSubdivision(mmr);
    document.querySelector("#overview-peak").textContent = format(peak);
    document.querySelector("#overview-streak").textContent = format(streak);
    document.querySelector("#overview-longest").textContent = format(longest);
    document.querySelector("#overview-rating").hidden = false;
  }

  function restriction(hardcore) {
    for (const name of ["examples-tab", "hints-tab"]) {
      document.getElementById(name).hidden = hardcore;
    }
  }

  function duration(seconds) {
    return String(Math.floor(seconds / 60)).padStart(2, "0") + ":" + String(seconds % 60).padStart(2, "0");
  }

  function abandonmentText(quote) {
    const penalty = format(quote.penalty);
    const effective = format(quote.effective_loss);
    const remaining = format(quote.remaining_mmr);
    const streak = quote.hardcore ? " This records a Hardcore loss and resets the current Hardcore streak." : "";
    return "Abandonment penalty " + penalty + " MMR. Your rating will lose " + effective +
      " MMR and finish at " + remaining + " MMR." + streak;
  }

  function assessmentFor(key) {
    return request(rankedPath + "?exercise=" + encodeURIComponent(key));
  }

  function showAttemptStatus(message, visible = false) {
    status.textContent = message;
    status.classList.toggle("visually-hidden", !visible);
  }

  function render(exercise, state) {
    clearInterval(timer);
    selectedKey = exercise?.id;
    const attempt = state?.selected;
    const active = attempt && attempt.result === null;
    const hardcore = Boolean(attempt?.hardcore ?? (state?.hardcore_available && state.workspace.hardcore));
    restriction(Boolean(active && hardcore));
    difficulty.hidden = !exercise?.difficulty;
    difficulty.textContent = exercise?.difficulty ?? "";
    hardcoreBadge.hidden = !hardcore;
    clock.hidden = state?.limit == null;
    if (!active) clock.textContent = state?.limit == null ? "" : duration(state.limit);
    clock.title = state?.limit == null ? "" : "Designated time " + duration(state.limit);
    clock.setAttribute("aria-label", "Exercise time");
    const penalties = state?.hardcore_penalties;
    document.querySelector("#hardcore-penalty-tip").textContent = penalties && !active ?
      `Timeout costs up to ${format(penalties.expiry)} MMR. Abandoning costs up to ${format(penalties.abandon)} MMR.` :
      "The balance has a 0 MMR floor.";
    abandon.setAttribute("aria-disabled", String(!state?.abandonment));
    abandonTip.textContent = state?.abandonment ? abandonmentText(state.abandonment) :
      "Available while a timed attempt is active.";
    if (state?.account) {
      drawAccountRank(state.account);
      earnedStreak = state.account.streak;
      showHardcoreArtwork(attempt?.result === "Win" && attempt.hardcore);
    }
    if (!exercise) {
      showAttemptStatus("");
      return;
    }
    if (state?.shield_choice?.exercise === exercise.id) {
      clock.hidden = false;
      clock.textContent = "Shield";
      clock.title = "Shield decision pending";
      clock.setAttribute("aria-label", "Shield decision pending");
      showAttemptStatus("Shield decision pending");
      abandonTip.textContent = "Resolve the protection decision.";
      return;
    }
    if (active) {
      const deadline = performance.now() + (attempt.deadline - state.server_time) * 1000;
      showAttemptStatus(state.pending_work ? "Preparing timed work" : "Attempt in progress · limit " + duration(state.limit),
        state.pending_work);
      function update() {
        const remaining = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
        clock.textContent = duration(remaining);
        if (remaining === 0 || state.pending_work) {
          abandon.setAttribute("aria-disabled", "true");
          if (remaining === 0) {
            showAttemptStatus("Time elapsed · checking result", true);
            abandonTip.textContent = "The time limit has elapsed.";
          }
          clearInterval(timer);
          timer = setInterval(() => { if (selectedKey === exercise.id) resume(); }, 1100);
        }
      }
      timer = setInterval(update, 200);
      update();
      return;
    }
    const label = exercise.completed || attempt?.result === "Win" ? "Complete" :
      attempt?.result === "Protected Defeat" ? "Protected Defeat" :
      state?.outcome?.reason === "expired" ? "Time expired" :
      state?.outcome?.reason === "abandoned" ? "Attempt abandoned" :
      attempt?.result === "Void" ? "Void" :
      exercise.parent_unit ? "Untimed review" : "Ready to start";
    if (attempt?.result) clock.textContent = label;
    if (state?.protected_wait) {
      showAttemptStatus("This activity is part of the protected introduction. Finish & Exit to leave Hardcore before starting it.", true);
    } else if (attempt && label !== "Complete") {
      clock.hidden = true;
      showAttemptStatus(label + " · academic completion available", true);
    } else {
      showAttemptStatus(label);
    }
  }

  abandon.addEventListener("click", async () => {
    if (abandon.getAttribute("aria-disabled") === "true" || submittingAbandonment || !selectedKey) return;
    const key = selectedKey;
    submittingAbandonment = true;
    try {
      const state = await assessmentFor(key);
      if (selectedKey !== key || !state.abandonment) return;
      const confirmed = await confirmAction({title: "Abandon attempt?", message: abandonmentText(state.abandonment),
                                             action: "Abandon attempt", destructive: true});
      if (!confirmed || selectedKey !== key) return;
      await request(rankedPath + "/" + key + "/abandon", "POST");
      refreshRankOverview();
    } catch (error) {
      showMessage(error.message, "error");
    } finally {
      submittingAbandonment = false;
      if (selectedKey === key) resume();
    }
  });

  const skull = document.querySelector("#workspace-hardcore");
  const artwork = skull.querySelector("img");
  const evolutionLabel = document.querySelector("#hardcore-evolution");
  const gain = document.querySelector("#hardcore-gain");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let outlineGeneration = 0;
  let disposeSkull;
  let disposeGain;
  let evolution;
  let evolutionFlash;
  let previousStreak;
  let earnedStreak = 0;

  function syncOutlines() {
    const generation = ++outlineGeneration;
    disposeSkull?.();
    disposeSkull = undefined;
    if (!immersiveAppearance() || motion.matches) {
      evolutionFlash?.cancel();
      disposeGain?.();
      disposeGain = undefined;
      return;
    }
    import("./rank-vfx.js").then(({watchOutlineLightning}) => {
      if (generation !== outlineGeneration) return;
      disposeSkull = watchOutlineLightning(skull, artwork, evolution ? undefined : "aria-pressed",
        evolution ? {...evolution, colors: crimsonLightning} : {tracks: 9});
      if (gain.textContent && !disposeGain) disposeGain = watchOutlineLightning(gain.parentElement, gain);
    }).catch(() => {});
  }

  function showHardcoreArtwork(confirmedWin = false) {
    const streak = earnedStreak;
    const next = skullEvolutions.find(({threshold}) => streak >= threshold);
    const upgraded = confirmedWin && next && previousStreak != null && previousStreak < next.threshold;
    previousStreak = streak;
    const label = next?.label ?? "Hardcore";
    hardcoreBadge.textContent = next?.ultimate ? label : "Hardcore";
    evolutionLabel.hidden = !next;
    evolutionLabel.textContent = `${label} · ${streak} consecutive Hardcore wins`;
    if (next === evolution) return;
    evolution = next;
    evolutionFlash?.cancel();
    skull.dataset.evolution = next?.threshold ?? "base";
    artwork.src = next ? `/assets/hardcore-skull-${next.threshold}.webp` : "/assets/hardcore-skull.webp";
    syncOutlines();
    if (upgraded && immersiveAppearance() && !motion.matches) {
      artwork.decode().then(() => {
        if (next !== evolution || !immersiveAppearance() || motion.matches || !artwork.getClientRects().length) return;
        evolutionFlash = artwork.animate([
          {opacity: .55, transform: "scale(.91)", filter: "drop-shadow(0 0 3px #e61947)"},
          {opacity: 1, transform: "scale(1)", filter: "drop-shadow(0 0 9px #e61947)", offset: .42},
          {opacity: 1, transform: "scale(1)", filter: "none"},
        ], {duration: 560, easing: "ease-out"});
      }).catch(() => {});
    }
  }

  document.addEventListener("academy-appearance", syncOutlines);
  motion.addEventListener("change", syncOutlines);
  syncOutlines();
  return {assessmentFor, render, overviewRank};
}
