"use strict";

const workspaceControls = document.querySelector("#workspace-controls");
const previousExercise = document.querySelector("#previous-exercise");
const nextExercise = document.querySelector("#next-exercise");
const exercisePanel = document.querySelector("#exercise");
const exerciseOutput = document.querySelector("#exercise-output");
let exerciseReady = false;
let workspaceRefresh;
const assessment = document.querySelector("#assessment");
const assessmentArguments = document.querySelector("#assessment-arguments");
const panels = Array.from(document.querySelectorAll("[data-panel]"));
const tabs = Array.from(document.querySelectorAll("[data-view]"));
let currentView = "overview";
const viewScroll = new Map();
let viewInitialized = false;
let progressDirty = true;
let settingsShown = false;
let viewTransition;
const exerciseButtons = Array.from(document.querySelectorAll("[data-operation]"));
const courseSummary = "/course?view=summary";
const autoMenu = document.querySelector("#workspace-auto");
const workspaceAutoNext = document.querySelector("#workspace-auto-next");
const workspaceAutoStart = document.querySelector("#workspace-auto-start");
const hardcoreControl = document.querySelector("#workspace-hardcore");
const hardcoreStateLabel = hardcoreControl.querySelector(".hardcore-state-label");
const hardcoreContainer = document.querySelector("#hardcore-control");
let hardcorePending = false;
const startAttempt = document.querySelector("#start-attempt");
const preparation = document.querySelector("#assessment-controls");
const workspaceFinish = document.querySelector("#workspace-finish");
let courseData;
let assessmentUI;
let academicProgress;
let rewardUI;
let rapidUI;
let shieldUI;
let challengeSection = "achievements";
const challengeTabs = [...document.querySelectorAll("[data-challenge-tab]")];
const rewardView = document.querySelector("#reward-view");
let renderedCatalog;
let currentUnit;
let currentExercise;
let selection = 0;
let running = false;
let exiting = false;
let pendingAdvance;
let currentAssessment;
const preparedUnits = new Map();
let preparations = Promise.resolve();
let sessionWrites = Promise.resolve();

async function request(path, method = "GET", body) {
  const headers = typeof body === "string" ? {"Content-Type": "application/json"} : undefined;
  const response = await fetch(path, {method, body, headers, credentials: "same-origin"});
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

function append(parent, text, tag = "p") {
  const item = document.createElement(tag);
  item.textContent = text;
  parent.append(item);
  return item;
}

function nextActivity() {
  return activityById(courseData.next_required);
}

function openChallenges(section = challengeSection) {
  const available = challengeTabs.filter(tab => !tab.hidden);
  const selected = available.find(tab => tab.dataset.challengeTab === section) ??
    available.find(tab => tab.dataset.challengeTab === "achievements");
  challengeSection = selected.dataset.challengeTab;
  const rapid = challengeSection === "rapid-fire";
  if (!rapid) rapidUI?.leave();
  else rewardUI.leave();
  for (const tab of challengeTabs) {
    tab.setAttribute("aria-selected", String(tab === selected));
    tab.tabIndex = tab === selected ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = tab !== selected;
  }
  history.replaceState(null, "", `#challenges/${challengeSection}`);
  if (rapid) rapidUI.open();
  else {
    document.getElementById(selected.getAttribute("aria-controls")).append(rewardView);
    rewardUI.open(challengeSection);
  }
}

function openView(name, enter = true) {
  let section;
  if (name === "achievements" || name === "rapid-fire" || name.startsWith("challenges/")) {
    section = name.startsWith("challenges/") ? name.slice("challenges/".length) : name;
    name = "challenges";
  }
  if (!panels.some(panel => panel.dataset.panel === name) || (name === "challenges" && !rewardUI)) name = "overview";
  if (viewInitialized && name === currentView) return;
  const followWorkspace = name === "path" && currentView === "workspace" && currentUnit;
  if (name !== "workspace" && currentView === "workspace" && !courseData?.assessments) {
    const exercise = currentExercise?.id;
    if (exercise) changeWorkspace({exercise, leave: "true"}).catch(() => {});
  }
  const changed = currentView !== name;
  if (changed && currentView === "challenges") {
    rapidUI?.leave();
    rewardUI.leave();
  }
  if (changed) viewScroll.set(currentView, window.scrollY);
  viewInitialized = true;
  currentView = name;
  if (name !== "workspace") {
    shieldUI?.leave();
    clearTimeout(pendingAdvance);
    if (changed && courseData?.assessments && courseData.workspace.advance && !exiting) {
      changeWorkspace({session: courseData.workspace.session, pause_advance: "true"}).catch(() => {});
    }
  }
  if (changed) autoMenu.open = false;
  panels.forEach(panel => { panel.hidden = panel.dataset.panel !== name; });
  if (changed) {
    viewTransition?.cancel();
    if (name !== "challenges" && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      const panel = panels.find(item => !item.hidden);
      const content = name === "workspace" ? panel.querySelector(".lesson-side") : panel;
      viewTransition = content.animate([{opacity: 0.88}, {opacity: 1}],
        {duration: 140, easing: "ease-out"});
    }
  }
  for (const tab of tabs) {
    if (tab.dataset.view === name) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  history.replaceState(null, "", `#${name}`);
  if (followWorkspace) {
    const previousStage = selectedStage;
    selectedStage = currentUnit.chapter ?? currentUnit.stage;
    const revealReview = reviewActivity(currentExercise) && !expandedReviews.has(currentUnit.id);
    if (revealReview) expandedReviews.add(currentUnit.id);
    if (!expandedUnits.has(currentUnit.id) || selectedStage !== previousStage || revealReview) {
      expandedUnits.add(currentUnit.id);
      drawPathPage();
    }
  }
  window.scrollTo(0, viewScroll.get(name) ?? 0);
  if (name === "challenges") openChallenges(section);
  if (name === "progress" && courseData && progressDirty) {
    drawReport();
  }
  if (name === "overview" && courseData) refreshRankOverview();
  if (name === "settings" && courseData && !settingsShown) {
    settingsShown = true;
    drawStandingArchive();
  }
  if (name === "workspace" && courseData) {
    if (courseData.assessments && changed && enter) openWorkspace();
    else if (!courseData.assessments && currentExercise) trackWorkspace(currentExercise).catch(() => {});
  }
}

function choose(unit, exercise) {
  openView("workspace", false);
  select(unit, exercise, {enter: true});
}

function activityById(key) {
  for (const unit of courseData.units) {
    const exercise = unit.exercises?.find(item => item.id === key);
    if (exercise) return {unit, exercise};
  }
  const review = courseData.reviews.find(item => item.id === key);
  return review ? {unit: courseData.units.find(unit => unit.id === review.parent_unit), exercise: review} : null;
}

function reviewActivity(exercise) {
  return Boolean(exercise?.parent_unit);
}

function icon(name) {
  const element = document.createElement("span");
  element.className = `icon icon-${name}`;
  element.setAttribute("aria-hidden", "true");
  return element;
}

function starsFor(element, rank) {
  element.textContent = "★".repeat(rank.stars) + "☆".repeat(5 - rank.stars);
  element.setAttribute("aria-label", `Academy subdivision: ${rank.stars} of 5 stars`);
}

function badge(parent, label, tone) {
  const element = append(parent, label, "span");
  element.className = "badge";
  if (tone) element.dataset.tone = tone;
  return element;
}

function meter(element, count, total) {
  element.max = Math.max(1, total);
  element.value = count;
}

function unitTotal(unit) {
  return unit.exercise_count + unit.mastery_count;
}

function activityDetails(unit, exercise, displayDifficulty = true) {
  const position = reviewActivity(exercise) ? "Optional review" :
    `Activity ${unit.exercises.findIndex(item => item.id === exercise.id) + 1} of ${unitTotal(unit)}`;
  return [position, exercise.mastery ? "Mastery challenge" : "", exercise.command, displayDifficulty ? exercise.difficulty : ""]
    .filter(Boolean).join(" · ");
}

function unitStatus(unit) {
  if (unit.locked) return ["Locked", "", "lock"];
  if (unit.complete) return ["Completed", "success", "circle-check"];
  if (nextActivity()?.unit.id === unit.id) return ["Current", "current", "player-play"];
  return ["Available", "", "file-description"];
}

function drawOverview() {
  const next = nextActivity();
  const current = next?.unit ?? courseData.units.findLast(unit => unit.complete);
  document.querySelector("#overview-continue").disabled = !next;
  document.querySelector("#overview-unit").textContent = current?.title ?? "Current release complete";
  document.querySelector("#overview-next").textContent = next?.exercise.title ?? "Current release complete";
  document.querySelector("#overview-task").textContent = courseData.next_task?.replaceAll("`", "") ??
    (next ? "Prepare in Workspace before starting the timed exercise." : "You can revisit completed activities.");
  document.querySelector(".overview-ranked").hidden = courseData.assessments;
  if (!courseData.assessments) drawOverviewRank();
  const percent = Math.floor(100 * courseData.completed / courseData.total);
  document.querySelector("#global-percent").textContent = `${percent}%`;
  document.querySelector("#global-count").textContent = `${courseData.completed} of ${courseData.total} required activities complete`;
  meter(document.querySelector("#global-progress"), courseData.completed, courseData.total);
  meter(document.querySelector("#unit-progress"), current?.completed_count ?? 0, current ? unitTotal(current) : 0);
  document.querySelector("#unit-progress-label").textContent = current ?
    `${current.completed_count} / ${unitTotal(current)} complete` : "";
  const checklist = document.querySelector("#overview-activities");
  checklist.replaceChildren();
  if (current) {
    for (const exercise of current.exercises) {
      const row = append(checklist, "", "li");
      const name = exercise.completed ? "circle-check" : exercise.locked ? "lock" : "player-play";
      row.dataset.tone = exercise.completed ? "success" : exercise.id === next?.exercise.id ? "current" : "";
      row.append(icon(name));
      append(row, exercise.title);
    }
  }
}

function drawOverviewRank() {
  const rank = courseData.rank;
  const medal = document.querySelector("#rank-medal");
  medal.src = `/assets/${rank.medal}`;
  medal.hidden = false;
  medal.closest(".rank-display").hidden = false;
  medal.dataset.rank = rank.name;
  medal.alt = `${rank.name} medal`;
  document.querySelector("#rank-name").textContent = `${rank.name} ${rank.subdivision}`;
  starsFor(document.querySelector("#rank-stars"), rank);
  document.querySelector("#overview-count").textContent = `${rank.completed} / ${rank.total} ranked`;
  const division = rank.index * 5 + rank.stars - 1;
  const divisionStart = Math.ceil(division * rank.total / 40);
  const nextRank = rank.next;
  const step = rank.completed - divisionStart;
  meter(document.querySelector("#overview-progress"), nextRank ? step : 1, nextRank ? step + nextRank.remaining : 1);
  document.querySelector("#rank-next").textContent = nextRank ?
    `Next: ${nextRank.name} ${nextRank.subdivision} after ${nextRank.remaining} more ranked activit${nextRank.remaining === 1 ? "y" : "ies"}.` :
    "Top subdivision reached.";
}

function unitCounts(unit) {
  const practice = unit.exercise_count;
  const mastery = unit.mastery_count;
  const exercises = `${practice} exercise${practice === 1 ? "" : "s"}`;
  return mastery ? `${exercises} + ${mastery} mastery challenge${mastery === 1 ? "" : "s"}` : exercises;
}

const stageIntroductions = new Map([
  ["Shell and files", "Orient yourself in Bash, navigate Linux paths and save command output in a working directory."],
  ["Composition and text", "Connect commands with streams, search files and logs, and turn raw output into filtered, ordered records."],
  ["File operations and documentation", "Find authoritative command documentation, inspect file metadata and manage paths and files in disposable workspaces."],
  ["Text processing and composition", "Transform and reconcile records, compare inventories and combine streams while checking command exit status."],
  ["Bash scripting", "Write repeatable shell scripts that validate inputs and handle options predictably."],
  ["Linux internals and administration", "Explain how identity and permissions shape access. Inspect processes, resource limits, memory and hardware using Linux evidence."],
  ["Storage, services and packages", "Account for disk and inode use, verify archives, inspect Debian package state and interpret service evidence."],
  ["Networking and defensive analysis", "Inspect interfaces, routes, listening sockets, HTTP and TLS on private fixtures. Use integrity and authentication records to explain observations."],
  ["Professional tools", "Use Vim to make, save and verify edits to operational files."],
  ["Integrated troubleshooting", "Correlate records from multiple sources and produce a verified diagnosis of an operational failure."],
  ["Native Debian labs", "Apply administration skills in Debian labs covering compression, services, local DNS, package inventories, CPU affinity and staged key records."],
  ["Command fluency", "Resolve ambiguous command names, control directory state and locate documentation in the installed system."],
  ["Text and data operations", "Select, transform and reconcile records. Preserve filename boundaries and verify byte-level results."],
  ["Native file operations", "Change filesystem state in disposable directories and verify archive and byte integrity."],
  ["Bash administration", "Control jobs and exit status, validate shell inputs and compose streams into repeatable checks for staged service contracts."],
  ["Native system observation", "Correlate kernel, identity, mount, service and package records to explain system state."],
  ["Private network diagnostics", "Observe isolated TCP and UDP endpoints and interpret which sockets are available and listening."],
  ["Integrated diagnosis", "Reconstruct incidents and operational outcomes using telemetry, thresholds and corroborating records."],
  ["Professional file editing", "Apply precise edits to staged configuration files and verify the resulting contents."],
]);

let selectedStage = null;
const expandedUnits = new Set();
const expandedReviews = new Set();
const collapsedCareerCards = new Set();

function careerGreeting(greeting) {
  const name = courseData.learner_name;
  return name ? `${greeting}, ${name}.` : `${greeting}.`;
}

function updateDisplayName(name) {
  courseData.learner_name = name;
  for (const title of document.querySelectorAll("[data-career-greeting]")) {
    title.textContent = careerGreeting(title.dataset.careerGreeting);
  }
}

function careerCard(list, stage, previous, index) {
  const row = append(list, "", "li");
  row.className = "surface career-card";
  const locked = !stage.earned;
  const hiring = !previous;
  row.dataset.kind = locked ? "locked" : hiring ? "hire" : "promotion";
  const details = append(row, "", "details");
  details.open = !collapsedCareerCards.has(stage.id);
  details.addEventListener("toggle", () => {
    if (details.open) collapsedCareerCards.delete(stage.id);
    else collapsedCareerCards.add(stage.id);
  });
  const summary = append(details, "", "summary");
  summary.append(icon(locked ? "lock" : "file-description"));
  append(summary, hiring ? "Welcome to Jacnix Technologies" : locked ? "Upcoming promotion" : "Professional promotion", "strong");
  summary.append(icon("chevron-right"));
  const body = append(details, "", "div");
  body.className = "career-card-body";
  if (!locked) {
    const image = append(body, "", "img");
    image.className = "career-photo";
    image.src = "/assets/" + (stage.image ?? "career-onboarding.png");
    image.alt = "";
    image.addEventListener("error", () => { image.src = "/assets/career-onboarding.png"; }, {once: true});
  }
  const statement = append(body, "", "div");
  append(statement, "Jacnix Technologies").className = "career-company";
  const greeting = hiring ? "Welcome aboard" : "Congratulations";
  const title = append(statement, locked ? "Next role · " + stage.role : careerGreeting(greeting), "h3");
  if (!locked) title.dataset.careerGreeting = greeting;
  append(statement, locked ? "Complete the required activities through " + previous.title + " to earn this promotion." :
    stage.card).className = "muted";
  const definitions = append(body, "", "dl");
  definitions.className = "career-detail";
  const fields = [[`Chapter ${index + 1}`, stage.title], ["Department", "Infrastructure & Operations"]];
  if (previous) fields.push(["Previous role", previous.role]);
  fields.push([hiring ? "Your position" : locked ? "Role to earn" : "New role", stage.role]);
  for (const [label, value] of fields) {
    const field = append(definitions, "", "div");
    append(field, label, "dt");
    append(field, value, "dd");
  }
  if (locked) append(body, stage.responsibility).className = "muted";
  const actions = append(body, "", "div");
  actions.className = "career-card-actions";
  const assignments = append(actions, locked ? "View unit outline" : "View assignments", "button");
  assignments.type = "button";
  if (!locked) assignments.className = "primary";
  assignments.addEventListener("click", () => {
    const disclosure = list.querySelector(".path-unit button[aria-controls]");
    if (!disclosure) return;
    if (disclosure.getAttribute("aria-expanded") !== "true") disclosure.click();
    disclosure.focus({preventScroll: true});
    disclosure.closest(".path-unit").scrollIntoView({block: "nearest"});
  });
}

function drawPathActivity(entries, unit, exercise) {
  const item = append(entries, "", "li");
  item.className = "path-activity";
  if (exercise.id === courseData.next_required) item.dataset.nextRequired = "";
  const activityTitle = append(item, "", "div");
  const name = append(activityTitle, "");
  name.className = "path-activity-name";
  append(name, exercise.title, "span");
  if (item.hasAttribute("data-next-required")) badge(name, "Next required", "current");
  if (currentExercise?.id === exercise.id) {
    item.setAttribute("aria-current", "true");
    badge(name, "In Workspace", "current");
  }
  append(activityTitle, activityDetails(unit, exercise), "small").className = "activity-details";
  if (exercise.pipeline) append(activityTitle, "Guided pipeline", "small");
  const action = exercise.locked ? "Locked" : exercise.completed ? "Revisit" : "Open activity";
  const button = append(item, action, "button");
  button.type = "button";
  button.disabled = exercise.locked;
  button.setAttribute("aria-label", `${action} · ${exercise.title}`);
  button.addEventListener("click", () => choose(unit, exercise));
}

const chapterAccents = new Map([
  ["onboarding", "teal"], ["operations-support", "blue"],
  ["operations-automation", "violet"], ["system-administration", "gold"],
  ["service-reliability", "teal"], ["operational-assurance", "blue"],
  ["infrastructure-incidents", "rose"], ["platform-assurance", "violet"],
]);

function drawPathPage(focusStage = false) {
  const stagesByTitle = new Map();
  for (const unit of courseData.units) {
    if (!stagesByTitle.has(unit.stage)) stagesByTitle.set(unit.stage, []);
    stagesByTitle.get(unit.stage).push(unit);
  }
  const career = Boolean(courseData.career_chapters);
  const stages = career ? courseData.career_chapters.map(stage => ({
    ...stage, units: courseData.units.filter(unit => unit.chapter === stage.id),
  })) : Array.from(stagesByTitle, ([title, units]) => ({id: title, title, units}));
  if (!stages.some(stage => stage.id === selectedStage)) {
    selectedStage = courseData.current_chapter ??
      stages.find(stage => stage.units.some(unit => unit.id === nextActivity()?.unit.id))?.id ?? stages[0]?.id;
  }
  document.querySelector("#path-areas-label").textContent = career ? "Career chapters" : "Curriculum areas";
  document.querySelector("#path-items-label").textContent = career ? "Activities" : "Units";
  const path = document.querySelector("#path-units");
  const navigation = document.querySelector("#path-stages");
  path.replaceChildren();
  navigation.replaceChildren();
  document.querySelector("#path-summary").textContent =
    `${courseData.completed} of ${courseData.total} required activities complete across ${courseData.units.length} units. Reviews are optional.`;
  document.querySelector("#path-percent").textContent = `${Math.floor(100 * courseData.completed / courseData.total)}%`;
  meter(document.querySelector("#path-progress"), courseData.completed, courseData.total);
  for (const [index, stage] of stages.entries()) {
    const button = append(navigation, "", "button");
    button.type = "button";
    button.setAttribute("aria-pressed", String(stage.id === selectedStage));
    if (career) {
      button.dataset.accent = chapterAccents.get(stage.id) ?? "blue";
      const name = append(button, "", "span");
      append(name, `Chapter ${index + 1}`, "span").className = "meta chapter-meta";
      append(name, stage.role, "strong").className = "stage-name chapter-name";
      const current = stage.id === courseData.current_chapter;
      const complete = stage.units.every(unit => unit.complete);
      const locked = !stage.earned && stage.units.every(unit => unit.locked);
      const state = current ? "Current role" : complete ? "Completed" : locked ? "Locked" : "Available";
      const label = append(name, "", "span");
      label.className = "meta chapter-state";
      label.append(icon(current ? "player-play" : complete ? "circle-check" : locked ? "lock" : "file-description"), " " + state);
      const done = stage.units.reduce((sum, unit) => sum + unit.completed_count, 0);
      const total = stage.units.reduce((sum, unit) => sum + unitTotal(unit), 0);
      append(button, `${done}/${total}`, "span").className = "meta stage-count";
    } else {
      append(button, stage.title, "span").className = "stage-name";
      const unitLabel = stage.units.length === 1 ? "unit" : "units";
      append(button, `${stage.units.filter(unit => unit.complete).length}/${stage.units.length} ${unitLabel}`, "span").className = "meta stage-count";
    }
    button.addEventListener("click", () => { selectedStage = stage.id; drawPathPage(true); });
    if (focusStage && stage.id === selectedStage) button.focus({preventScroll: true});
  }
  const stage = stages.find(item => item.id === selectedStage);
  if (!stage) return;
  const panel = append(path, "", "section");
  panel.className = "surface";
  const heading = append(panel, "", "div");
  heading.className = "path-stage-head";
  heading.dataset.accent = chapterAccents.get(stage.id) ?? "blue";
  append(heading, stage.role ?? stage.title, "h2");
  const introduction = stage.responsibility ?? stageIntroductions.get(stage.title);
  if (introduction) append(heading, introduction).className = "muted";
  const tools = [...new Set(stage.units.flatMap(unit => unit.tools ?? []))].sort();
  if (tools.length) {
    append(heading, "Module Commands", "h3").className = "path-tools-title";
    append(heading, "Each module lists relevant tools and concepts. Activity instructions identify any required tools.").className = "muted";
    const list = append(heading, "", "ul");
    list.className = "path-tools";
    for (const tool of tools) append(append(list, "", "li"), tool, "code");
  }
  const completed = stage.units.reduce((sum, unit) => sum + unit.completed_count, 0);
  const total = stage.units.reduce((sum, unit) => sum + unitTotal(unit), 0);
  const stageMeter = append(heading, "", "div");
  stageMeter.className = "meter-row";
  const progress = append(stageMeter, "", "progress");
  progress.setAttribute("aria-label", `${stage.role ?? stage.title} progress`);
  meter(progress, completed, total);
  append(stageMeter, `${completed} / ${total} activities complete`, "span").className = "muted";
  const list = append(panel, "", "ol");
  list.className = "path-list";
  if (career) {
    const index = stages.indexOf(stage);
    careerCard(list, stage, stages[index - 1], index);
  }
  for (const unit of stage.units) {
    const [label, tone, marker] = unitStatus(unit);
    const row = append(list, "", "li");
    row.className = "path-unit";
    row.dataset.tone = tone;
    const header = append(row, "", "div");
    header.className = "path-unit-header";
    const names = append(header, "", "div");
    const title = append(names, "", "h3");
    title.append(icon(marker), document.createTextNode(unit.title));
    const count = unit.locked ? "" : ` · ${unit.completed_count} of ${unitTotal(unit)} complete`;
    append(names, unitCounts(unit) + count, "small");
    if (unit.tools?.length) {
      const commands = append(names, "", "small");
      append(commands, "Module Commands", "strong");
      commands.append(document.createTextNode(" · " + unit.tools.join(" · ")));
    }
    append(names, unit.unit_difficulty, "span").className = "unit-difficulty";
    if (unit.locked && !career) {
      const previous = courseData.units[courseData.units.indexOf(unit) - 1];
      if (previous) append(names, `Complete ${previous.title} first.`, "small");
    }
    const actions = append(header, "", "div");
    actions.className = "path-unit-actions";
    badge(actions, label, tone);
    if (unit.locked && !career) continue;
    const open = expandedUnits.has(unit.id);
    const toggle = append(actions, open ? "Hide activities" : "View activities", "button");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-controls", `path-activities-${unit.id}`);
    const entries = append(row, "", "div");
    entries.id = `path-activities-${unit.id}`;
    entries.dataset.activityList = "";
    entries.hidden = !open;
    toggle.addEventListener("click", () => {
      entries.hidden = !entries.hidden;
      if (entries.hidden) expandedUnits.delete(unit.id);
      else expandedUnits.add(unit.id);
      toggle.textContent = entries.hidden ? "View activities" : "Hide activities";
      toggle.setAttribute("aria-expanded", String(!entries.hidden));
    });
    const required = append(entries, "", "ol");
    required.className = "path-activity-list";
    required.setAttribute("aria-label", "Required activities");
    unit.exercises.forEach(exercise => drawPathActivity(required, unit, exercise));
    const reviews = courseData.reviews.filter(exercise => exercise.parent_unit === unit.id);
    if (reviews.length) {
      const disclosure = append(entries, "", "details");
      disclosure.className = "path-review-group";
      disclosure.open = expandedReviews.has(unit.id);
      disclosure.addEventListener("toggle", () => {
        if (disclosure.open) expandedReviews.add(unit.id);
        else expandedReviews.delete(unit.id);
      });
      append(disclosure, `Optional reviews (${reviews.length})`, "summary");
      const optional = append(disclosure, "", "ul");
      optional.className = "path-activity-list";
      reviews.forEach(exercise => drawPathActivity(optional, unit, exercise));
    }
  }
}

function reportSuggestion(parent, item) {
  const unit = courseData.units.find(unit => unit.exercises?.some(exercise => exercise.id === item.id));
  const button = append(parent, `${item.title} · ${item.reason}`, "button");
  button.type = "button";
  button.addEventListener("click", () => choose(unit, unit.exercises.find(exercise => exercise.id === item.id)));
}

function reportTable(section, label, headings, rows) {
  const wrapper = append(section, "", "div");
  wrapper.className = "table-wrap progress-scroll";
  wrapper.tabIndex = 0;
  wrapper.setAttribute("role", "region");
  wrapper.setAttribute("aria-label", label);
  const table = append(wrapper, "", "table");
  table.className = "progress-table";
  const labels = table.createTHead().insertRow();
  for (const title of headings) append(labels, title, "th").scope = "col";
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    }
  }
}

function reportBreakdown(section, label) {
  const details = append(section, "", "details");
  details.className = "progress-breakdown";
  details.setAttribute("name", "progress-breakdowns");
  append(details, label, "summary");
  return details;
}

function coverageReport(section, report) {
  const topics = Object.entries(report.topics);
  if (report.competencies_demonstrated !== undefined) {
    const count = report.competencies_demonstrated;
    append(section, `${count} ${count === 1 ? "competency" : "competencies"} demonstrated in verified activities.`).className = "muted";
  }
  if (!topics.length) {
    append(section, "No tools or concepts are tracked in this course.").className = "empty";
    return;
  }
  const practiced = topics.filter(([, item]) => item.completed > 0).length;
  append(section, `Verified work in ${practiced} of ${topics.length} topics.`).className = "muted";
  const details = reportBreakdown(section, "View breakdown by topic");
  append(details, "The totals include required practice exercises and mastery challenges. An activity can count toward several topics.").className = "muted";
  reportTable(details, "Activity coverage by tool and concept",
    ["Tool or concept", "Verified work", "Course activities", "Highest completed difficulty"],
    topics.map(([topic, item]) => {
      const verified = document.createElement("div");
      append(verified, `${item.completed} of ${item.total} completed`);
      append(verified, `${item.hint_free} without hints`).className = "muted";
      const course = document.createElement("div");
      const practice = item.total - item.mastery;
      append(course, `${practice} practice ${practice === 1 ? "exercise" : "exercises"}`);
      append(course, `${item.mastery} mastery ${item.mastery === 1 ? "challenge" : "challenges"}`).className = "muted";
      return [topic, verified, course, item.hardest ?? "—"];
    }));
}

function metric(parent, label, value, marker, useMeter = false) {
  const card = append(parent, "", "div");
  card.className = "surface metric";
  const title = append(card, "", "p");
  title.append(icon(marker), document.createTextNode(` ${label}`));
  append(card, value, "strong");
  if (useMeter) {
    const row = append(card, "", "div");
    row.className = "meter-row";
    const bar = append(row, "", "progress");
    bar.setAttribute("aria-label", "Overall course completion");
    meter(bar, courseData.completed, courseData.total);
    append(row, `${courseData.completed} / ${courseData.total}`, "span");
  }
}

function metricBar(label, count, total) {
  const row = document.createElement("div");
  row.className = "meter-row";
  const bar = append(row, "", "progress");
  bar.setAttribute("aria-label", label);
  meter(bar, count, total);
  append(row, `${count} / ${total}`, "span");
  return row;
}

function reportSection(target, id, title) {
  const section = append(target, "", "section");
  section.id = id;
  section.tabIndex = -1;
  section.className = "surface";
  append(section, title, "h2");
  return section;
}

async function drawReport() {
  progressDirty = false;
  if (courseData.assessments) {
    const legacy = document.querySelector("#progress-report");
    legacy.hidden = true;
    document.querySelector("#progress-legacy-nav").hidden = true;
    document.querySelector("#academic-progress").hidden = false;
    document.querySelector("#progress-summary").textContent = "Academic progress and timed assessment evidence";
    try {
      const module = await import("/assets/progress.js?v=12");
      academicProgress ??= module.controls({append, request, starsFor, openActivity: key => {
        const activity = activityById(key);
        if (activity) choose(activity.unit, activity.exercise);
      }});
      await academicProgress.refresh();
    } catch (error) {
      progressDirty = true;
      const content = document.querySelector("#academic-content");
      if (!content.hasChildNodes()) content.textContent = error.message || "Progress could not load.";
    }
    return;
  }
  const rank = courseData.rank;
  document.querySelector("#progress-summary").textContent = "Track verified work, attempts and review opportunities.";
  const rankPanel = document.querySelector("#progress-rank");
  rankPanel.hidden = courseData.assessments;
  rankPanel.replaceChildren();
  if (!rankPanel.hidden) {
    const medal = append(rankPanel, "", "img");
    medal.className = "rank-medal";
    medal.src = `/assets/${rank.medal}`;
    medal.dataset.rank = rank.name;
    medal.alt = `${rank.name} medal`;
    append(rankPanel, "Current rank", "h2").className = "eyebrow";
    append(rankPanel, `${rank.name} ${rank.subdivision}`).className = "rank-name";
    const stars = append(rankPanel, "");
    stars.className = "rank-stars";
    starsFor(stars, rank);
    append(rankPanel, `${rank.completed} / ${rank.total} ranked`).className = "muted";
  }
  const target = document.querySelector("#progress-report");
  target.textContent = "Loading progress…";
  try {
    const report = await request("/course/progress");
    target.replaceChildren();
    const metrics = append(target, "", "div");
    metrics.className = "progress-wide progress-metrics";
    metric(metrics, "Global progress", `${Math.floor(100 * courseData.completed / courseData.total)}%`, "chart-bar", true);
    metric(metrics, "Completed", courseData.completed, "circle-check");
    metric(metrics, "Attempts", report.activities.reduce((sum, item) => sum + item.attempts, 0), "target");
    metric(metrics, "Hints used", report.activities.reduce((sum, item) => sum + item.hints, 0), "bulb");
    const units = reportSection(target, "progress-units", "Progress by unit");
    const completedUnits = courseData.units.filter(unit => unit.complete).length;
    append(units, `${completedUnits} of ${courseData.units.length} units complete.`).className = "muted";
    const unitDetails = reportBreakdown(units, "View all units");
    reportTable(unitDetails, "Activity coverage by unit", ["Unit", "Verified", "State"], courseData.units.map(unit => [
      unit.title, metricBar(`${unit.title} verified`, unit.completed_count, unitTotal(unit)), unitStatus(unit)[0],
    ]));
    const topics = reportSection(target, "progress-topics", "Tool and concept coverage");
    coverageReport(topics, report);
    const errors = reportSection(target, "progress-errors", "Frequent errors");
    const attempted = report.activities.filter(item => item.failures).sort((a, b) => b.failures - a.failures);
    if (!attempted.length) append(errors, "No unsuccessful validations recorded.").className = "empty";
    else reportTable(errors, "Activities with frequent errors", ["Activity", "Unsuccessful", "Attempts"], attempted.slice(0, 5).map(item => [
      item.title, item.failures, item.attempts,
    ]));
    const review = reportSection(target, "progress-reviews", "Suggested reviews");
    if (!report.recommendations.length) append(review, "Suggestions appear after hint use or repeated unsuccessful attempts.").className = "empty";
    else {
      const suggestions = append(review, "", "div");
      suggestions.className = "progress-scroll";
      report.recommendations.forEach(item => reportSuggestion(suggestions, item));
    }
    const activity = reportSection(target, "progress-activities", "Attempts and hints");
    reportTable(activity, "Validation attempts and hint use", ["Activity", "Status", "Attempts", "Hints"], report.activities.map(item => [
      item.title, item.completed ? "Complete" : "Available", String(item.attempts), String(item.hints),
    ]));
    const recent = reportSection(target, "progress-recent", "Recent activity");
    append(recent, "Validation, hint and reset events. Shell input is not recorded.").className = "muted";
    if (!report.history.length) append(recent, "No activity yet.").className = "empty";
    else reportTable(recent, "Recent validation, hint and reset events", ["Time (UTC)", "Activity", "Event"], report.history.map(item => [
      item.at, item.title, item.event === "validation" ? (item.value ? "Validated" : "Validation unsuccessful") :
        item.event === "hint" ? `Hint ${item.value}` : "Output reset",
    ]));
  } catch (error) {
    target.textContent = error.message;
  }
}

function drawStandingArchive() {
  const archive = document.querySelector("#rank-history");
  archive.replaceChildren();
  const history = courseData.rank_history;
  document.querySelector("#rank-settings").hidden = history.length === 0;
  document.querySelector("#rank-settings-link").hidden = history.length === 0;
  for (const item of history) {
    const release = item.release === "foundation-v7" ? "Academy v1" : item.release;
    append(archive, `${release} · ${item.name} ${item.subdivision} · ${item.completed} of ${item.total} activities`);
  }
}

tabs.forEach(tab => tab.addEventListener("click", () => openView(tab.dataset.view)));
document.querySelectorAll("[data-overview-link]").forEach(link => link.addEventListener("click", event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  openView(link.hash.slice(1));
  const destination = currentView === "challenges" ?
    challengeTabs.find(tab => tab.getAttribute("aria-selected") === "true") :
    tabs.find(tab => tab.dataset.view === currentView);
  destination?.focus();
}));
document.querySelectorAll(".side-rail a").forEach(link => link.addEventListener("click", event => {
  const target = document.getElementById(link.hash.slice(1));
  if (!target) return;
  event.preventDefault();
  target.scrollIntoView({block: "start"});
  if (target.tabIndex >= 0 || target.hasAttribute("tabindex")) target.focus({preventScroll: true});
}));
document.querySelector("#overview-continue").addEventListener("click", () => {
  const next = nextActivity();
  if (next) choose(next.unit, next.exercise);
});

function practiceActivities() {
  if (reviewActivity(currentExercise)) {
    return courseData.reviews.map(exercise => activityById(exercise.id));
  }
  return courseData.units.flatMap(unit => (unit.exercises ?? [])
    .filter(exercise => !exercise.locked).map(exercise => ({unit, exercise})));
}

function drawControls() {
  const activities = practiceActivities();
  const index = activities.findIndex(item => item.exercise.id === currentExercise?.id);
  const pinned = courseData.assessments && currentAssessment?.attempt?.result === null;
  previousExercise.disabled = pinned || index <= 0;
  nextExercise.disabled = pinned || index < 0 || index + 1 >= activities.length;
  const lesson = document.querySelector("#workspace-lesson");
  lesson.textContent = currentUnit?.career_role ?
    `Chapter ${currentUnit.chapter_number} · ${currentUnit.career_role} · ${currentUnit.title}` : currentUnit?.title ?? "";
  lesson.title = currentUnit?.career_role ? lesson.textContent : "";
  document.querySelector("#command-count").textContent = currentExercise ? activityDetails(currentUnit, currentExercise, !courseData.assessments) : "";
  drawWorkspace(courseData.workspace);
}

function drawWorkspace(state) {
  if (!state) return;
  workspaceAutoStart.setAttribute("aria-checked", String(state.effective_auto_start ?? false));
  workspaceAutoNext.setAttribute("aria-checked", String(state.effective_auto_next ?? state.auto_next));
  for (const control of [workspaceAutoStart, workspaceAutoNext]) {
    control.setAttribute("aria-disabled", String(state.hardcore || (!courseData.assessments && control === workspaceAutoStart)));
  }
  document.querySelector("#auto-start-tip").textContent = state.hardcore ? "Auto-start is required during Hardcore." :
    "Start the countdown when you enter an eligible exercise.";
  document.querySelector("#auto-next-tip").textContent = state.hardcore ? "Auto-next is required during Hardcore." :
    "Open the next exercise after eligible completion. Auto-start controls its countdown.";
  const current = state.exercise && state.exercise === currentExercise?.id;
  workspaceFinish.disabled = !current || state.exited || exiting;
  workspaceFinish.setAttribute("aria-pressed", String(Boolean(current && state.finish)));
  workspaceFinish.textContent = current && state.finish ? "Cancel exit" : "Finish & Exit";
  const active = currentAssessment?.attempt;
  const pressed = Boolean(active?.hardcore ?? state.hardcore);
  const held = Boolean(current && currentAssessment?.protected_wait && state.hardcore);
  const eligible = Boolean(current && (currentAssessment?.hardcore_available || held));
  hardcoreContainer.hidden = !courseData.assessments || !currentAssessment;
  hardcoreControl.setAttribute("aria-pressed", String(pressed));
  hardcoreStateLabel.textContent = pressed ? "Enabled" : "Off";
  hardcoreControl.setAttribute("aria-disabled", String(!eligible || Boolean(active) || exiting || hardcorePending));
  document.querySelector("#hardcore-control-state").textContent =
    active ? "Hardcore is locked during a timed attempt. Finish the attempt before changing modes." :
    !eligible ? "Hardcore becomes available between attempts from required exercise 21." :
    pressed ? "Hardcore is on. Select to turn it off." : "Hardcore is off. Select to review and confirm.";
  const economy = document.querySelector("#hardcore-streak-economy");
  const account = currentAssessment?.account;
  const nextWin = currentAssessment?.next_hardcore_win;
  economy.hidden = !account || !current || (active && !active.hardcore) ||
    (!eligible && !active && !account.streak);
  if (!economy.hidden) {
    const format = value => BigInt(value).toLocaleString("en-US");
    const facts = [
      `Hardcore win streak ×${format(account.streak)}`,
      `Protected defeats ${format(account.streak_shields_used)}`,
      `Streak bonus reduction ${account.streak_bonus_reduction}%`,
    ];
    if (nextWin != null) facts.push(`Next Hardcore win +${format(nextWin)} MMR`);
    economy.replaceChildren(...facts.map(fact => {
      const row = document.createElement("span");
      row.textContent = fact;
      return row;
    }));
  }
  startAttempt.hidden = !(current && currentAssessment && !currentAssessment.selected && !held &&
                        !currentExercise.completed && !reviewActivity(currentExercise));
  preparation.hidden = startAttempt.hidden;
}

async function changeWorkspace(fields) {
  const state = await saveWorkspace("/course/workspace", fields);
  courseData.workspace = state;
  drawWorkspace(state);
  return state;
}

async function trackWorkspace(exercise) {
  if (courseData.assessments || !courseData.workspace || exercise.completed ||
      reviewActivity(exercise) || currentView !== "workspace") return;
  const state = await saveWorkspace("/course/" + exercise.id + "/workspace");
  if (exercise.id === currentExercise?.id) {
    courseData.workspace = state;
    drawWorkspace(state);
  }
}

function saveWorkspace(path, fields) {
  const operation = sessionWrites.then(() => request(path, "POST", fields && new URLSearchParams(fields)));
  sessionWrites = operation.catch(() => {});
  return operation;
}

for (const [control, preference] of [[workspaceAutoStart, "auto_start"], [workspaceAutoNext, "auto_next"]]) {
  control.addEventListener("click", async () => {
    if (!courseData || control.getAttribute("aria-disabled") === "true") return;
    control.disabled = true;
    try {
      const value = control.getAttribute("aria-checked") !== "true";
      if (preference === "auto_next" && !value) clearTimeout(pendingAdvance);
      await changeWorkspace({[preference]: String(value)});
      if (preference === "auto_next" && !value) {
        document.querySelector("#auto-advance-note")?.remove();
      }
    } catch (error) {
      showMessage(error.message, "error");
    } finally {
      control.disabled = false;
    }
  });
}

workspaceFinish.addEventListener("click", async () => {
  if (!currentExercise || exiting) return;
  clearTimeout(pendingAdvance);
  exiting = true;
  const {session, finish} = courseData.workspace;
  drawWorkspace(courseData.workspace);
  try {
    const state = await changeWorkspace({session, exercise: currentExercise.id, finish: String(!finish)});
    if (state.exited) {
      document.querySelector("#auto-advance-note")?.remove();
      showMessage("Session finished. Choose an exercise when you are ready.");
    } else if (state.finish) {
      showMessage("Finish & Exit is set. Complete this exercise to stop automatic advance.");
    } else if (finish) {
      showMessage("");
    }
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    exiting = false;
    drawWorkspace(courseData.workspace);
  }
});

startAttempt.addEventListener("click", async () => {
  const exercise = currentExercise;
  if (!exercise || exiting) return;
  startAttempt.disabled = true;
  hardcorePending = true;
  drawWorkspace(courseData.workspace);
  try {
    const result = await request("/course/ranked/" + exercise.id + "/start", "POST",
      new URLSearchParams({session: courseData.workspace.session}));
    if (exercise === currentExercise && currentView === "workspace") {
      courseData.workspace = result.workspace;
      await select(currentUnit, exercise);
    }
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    startAttempt.disabled = false;
    hardcorePending = false;
    drawWorkspace(courseData.workspace);
  }
});

hardcoreControl.addEventListener("click", async () => {
  if (hardcoreControl.getAttribute("aria-disabled") === "true") return;
  const exercise = currentExercise;
  const selected = selection;
  const {session, hardcore} = courseData.workspace;
  hardcorePending = true;
  drawWorkspace(courseData.workspace);
  try {
    if (!hardcore) {
      const penalties = currentAssessment.hardcore_penalties;
      const mmr = amount => amount.toLocaleString("en-US");
      const stakes = penalties ?
        `For this exercise, a timeout costs up to ${mmr(penalties.expiry)} MMR and abandonment costs up to ${mmr(penalties.abandon)} MMR. ` : "";
      const confirmed = await confirmAction({
        title: "Enable Hardcore?",
        message: "Hardcore halves the time limit and enables Auto-start and Auto-next. " + stakes +
          "A loss resets your Hardcore streak. Your balance can fall to 0 MMR.",
        action: "Enable Hardcore",
      });
      if (!confirmed) return;
    }
    if (selected !== selection || currentView !== "workspace" || exiting) return;
    const workspace = await saveWorkspace("/course/workspace", {
      session, exercise: exercise.id, hardcore: String(!hardcore),
    });
    if (selected !== selection || currentView !== "workspace") return;
    courseData.workspace = workspace;
    drawWorkspace(workspace);
    if (!workspace.advance) {
      clearTimeout(pendingAdvance);
      document.querySelector("#auto-advance-note")?.remove();
    }
    const state = await assessmentUI.assessmentFor(exercise.id);
    if (selected !== selection || currentView !== "workspace") return;
    currentAssessment = state;
    courseData.workspace = state.workspace;
    assessmentUI.render(exercise, state);
  } catch (error) {
    if (selected === selection) showMessage(error.message, "error");
  } finally {
    hardcorePending = false;
    drawWorkspace(courseData.workspace);
  }
});

function openWorkspace() {
  const state = courseData.workspace;
  const target = activityById(state.exercise) ?? nextActivity() ??
    {unit: courseData.units[0], exercise: courseData.units[0].exercises[0]};
  if (currentExercise?.id === target.exercise.id && exerciseReady) return refreshWorkspace(true);
  return select(target.unit, target.exercise, {enter: !state.advance && (!state.exited || !state.exercise)})
    .then(() => { if (courseData.career_chapters && state.advance) scheduleAdvance(); });
}

function scheduleAdvance() {
  const state = courseData.workspace;
  if (!state?.advance || exiting || currentView !== "workspace") return;
  clearTimeout(pendingAdvance);
  const hint = document.querySelector("#auto-advance-note") ??
    append(exerciseOutput, "Opening the next exercise. Finish & Exit ends the session here.");
  hint.id = "auto-advance-note";
  pendingAdvance = window.setTimeout(() => {
    if (currentView !== "workspace" || document.visibilityState !== "visible" || exiting ||
        courseData.workspace.advance !== state.advance) return;
    const next = activityById(state.advance_to);
    if (next) select(next.unit, next.exercise, {enter: true, advance: state.advance});
  }, 2400);
}

function refreshRankOverview() {
  if (courseData.assessments) {
    assessmentUI?.overviewRank(() => courseData.assessments).catch(() => {});
  }
}

document.addEventListener("academy-rating-changed", () => {
  progressDirty = true;
  if (currentView === "overview") refreshRankOverview();
  if (currentView === "progress") drawReport();
});

async function configurePerformance() {
  if (courseData.assessments && !assessmentUI) {
    const [module, rewards] = await Promise.all([import("/assets/ranked.js?v=20"), import("/assets/rewards.js?v=7")]);
    rewardUI = rewards.rewardsView({request});
    if (courseData.rapid_fire) {
      const rapid = await import("/assets/rapid-fire.js?v=5");
      rapidUI = rapid.rapidFireView({request});
    }
    challengeTabs.find(tab => tab.dataset.challengeTab === "rapid-fire").hidden = !rapidUI;
    const available = challengeTabs.filter(tab => !tab.hidden);
    for (const [index, tab] of available.entries()) {
      const select = selected => {
        if (selected.dataset.challengeTab === challengeSection) return;
        window.scrollTo(0, 0);
        openChallenges(selected.dataset.challengeTab);
      };
      tab.addEventListener("click", () => select(tab));
      tab.addEventListener("keydown", event => {
        const movement = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: available.length - 1};
        if (!(event.key in movement)) return;
        event.preventDefault();
        const next = available[(movement[event.key] + available.length) % available.length];
        next.focus();
        select(next);
      });
    }
    document.querySelector('[data-view="challenges"]').hidden = false;
    shieldUI = rewards.shieldControl({request, resume: refreshWorkspace, openInventory: () => openView("challenges/inventory")});
    assessmentUI = module.controls({request, showMessage, append, confirmAction,
      resume: () => { if (currentView === "workspace" && currentExercise && !running && !exiting) {
        refreshWorkspace();
      } },
      historyTable: reportTable, refreshRankOverview, starsFor});
  }
}

function stepExercise(offset) {
  const activities = practiceActivities();
  const index = activities.findIndex(item => item.exercise.id === currentExercise?.id);
  const choice = activities[index + offset];
  if (index >= 0 && choice) select(choice.unit, choice.exercise, {enter: true});
}
previousExercise.addEventListener("click", () => stepExercise(-1));
nextExercise.addEventListener("click", () => stepExercise(1));

function drawNavigation() {
  drawOverview();
  drawPathPage();
  drawControls();
}

function prepare(path) {
  const operation = preparations.then(() => request(path, "POST"));
  preparations = operation.catch(() => {});
  return operation;
}

function prepareUnit(unit) {
  if (!preparedUnits.has(unit.id)) {
    const preparing = prepare(`/course/unit/${unit.id}/prepare`).catch(error => {
      preparedUnits.delete(unit.id);
      throw error;
    });
    preparedUnits.set(unit.id, preparing);
  }
  return preparedUnits.get(unit.id);
}

function pipelineStream(parent, name, stream) {
  const lines = stream.lines === 1 ? "line" : "lines";
  const bytes = stream.bytes === 1 ? "byte" : "bytes";
  append(parent, `${name} · ${stream.lines} ${lines} · ${stream.bytes} ${bytes}`, "h4");
  const rendered = stream.sample.replaceAll("\r", "␍").replaceAll("\t", "⇥");
  append(parent, rendered || "Empty stream", "pre");
  if (stream.truncated) append(parent, "Preview limited to 320 bytes. Totals cover the full stream.").className = "muted";
}

function showPipelineRun(display, run) {
  display.replaceChildren();
  append(display, `Default status ${run.default_status} · With pipefail ${run.pipefail_status}`, "p")
    .className = "pipeline-status";
  const source = append(display, "", "details");
  source.className = "pipeline-source";
  append(source, `Sample input · ${run.fixture}`, "summary");
  append(source, "⇥ marks a tab and ␍ marks a carriage return.").className = "muted";
  pipelineStream(source, "Source", run.stages[0].stdin);
  const list = append(display, "", "ol");
  list.className = "pipeline-flow";
  for (const stage of run.stages) {
    const step = append(append(list, "", "li"), "", "details");
    step.className = "pipeline-stage";
    const summary = append(step, "", "summary");
    append(summary, stage.command, "code");
    const metrics = `${stage.stdin.lines} → ${stage.stdout.lines} lines · exit ${stage.status}` +
      (stage.discarded === null ? "" : ` · ${stage.discarded} discarded`);
    const status = append(summary, metrics, "span");
    status.dataset.tone = stage.status ? "warning" : "success";
    step.open = stage.stderr.bytes > 0;
    pipelineStream(step, "Stdin", stage.stdin);
    pipelineStream(step, "Stdout", stage.stdout);
    pipelineStream(step, "Stderr", stage.stderr);
  }
}

function drawPipeline(exercise) {
  const panel = document.querySelector("#pipeline-panel");
  const tab = document.querySelector("#pipeline-tab");
  const scenario = exercise.pipeline;
  panel.replaceChildren();
  tab.hidden = !scenario;
  if (!scenario) {
    if (tab.getAttribute("aria-selected") === "true") openReference(referenceTabs[0]);
    return;
  }

  append(panel, scenario.title, "h2");
  append(panel, scenario.symptom);
  append(panel, scenario.prompt).className = "muted";
  append(panel, "Stages run with buffered input. The status comparison applies Bash’s rules to the observed exits.").className = "muted";
  const controls = append(panel, "", "div");
  controls.className = "exercise-actions pipeline-controls";
  const observed = append(controls, "Inspect observed run", "button");
  const corrected = append(controls, "Inspect corrected run", "button");
  corrected.disabled = true;
  observed.setAttribute("aria-pressed", "false");
  corrected.setAttribute("aria-pressed", "false");
  const feedback = append(panel, "", "p");
  const display = append(panel, "", "div");
  const comparison = append(panel, "", "div");
  feedback.setAttribute("role", "status");
  const runs = {};

  async function inspect(variant) {
    if (observed.getAttribute("aria-disabled") === "true") return;
    observed.setAttribute("aria-disabled", "true");
    corrected.setAttribute("aria-disabled", "true");
    feedback.textContent = "Running stages…";
    try {
      runs[variant] ??= await request(`/course/${exercise.id}/pipeline/${variant}`, "POST");
      showPipelineRun(display, runs[variant]);
      observed.setAttribute("aria-pressed", String(variant === "observed"));
      corrected.setAttribute("aria-pressed", String(variant === "corrected"));
      if (runs.observed && runs.corrected && !comparison.children.length) {
        const details = append(comparison, "", "details");
        details.className = "pipeline-comparison";
        append(details, "Compare results and read diagnosis", "summary");
        for (const [label, run] of [["Observed", runs.observed], ["Corrected", runs.corrected]]) {
          append(details, `${label} · default status ${run.default_status} · pipefail status ${run.pipefail_status}`, "h4");
          pipelineStream(details, "Final stdout", run.stages.at(-1).stdout);
        }
        append(details, scenario.diagnosis);
      }
      feedback.textContent = variant === "observed" ? "Observed run ready." : "Corrected run ready.";
    } catch (error) {
      feedback.textContent = error.message || "Pipeline inspection unavailable.";
    } finally {
      observed.removeAttribute("aria-disabled");
      corrected.removeAttribute("aria-disabled");
      corrected.disabled = !runs.observed;
    }
  }

  observed.addEventListener("click", () => inspect("observed"));
  corrected.addEventListener("click", () => inspect("corrected"));
}

function drawLesson(unit) {
  const reference = currentExercise.reference;
  document.querySelector("#course-title").textContent = currentExercise.command ?? unit.title;
  const theory = document.querySelector("#theory");
  const examples = document.querySelector("#examples");
  theory.replaceChildren();
  examples.replaceChildren();
  const [purpose, ...usage] = reference?.theory ?? unit.theory;
  if (purpose) {
    append(theory, "Purpose", "h3");
    append(theory, purpose);
  }
  if (reference) {
    append(theory, "Formal syntax", "h3");
    append(theory, reference.syntax, "pre");
  }
  if (usage.length) append(theory, "Arguments and behavior", "h3");
  usage.forEach(text => append(theory, text));
  if (unit.diagram && currentExercise.command === "Bash redirection") append(theory, unit.diagram, "pre");
  for (const lesson of currentExercise.lessons ?? []) {
    const section = append(theory, "", "article");
    append(section, lesson.title, "h3");
    append(section, lesson.lesson);
  }
  for (const example of reference?.examples ?? unit.examples) {
    const article = append(examples, "", "article");
    append(article, example.command, "pre");
    append(article, example.explanation);
  }
  for (const lesson of currentExercise.lessons ?? []) {
    const section = append(examples, "", "section");
    append(section, lesson.title, "h3");
    if (!lesson.example) {
      append(section, "This case-based example is available during a conventional attempt and in review.");
      continue;
    }
    append(section, lesson.example.command, "pre");
    append(section, lesson.example.explanation);
  }
  drawPipeline(currentExercise);
}

function upcomingStudy(exercise) {
  if (!currentAssessment?.attempt || currentAssessment.shield_choice || !courseData.workspace.effective_auto_next ||
      !activityById(exercise.id)) return;
  if (!courseData.career_chapters && exercise.id === courseData.units.at(-1)?.exercises?.at(-1)?.id) return;
  const section = append(document.querySelector("#theory"), "", "details");
  append(section, "Prepare for the next exercise", "summary");
  section.addEventListener("toggle", async () => {
    if (!section.open || section.childElementCount > 1) return;
    const content = append(section, "Loading preparation…");
    try {
      const revision = courseData.catalog_revision;
      const query = revision ? "?" + new URLSearchParams({revision}) : "";
      const study = await request("/course/" + exercise.id + "/next-study" + query);
      if (study.catalog_revision !== courseData.catalog_revision || exercise.id !== currentExercise?.id) {
        content.textContent = "The curriculum has changed. Reopen the exercise to refresh the preparation.";
        return;
      }
      content.replaceChildren();
      append(content, study.command, "h3");
      append(content, study.syntax, "pre");
      study.theory.forEach(line => append(content, line));
      for (const item of study.lessons) {
        append(content, item.title, "h3");
        append(content, item.lesson);
      }
      for (const item of [...study.examples, ...study.lessons.map(lesson => lesson.example).filter(Boolean)]) {
        append(content, item.command, "pre");
        append(content, item.explanation);
      }
    } catch (error) {
      content.textContent = error.message;
    }
  });
}

function showMessage(text, tone = "") {
  exerciseOutput.replaceChildren();
  if (!text) return;
  const message = append(exerciseOutput, text);
  message.className = "notice";
  if (tone) message.dataset.tone = tone;
}

function showHints(hints) {
  const target = document.querySelector("#hints-output");
  const nextHint = document.querySelector('[data-operation="hint"]');
  target.replaceChildren();
  document.querySelector("#hints-empty").hidden = hints.length > 0;
  if (hints.length) {
    const list = append(target, "", "ol");
    hints.forEach(hint => technicalText(append(list, "", "li"), hint));
  }
  nextHint.disabled = hints.length >= 4;
  nextHint.lastChild.textContent = hints.length >= 4 ? "All hints shown" : "Next hint";
}

function technicalText(target, value) {
  target.replaceChildren();
  value.split("\x60").forEach((part, index) => {
    if (index % 2) append(target, part, "code");
    else target.append(document.createTextNode(part));
  });
}

function drawExercise(exercise, unit) {
  drawLesson(unit);
  assessment.hidden = !exercise.assessment;
  assessmentArguments.value = "";
  if (document.querySelector("#skills-panel").hidden) openReference(referenceTabs[0]);
  document.querySelector("#exercise-title").textContent = exercise.title;
  const brief = exercise.brief;
  technicalText(document.querySelector("#exercise-task"), brief?.objective ?? exercise.task);
  technicalText(document.querySelector("#exercise-context"), brief?.context ?? "");
  document.querySelector("#exercise-known-title").textContent = brief?.known_label ?? "Known Attributes";
  for (const [field, rows] of [["known", brief?.known], ["requirements", brief?.requirements]]) {
    const list = document.querySelector(`#exercise-${field}`);
    list.replaceChildren();
    rows?.forEach(row => technicalText(append(list, "", "li"), row));
    document.querySelector(`#exercise-${field}-section`).hidden = !rows?.length;
  }
  document.querySelector("#exercise-context-section").hidden = !brief;
  exercisePanel.querySelector(".exercise-body").scrollTop = 0;
  const path = document.querySelector("#exercise-path");
  path.textContent = exercise.path ?? "Available when the exercise starts.";
  path.dataset.pending = String(!exercise.path);
  const state = document.querySelector("#exercise-state");
  state.textContent = exercise.completed ? "Complete" : reviewActivity(exercise) ? "Optional review" : exercise.path ? "In progress" : "Ready to start";
  state.dataset.tone = exercise.completed ? "success" : "current";
  showHints([]);
}

async function select(unit, exercise, {enter = false, advance, state: assessmentState} = {}) {
  const selected = ++selection;
  try {
    // Keep the completed exercise visible while the server checks a pending advance.
    if (enter && assessmentUI) {
      const fields = new URLSearchParams({session: courseData.workspace.session});
      if (advance) fields.set("advance", advance);
      const state = await request("/course/" + exercise.id + "/workspace", "POST", fields);
      if (selection !== selected || currentView !== "workspace" || exiting) return;
      courseData.workspace = state;
    }
    const sameExercise = currentExercise?.id === exercise.id;
    currentUnit = unit ?? courseData.units.find(item => item.id === exercise.parent_unit);
    if (!sameExercise || !exerciseReady) {
      currentExercise = exercise;
      currentAssessment = null;
      drawControls();
    }
    exerciseReady = false;
    exerciseButtons.forEach(item => { item.disabled = true; });
    if (!sameExercise) {
      drawExercise({title: exercise.title, task: "", completed: exercise.completed,
        parent_unit: exercise.parent_unit}, {title: currentUnit.title, theory: [], examples: []});
      document.querySelector("#exercise-state").textContent = "";
      preparation.hidden = true;
      hardcoreContainer.hidden = true;
      showMessage("Loading exercise…");
    }
    if (assessmentUI) {
      const state = assessmentState ?? await assessmentUI.assessmentFor(exercise.id);
      if (selection !== selected || currentView !== "workspace") return;
      currentAssessment = state;
      courseData.workspace = state.workspace;
      drawControls();
      assessmentUI.render(exercise, state);
      shieldUI?.render(state);
      if (state.pending_work) {
        showMessage("Preparing the timed workspace…");
        return;
      }
      if (!state.selected && !exercise.completed && !reviewActivity(exercise)) {
        const study = await request("/course/" + exercise.id + "/study");
        if (selection !== selected) return;
        currentExercise = {...exercise, task: "Study the lesson before starting the timed exercise.",
          reference: study, lessons: study.lessons};
        drawExercise(currentExercise, currentUnit);
        drawNavigation();
        exerciseReady = true;
        drawWorkspace(state.workspace);
        if (document.querySelector("#skills-panel").hidden) openReference(document.querySelector("#theory-tab"));
        showMessage("");
        return;
      }
    }
    const lesson = await request("/course/" + exercise.id + "/lesson");
    if (selection !== selected) return;
    currentExercise = lesson.exercise;
    drawExercise(lesson.exercise, {...currentUnit, ...lesson.unit});
    drawNavigation();
    if (currentAssessment?.selected?.result === null) upcomingStudy(lesson.exercise);
    const hardcore = currentAssessment?.selected?.hardcore && !currentAssessment.selected.result;
    if (hardcore) {
      for (const name of ["examples-tab", "hints-tab"]) document.getElementById(name).hidden = true;
    }
    exerciseButtons.forEach(item => { item.disabled = true; });
    showMessage("Preparing the work folder…");
    if (reviewActivity(exercise)) await prepare("/course/" + exercise.id + "/prepare-review");
    else if (!courseData.assessments && !courseData.career_chapters) await prepareUnit(currentUnit);
    const result = hardcore ? {hints: []} : await request("/course/" + exercise.id + "/hint");
    if (selection !== selected) return;
    await trackWorkspace(lesson.exercise);
    if (selection !== selected) return;
    exerciseReady = true;
    showMessage("");
    showHints(result.hints);
    enableExerciseActions();
    scheduleAdvance();
  } catch (error) {
    if (selection === selected && !exiting) showMessage(error.message, "error");
  }
}

function refreshWorkspace(schedule = false) {
  if (!assessmentUI || currentView !== "workspace" || !currentExercise || running || exiting) return;
  if (workspaceRefresh) return workspaceRefresh;
  const exercise = currentExercise;
  const selected = selection;
  workspaceRefresh = (async () => {
    try {
      const state = await assessmentUI.assessmentFor(exercise.id);
      if (selection !== selected || currentView !== "workspace" || running || exiting) return;
      const identify = value => [value?.workspace.session, value?.selected?.started, value?.selected?.revision,
        value?.selected?.result, value?.selected?.hardcore, value?.pending_work, value?.shield_choice?.attempt_id].join("|");
      if (!exerciseReady || identify(currentAssessment) !== identify(state)) {
        progressDirty = true;
        await select(currentUnit, exercise, {state});
      } else {
        currentAssessment = state;
        courseData.workspace = state.workspace;
        assessmentUI.render(exercise, state);
        shieldUI?.render(state);
        drawWorkspace(state.workspace);
      }
      if (schedule) scheduleAdvance();
    } catch {
      // Preserve the last known attempt during transient failures.
    } finally {
      workspaceRefresh = null;
    }
  })();
  return workspaceRefresh;
}

for (const event of ["focus", "visibilitychange", "academy:terminal-ready"]) {
  (event === "focus" ? window : document).addEventListener(event, () => {
    if (document.visibilityState === "visible") refreshWorkspace(event === "visibilitychange");
  });
}

function enableExerciseActions() {
  const allHints = document.querySelector("#hints-output ol")?.children.length === 4;
  for (const item of exerciseButtons) {
    item.disabled = Boolean(currentAssessment?.shield_choice) || (item.dataset.operation === "hint" && allHints);
  }
}

for (const button of exerciseButtons) {
  button.addEventListener("click", async () => {
    if (running || !currentExercise || !exerciseReady || currentAssessment?.shield_choice) return;
    const exercise = currentExercise;
    const operation = button.dataset.operation;
    if (operation === "reset" && !await confirmAction({
      title: exercise.working_copy ? "Restore the working copy?" : "Reset this output?",
      message: exercise.working_copy ? "This restores the original contents of your working copy."
        : "This removes the current output file. Completed progress is kept.",
      action: "Reset output", destructive: true,
    })) return;
    const startedSelection = selection;
    if (currentExercise !== exercise) return;
    running = true;
    exerciseButtons.forEach(item => { item.disabled = true; });
    if (operation === "validate") showMessage("Validating your output…");
    try {
      let body;
      if (exercise.assessment && operation === "validate") {
        body = new URLSearchParams({arguments: assessmentArguments.value});
      }
      const result = await request(`/course/${exercise.id}/${operation}`, "POST", body);
      progressDirty = true;
      if (operation === "validate") {
        courseData = await request(courseSummary);
        refreshRankOverview();
        const refreshed = activityById(currentExercise.id);
        if (selection === startedSelection && refreshed) {
          currentUnit = refreshed.unit;
          currentExercise.completed = refreshed.exercise.completed;
          drawNavigation();
        }
      }
      if (selection !== startedSelection) return;
      exerciseOutput.replaceChildren();
      if (operation === "validate" && assessmentUI && (result.success || result.ranked_result === "Void")) {
        currentAssessment = await assessmentUI.assessmentFor(exercise.id);
        if (selection !== startedSelection) return;
        if (!result.success) await select(currentUnit, currentExercise);
        else {
          assessmentUI.render(currentExercise, currentAssessment);
          shieldUI?.render(currentAssessment);
          drawControls();
        }
      }
      if (result.hints) showHints(result.hints);
      if (result.message) showMessage(result.message, result.success ? "success" : "error");
      if (operation === "validate" && result.success) {
        const state = document.querySelector("#exercise-state");
        state.textContent = "Complete";
        state.dataset.tone = "success";
        const next = nextActivity();
        if (next && !reviewActivity(exercise)) {
          if (result.auto_next && !assessmentUI) {
            await select(next.unit, next.exercise);
            return;
          }
          if (assessmentUI && courseData.workspace.advance) {
            scheduleAdvance();
            return;
          }
          const go = append(exerciseOutput, "Open next exercise", "button");
          go.type = "button";
          go.addEventListener("click", () => select(next.unit, next.exercise, {enter: true}));
        }
      }
    } catch (error) {
      if (selection === startedSelection) showMessage(error.message, "error");
    } finally {
      running = false;
      if (exerciseReady) enableExerciseActions();
      if (operation === "validate" && currentAssessment?.selected?.result === null) refreshWorkspace();
    }
  });
}

async function loadCourse() {
  try {
    courseData = await request(courseSummary);
    await import("./account.js").then(({accountSettings}) =>
      accountSettings({request, updateName: updateDisplayName})).catch(() => {
      document.querySelector("#appearance-feedback").textContent = "Account settings could not load. Refresh to retry.";
    });
    await configurePerformance();
    renderedCatalog = courseData.catalog;
    workspaceControls.hidden = false;
    const saved = activityById(courseData.workspace?.exercise);
    const next = (saved && !saved.exercise.completed ? saved : null) ??
      nextActivity() ?? {unit: courseData.units[0], exercise: courseData.units[0].exercises[0]};
    if (!assessmentUI) await select(next.unit, next.exercise);
    else drawNavigation();
    const initialView = location.hash.slice(1) || currentView;
    openView(initialView);
  } catch {
    workspaceControls.hidden = false;
    document.querySelector("#command-count").textContent = "The learning path could not load. Refresh to retry.";
    document.querySelector("#overview-next").textContent = "The learning path could not load. Refresh to retry.";
    return;
  } finally {
    document.querySelector(".main-nav").removeAttribute("data-loading");
  }
  if (renderedCatalog) {
    await checkCatalog();
    window.setInterval(checkCatalog, 10000);
  }
}

let refreshingCatalog = false;

async function checkCatalog() {
  if (running || refreshingCatalog || exiting || currentAssessment?.attempt) return;
  refreshingCatalog = true;
  try {
    const catalog = await request("/course/catalog");
    if (catalog.version !== renderedCatalog.version || catalog.revision !== renderedCatalog.revision) {
      const key = currentExercise?.id;
      courseData = await request(courseSummary);
      renderedCatalog = courseData.catalog;
      refreshRankOverview();
      const selected = activityById(key) ?? nextActivity() ??
        {unit: courseData.units[0], exercise: courseData.units[0].exercises[0]};
      preparedUnits.clear();
      if (currentView === "workspace" || !assessmentUI) await select(selected.unit, selected.exercise);
      else drawNavigation();
      progressDirty = true;
      if (currentView === "progress") drawReport();
      scheduleAdvance();
    }
  } catch {
    // Keep the current workspace usable while the package transaction completes.
  } finally {
    refreshingCatalog = false;
  }
}

function trackPracticeTime() {
  const key = "academy.practiceTime";
  const interval = 10000;
  const value = document.querySelector("#practice-time");
  if (!value) return;
  const number = new Intl.NumberFormat(document.documentElement.lang);
  let startedAt;
  let timer;
  let available = true;

  function readTime() {
    const saved = JSON.parse(localStorage.getItem(key));
    return {
      total: Number.isFinite(saved?.total) && saved.total >= 0 ? saved.total : 0,
      through: Number.isFinite(saved?.through) ? saved.through : 0,
    };
  }

  function showTime(total) {
    const minutes = Math.floor(total / 60000);
    const hours = Math.floor(minutes / 60);
    value.dateTime = `PT${hours}H${minutes % 60}M`;
    value.textContent = hours ? `${number.format(hours)} h ${minutes % 60} min` :
      minutes ? `${minutes} min` : "Under 1 min";
  }

  function unavailable() {
    available = false;
    clearInterval(timer);
    value.removeAttribute("datetime");
    value.textContent = "Unavailable";
  }

  function checkpoint() {
    if (!available || startedAt === undefined) return;
    const end = performance.timeOrigin + performance.now();
    const start = startedAt;
    startedAt = end;
    if (end <= start) return;
    const save = () => {
      const saved = readTime();
      // Another Academy tab may already have saved part of this interval.
      const elapsed = end - Math.max(start, saved.through);
      if (elapsed > 0) {
        saved.total += elapsed;
        saved.through = end;
        localStorage.setItem(key, JSON.stringify(saved));
      }
      showTime(saved.total);
    };
    if (navigator.locks) navigator.locks.request(key, save).catch(unavailable);
    else {
      try { save(); } catch { unavailable(); }
    }
  }

  function startTimer() {
    if (!available || startedAt !== undefined) return;
    startedAt = performance.timeOrigin + performance.now();
    timer = setInterval(checkpoint, interval);
  }

  function stopTimer() {
    checkpoint();
    clearInterval(timer);
    startedAt = undefined;
  }

  try { showTime(readTime().total); } catch { unavailable(); }
  document.addEventListener("visibilitychange", checkpoint);
  window.addEventListener("pageshow", startTimer);
  window.addEventListener("pagehide", stopTimer);
  window.addEventListener("storage", event => {
    if (!available || (event.key !== key && event.key !== null)) return;
    try { showTime(readTime().total); } catch { unavailable(); }
  });
  startTimer();
}

loadCourse();
trackPracticeTime();
