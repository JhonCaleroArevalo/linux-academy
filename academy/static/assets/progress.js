import {setRankMedal} from "./rank-medal.js";

const URL_ROOT = "/course/progress/academic";
const missing = "Not recorded";
const integer = value => BigInt(value).toLocaleString("en-US");
const date = at => at == null ? missing : new Date(at * 1000).toISOString().slice(0, 16).replace("T", " ");
const seconds = value => value == null ? missing : `${Math.floor(value / 60)}m ${Number((value % 60).toFixed(1))}s`;
const percent = value => value == null ? "Insufficient data" : `${(value * 100).toFixed(1)}%`;
const fraction = item => item.rate == null ? "Insufficient data" :
  `${percent(item.rate)} (${item.n}/${item.total})`;
const count = item => `${item.n} / ${item.total}`;
const signed = value => `${BigInt(value) >= 0n ? "+" : "−"}${integer(BigInt(value) >= 0n ? value : -BigInt(value))}`;
const rating = row => row.mmr == null ? "—" : `${integer(row.mmr)} (${signed(row.delta)})`;
const results = ["Within time", "Timed out", "Protected Defeat", "Abandoned", "Void", "In progress", "Protection decision pending",
  "Completed after timeout",
  "Academic recovery", "Academic verification", "Validation unsuccessful", "Review verified", "Academic completion", "Unrecorded"];
const periods = [["0", "All recorded time"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["365", "Last 365 days"]];

export function controls({append, request, starsFor, openActivity}) {
  const tabs = [...document.querySelectorAll("#academic-tabs button")];
  const content = document.querySelector("#academic-content");
  const rank = document.querySelector("#progress-rank");
  let section = "overview";
  let generation = 0;
  let refreshCurrent;
  let historyDays = "0";
  let reportDays = "0";
  let historySelection;

  function panel(parent, title) {
    const item = append(parent, "", "section");
    item.className = "surface academic-card";
    append(item, title, "h3");
    return item;
  }

  function note(parent, text) {
    append(parent, text).className = "muted";
  }

  function button(parent, title, action) {
    const item = append(parent, title, "button");
    item.type = "button";
    item.addEventListener("click", action);
    return item;
  }

  function select(parent, label, options, selected) {
    const field = append(parent, "", "label");
    append(field, label, "span");
    const input = append(field, "", "select");
    input.setAttribute("aria-label", label);
    for (const [value, name] of options) append(input, name, "option").value = value;
    input.value = selected;
    return input;
  }

  function table(parent, label, headings, rows, empty = "No records for this view.") {
    if (!rows.length) {
      note(parent, empty);
      return;
    }
    const wrapper = append(parent, "", "div");
    wrapper.className = "table-wrap academic-table";
    wrapper.setAttribute("role", "region");
    wrapper.setAttribute("aria-label", label);
    const grid = append(wrapper, "", "table");
    grid.className = "progress-table";
    const head = grid.createTHead().insertRow();
    for (const heading of headings) append(head, heading, "th").scope = "col";
    const body = grid.createTBody();
    for (const values of rows) {
      const row = body.insertRow();
      for (const value of values) {
        const cell = row.insertCell();
        if (value instanceof Node) cell.append(value);
        else cell.textContent = value;
      }
    }
  }

  function metrics(parent, values) {
    const group = append(parent, "", "dl");
    group.className = "academic-metrics";
    for (const [label, value] of values) {
      const item = append(group, "", "div");
      append(item, label, "dt");
      append(item, String(value), "dd");
    }
  }

  function list(parent, entries) {
    const ul = append(parent, "", "ul");
    for (const entry of entries) append(ul, entry, "li");
  }

  function renderRank(account) {
    if (!account) return;
    if (!rank.firstChild) {
      append(rank, "", "img").className = "rank-medal";
      append(rank, "", "h2").className = "rank-name";
      append(rank, "").className = "rank-stars";
      append(rank, "").className = "academic-current-mmr";
    }
    const [name, stars, mmr] = rank.querySelectorAll(".rank-name, .rank-stars, .academic-current-mmr");
    setRankMedal(rank.querySelector("img"), account.rank, account.mmr);
    name.textContent = `${account.rank.name} ${account.rank.subdivision}`;
    starsFor(stars, account.rank);
    mmr.textContent = `${integer(account.mmr)} MMR`;
    rank.hidden = false;
  }

  function chart(parent, points, title = "MMR evolution") {
    const graphic = panel(parent, title);
    if (!points.length) {
      note(graphic, "No rating transactions in this period.");
      return;
    }
    const canvas = append(graphic, "", "canvas");
    canvas.width = 1000;
    canvas.height = 230;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Rating over time. Recorded balances are available in the table below.");
    const context = canvas.getContext("2d");
    const balances = points.map(row => BigInt(row.mmr));
    const low = balances.reduce((x, y) => x < y ? x : y);
    const high = balances.reduce((x, y) => x > y ? x : y);
    const span = high - low || 1n;
    const right = 984;
    context.font = "14px Inter, sans-serif";
    const left = Math.min(260, Math.max(78, context.measureText(integer(high)).width + 14));
    const start = points[0].at;
    const end = points.at(-1).at;
    const x = (point, i) => left + (right - left) * (end === start ? i / Math.max(1, points.length - 1) : (point.at - start) / (end - start));
    const y = value => 184 - 160 * Number((value - low) * 10000n / span) / 10000;
    const palette = getComputedStyle(document.documentElement);
    context.fillStyle = palette.getPropertyValue("--secondary").trim();
    context.strokeStyle = palette.getPropertyValue("--border-control").trim();
    for (const tick of new Set([low, (low + high) / 2n, high])) {
      const height = y(tick);
      context.fillText(integer(tick), 0, height + 4);
      context.beginPath();
      context.moveTo(left, height);
      context.lineTo(right, height);
      context.stroke();
    }
    context.fillText(date(start).slice(0, 10), left, 218);
    if (end !== start) {
      context.textAlign = "right";
      context.fillText(date(end).slice(0, 10), right, 218);
    }
    context.strokeStyle = context.fillStyle = palette.getPropertyValue("--accent").trim();
    context.lineWidth = 3;
    context.beginPath();
    points.forEach((point, i) => {
      if (i === 0) context.moveTo(x(point, i), y(balances[i]));
      else {
        context.lineTo(x(point, i), y(balances[i - 1]));
        context.lineTo(x(point, i), y(balances[i]));
      }
    });
    context.stroke();
    context.beginPath();
    context.arc(x(points.at(-1), points.length - 1), y(balances.at(-1)), 4, 0, Math.PI * 2);
    context.fill();
    const details = append(graphic, "", "details");
    append(details, "View plotted transactions", "summary");
    table(details, "Rating transactions", ["Date (UTC)", "Transaction", "MMR"], points.slice().reverse().map(row =>
      [date(row.at), row.result === "Protected Defeat" ? row.result : row.reason || row.result, rating(row)]));
  }

  function historyGrid(parent, rows, onRow) {
    table(parent, "Exercise History", ["Date", "Exercise / Topic", "Time limit", "Result", "Hints", "MMR"], rows.map(row => {
      const label = document.createElement("div");
      button(label, row.title, event => onRow(row, event.currentTarget)).className = "academic-row-button";
      if (row.area) append(label, row.area, "small").className = "muted";
      if (row.hardcore) {
        const mode = append(label, "Hardcore", "span");
        mode.className = "badge history-hardcore";
        mode.dataset.tone = "current";
      }
      let result = row.result;
      if (row.result === "Abandoned") {
        result = document.createElement("span");
        result.className = "badge";
        result.dataset.tone = "error";
        result.textContent = `Abandoned ${integer(row.mmr)} (${signed(row.nominal)})`;
        result.title = `Remaining MMR · nominal penalty ${signed(row.nominal)} · applied ${signed(row.delta)}`;
      }
      if (row.result === "Protected Defeat") {
        result = document.createElement("span");
        result.className = "badge";
        result.textContent = row.result;
      }
      const mmr = document.createElement("span");
      mmr.textContent = rating(row);
      if (row.delta != null && BigInt(row.delta) !== 0n) mmr.dataset.tone = BigInt(row.delta) > 0n ? "success" : "error";
      return [date(row.at), label, row.time_limit == null ? "—" : seconds(row.time_limit),
        result, row.hints ?? "—", mmr];
    }), "No exercise records match these filters.");
  }

  function showDetail(parent, row, trigger) {
    parent.replaceChildren();
    parent.hidden = false;
    const detail = panel(parent, row.title);
    const close = button(detail, "Close details", () => {
      parent.hidden = true;
      trigger?.focus();
    });
    close.className = "academic-detail-close";
    note(detail, `${row.kind} · ${date(row.at)} UTC`);
    const elapsed = row.elapsed;
    metrics(detail, [
      ["Result", row.result], ["Designated limit", seconds(row.time_limit)], ["Elapsed", seconds(elapsed)],
      ["Time used", elapsed == null ? missing : percent(elapsed / row.time_limit)],
      ["Time remaining", elapsed == null ? missing : seconds(row.time_limit - elapsed)],
      ["Successful validations", row.successful ?? missing], ["Unsuccessful validations", row.failed ?? missing],
      ["Hints revealed", row.hints ?? missing], ["Hints already available", row.initial_hints ?? missing],
      ["Difficulty", row.difficulty ?? missing], ["Hardcore", row.hardcore == null ? missing : row.hardcore ? "Yes" : "No"],
      ["Previous MMR", row.before == null ? missing : integer(row.before)], ["Resulting MMR", rating(row)],
      ...(row.shields_before == null ? [] : [
        ["Hardcore streak", `${row.previous_streak} → ${row.streak}`],
        ["Streak Shields", `${row.shields_before} → ${row.shields_after}`],
        ["Settled (UTC)", date(row.settled_at)],
      ]),
    ]);
    detail.querySelector("h3").tabIndex = -1;
    detail.querySelector("h3").focus({preventScroll: true});
    detail.scrollIntoView({block: "nearest"});
  }

  function renderHistory(parent) {
    const card = panel(parent, "Exercise History");
    note(card, "Dates are in UTC. Time limit is the assigned duration. A dash indicates unavailable evidence.");
    const controls = append(card, "", "form");
    controls.className = "academic-filters";
    controls.addEventListener("submit", event => event.preventDefault());
    const searchLabel = append(controls, "", "label");
    append(searchLabel, "Search exercise or topic", "span");
    const search = append(searchLabel, "", "input");
    search.type = "search";
    search.maxLength = 160;
    search.value = historySelection?.title ?? "";
    const filter = select(controls, "Result", [["", "All results"], ...results.map(value => [value, value])], "");
    const days = select(controls, "Period", periods, historyDays);
    const sort = select(controls, "Date order", [["desc", "Newest first"], ["asc", "Oldest first"]], "desc");
    const target = append(card, "", "div");
    const pagination = append(card, "", "div");
    pagination.className = "academic-pagination";
    const detail = append(parent, "", "div");
    detail.hidden = true;
    let version = 0;
    let debounce;
    let current = 1;
    const previous = button(pagination, "Previous", () => load(current - 1));
    const position = append(pagination, "", "span");
    position.setAttribute("role", "status");
    const next = button(pagination, "Next", () => load(current + 1));

    async function load(page) {
      const id = ++version;
      previous.disabled = next.disabled = true;
      try {
        const query = new URLSearchParams({section: "history", days: days.value, q: search.value,
          result: filter.value, sort: sort.value, page});
        const data = await request(`${URL_ROOT}?${query}`);
        if (id !== version || !target.isConnected) return;
        target.replaceChildren();
        detail.hidden = true;
        current = data.page;
        position.textContent = `Page ${current}`;
        previous.disabled = current === 1;
        next.disabled = !data.more;
        historyGrid(target, data.rows, (row, trigger) => showDetail(detail, row, trigger));
        if (historySelection) {
          const selected = data.rows.find(row => row.identity === historySelection.identity && row.kind === historySelection.kind);
          historySelection = undefined;
          if (selected) showDetail(detail, selected);
        }
      } catch {
        if (id === version) target.textContent = "Exercise history could not load. Adjust a filter to retry.";
      }
    }

    search.addEventListener("input", () => {
      clearTimeout(debounce);
      version++;
      debounce = setTimeout(() => load(1), 170);
    });
    for (const input of [filter, days, sort]) input.addEventListener("change", () => {
      historyDays = days.value;
      clearTimeout(debounce);
      load(1);
    });
    refreshCurrent = () => load(current);
    return load(1);
  }

  function overview(parent, data) {
    const summary = panel(parent, "Learning at a glance");
    metrics(summary, [
      ["Required exercises verified", `${count(data.coverage)} · ${percent(data.coverage.rate)}`],
      ["Completions within time", fraction(data.timing.within)], ["Timed attempts", data.timing.attempts],
      ["Peak MMR", integer(data.account.peak)],
    ]);
    const pair = append(parent, "", "div");
    pair.className = "academic-pair";
    chart(pair, data.chart);
    const performance = panel(pair, "Learning performance");
    const measures = append(performance, "", "dl");
    measures.className = "academic-measures";
    for (const [label, value] of [["Median resolution", seconds(data.timing.median)],
      ["First-validation success", fraction(data.timing.first)], ["No-hint completions", fraction(data.timing.autonomy)],
      ["Verified competencies", data.competencies.length], ["Reviews verified", data.reviews]]) {
      append(measures, label, "dt");
      append(measures, String(value), "dd");
    }
    note(performance, "First-validation and hint measures use attempts with recorded evidence.");
    const recent = panel(parent, "Recent activity");
    historyGrid(recent, data.recent, row => {
      historySelection = row;
      historyDays = "0";
      activate("history");
    });
    const reinforcement = panel(parent, "Areas to revisit");
    recommendations(reinforcement, data.recommendations, false);
  }

  function timingRows(rows) {
    return rows.map(row => [row.label, row.timed_n, seconds(row.mean), seconds(row.median),
      percent(row.limit_use), row.timeouts]);
  }

  function time(parent, data) {
    const summary = panel(parent, "Designated time and observed resolution");
    metrics(summary, [["Timed resolutions", data.timing.timed_n], ["Mean elapsed", seconds(data.timing.mean)],
      ["Median elapsed", seconds(data.timing.median)], ["Median share of assigned time", percent(data.timing.limit_use)],
      ["Completions within time", fraction(data.timing.within)], ["Timed out", data.timing.timeouts]]);
    note(summary, "Elapsed statistics use verified in-time captures. Timeout and recovery records appear separately.");
    const headings = ["Group", "Timed wins", "Mean", "Median", "Median limit used", "Timeouts"];
    table(panel(parent, "Time by curriculum area"), "Timing by area", headings, timingRows(data.areas));
    table(panel(parent, "Time by assessment difficulty"), "Timing by difficulty", headings, timingRows(data.difficulty));
    table(panel(parent, "Topics using more of the assigned time"), "Topics by median limit use",
      ["Tool or concept", "Timed wins", "Median elapsed", "Median limit used"],
      data.topics.map(row => [row.label, row.timed_n, seconds(row.median), percent(row.limit_use)]));
    table(panel(parent, "Comparable exercises over time"), "Monthly timing",
      ["Month (UTC)", "Difficulty", "Timed wins", "Median elapsed", "Median limit used"],
      data.trend.map(row => [row.month, row.label, row.timed_n, seconds(row.median), percent(row.limit_use)]));
    table(panel(parent, "Timeout and academic recovery"), "Timeouts and recoveries",
      ["Date (UTC)", "Exercise", "Time limit", "Result"], data.timeouts.map(row =>
        [date(row.at), row.title, seconds(row.time_limit), row.result]));
  }

  function recommendations(parent, items, actions) {
    if (!items.length) {
      note(parent, "No reinforcement recommendation meets the evidence criteria.");
      return;
    }
    const entries = append(parent, "", "ul");
    entries.className = "academic-reviews";
    for (const item of items) {
      const entry = append(entries, "", "li");
      append(entry, item.title, "strong");
      note(entry, `${item.area} · ${item.reasons.join(" · ")}`);
      if (actions) {
        if (!item.reviews.length) button(entry, "Open exercise", () => openActivity(item.id));
        for (const review of item.reviews) button(entry, review.title, () => openActivity(review.id));
      }
    }
  }

  function review(parent, data) {
    recommendations(panel(parent, "Suggested reinforcement"), data.recommendations, true);
    const eligible = panel(parent, "Available curriculum reviews");
    if (!data.reviews.length) note(eligible, "Reviews unlock when their required activity is verified.");
    else table(eligible, "Available reviews", ["Review", "State"], data.reviews.map(item => {
      const container = document.createElement("div");
      button(container, item.title, () => openActivity(item.id)).className = "academic-row-button";
      return [container, item.verified ? "Verified" : "Available"];
    }));
  }

  async function mastery(parent) {
    const card = panel(parent, "Verified curriculum evidence");
    const filters = append(card, "", "div");
    filters.className = "academic-filters";
    const group = select(filters, "Group by", [["area", "Knowledge area"], ["unit", "Unit"],
      ["topic", "Tool, command or concept"], ["competency", "Competency"]], "area");
    note(card, "Coverage counts verified required activities. Topic tags describe curriculum content. Specific command use is verified only when the exercise assesses that tool.");
    const body = append(card, "", "div");
    const detail = append(parent, "", "div");
    let version = 0;

    async function load(key) {
      const id = ++version;
      const query = new URLSearchParams({section: "mastery", group: group.value});
      if (key != null) query.set("key", key);
      try {
        const data = await request(`${URL_ROOT}?${query}`);
        if (!card.isConnected || version !== id) return;
        if (key != null && data.detail) {
          detail.replaceChildren();
          const scope = panel(detail, data.detail.label);
          if (data.detail.verified != null) note(scope,
            data.detail.verified ? "Verified competency evidence is recorded." : "No pinned verification is recorded for this competency.");
          table(scope, "Evidence by exercise", ["Exercise", "Outcome", "Recorded validations", "Hints", "Timed resolution"],
            data.detail.activities.map(row => [row.title,
              row.verified ? (row.review ? "Review verified" : "Verified") : "No verification",
              row.academic?.checks ?? "—", row.academic?.hints ?? "—", fraction(row.timing.resolution)]));
          scope.querySelector("h3").tabIndex = -1;
          scope.querySelector("h3").focus();
          return;
        }
        body.replaceChildren();
        detail.replaceChildren();
        note(body, `${data.verified_skills} published competencies have verified activity evidence.`);
        table(body, "Curriculum and assessment evidence", ["Group", "Required verified", "Timed resolution",
          "Median elapsed", "First-validation success", "No-hint completion", "Hints", "Unsuccessful checks"],
        data.groups.map(row => {
          const label = document.createElement("span");
          button(label, row.label, () => load(row.key)).className = "academic-row-button";
          if (row.verified) append(label, "Verified evidence", "small").className = "muted";
          return [label, row.coverage.total ? count(row.coverage) : "—", fraction(row.timing.resolution),
            seconds(row.timing.median), fraction(row.timing.first), fraction(row.timing.autonomy), row.hints, row.failed];
        }));
      } catch {
        if (id === version) body.textContent = "Technical evidence could not load.";
      }
    }

    group.addEventListener("change", () => load());
    await load();
  }

  function report(parent, data) {
    const summary = panel(parent, "Individual learning report");
    summary.classList.add("academic-print-title");
    note(summary, `${data.learner} · ${data.start == null ? "All recorded time" : date(data.start)} to ${date(data.end)} UTC`);
    metrics(summary, [["Required verified", count(data.coverage)], ["Reviews verified", data.reviews],
      ["Timed resolution", fraction(data.timing.resolution)], ["Validation precision", fraction(data.validation)],
      ["First-validation success", fraction(data.timing.first)], ["No-hint completions", fraction(data.timing.autonomy)],
      ["Median timed resolution", seconds(data.timing.median)], ["Median assigned time used", percent(data.timing.limit_use)],
      ["Days with recorded validations", data.active_days], ["Current MMR", integer(data.account.mmr)]]);
    const strengths = panel(parent, "Verified competencies");
    if (data.competencies.length) {
      list(strengths, data.competencies.map(skill => skill.title));
      strengths.querySelector("ul").className = "academic-competencies";
    }
    else note(strengths, "No verified competency evidence in this period.");
    table(panel(parent, "Curriculum coverage and practice"), "Curriculum areas",
      ["Area", "Required verified", "Timed resolution", "Unsuccessful checks"],
      data.areas.filter(row => row.coverage.n || row.checks || row.timing.attempts).map(row =>
        [row.label, count(row.coverage), fraction(row.timing.resolution), row.failed]));
    recommendations(panel(parent, "Difficulties and reinforcement"), data.recommendations, false);
    table(panel(parent, "Learning constancy"), "Weekly study observations", ["Week starting (UTC)", "Active days", "Validations"],
      data.weeks.map(row => [row.week, row.days, row.checks]));
    table(panel(parent, "Change across comparable attempts"), "Earlier and later outcomes",
      ["Difficulty", "Earlier resolution", "Later resolution", "Earlier time used", "Later time used"],
      data.comparison.map(row => [row.label, fraction(row.earlier.resolution), fraction(row.later.resolution),
        percent(row.earlier.limit_use), percent(row.later.limit_use)]),
      "Comparable results are needed in both halves of the period.");
    chart(parent, data.chart, "Rating history");
  }

  async function activate(name, refreshing = false) {
    const retained = refreshing && content.dataset.section === name;
    section = name;
    if (retained && name === "history" && refreshCurrent) return refreshCurrent();
    const id = ++generation;
    for (const tab of tabs) {
      const active = tab.dataset.section === name;
      tab.setAttribute("aria-selected", active);
      tab.tabIndex = active ? 0 : -1;
      if (active) content.setAttribute("aria-labelledby", tab.id);
    }
    if (!retained || name === "mastery") content.replaceChildren();
    content.dataset.section = name;
    if (name === "history") return renderHistory(content);
    if (name === "mastery") return mastery(content);
    const actions = retained ? content.querySelector(".academic-report-actions") : append(content, "", "div");
    actions.className = "academic-report-actions";
    const body = retained ? content.querySelector(".academic-stack") : append(content, "", "div");
    body.className = "academic-stack";
    if (!retained) body.textContent = "Loading evidence…";
    if (name === "report" && !retained) {
      const days = select(actions, "Report period", periods, reportDays);
      days.addEventListener("change", () => {
        reportDays = days.value;
        activate("report");
        content.querySelector("select").focus();
      });
    } else if (name !== "report") actions.hidden = true;
    try {
      const days = name === "report" ? reportDays : "0";
      const data = await request(`${URL_ROOT}?section=${name}&days=${days}`);
      if (id !== generation) return;
      body.replaceChildren();
      if (data.account) renderRank(data.account);
      if (name === "overview") overview(body, data);
      if (name === "time") time(body, data);
      if (name === "review") review(body, data);
      if (name === "report" && !retained) {
        const download = append(actions, "Download CSV", "a");
        download.href = `${URL_ROOT}/csv?days=${days}`;
        download.className = "academic-export";
        button(actions, "Print / Save PDF", () => window.print());
      }
      if (name === "report") report(body, data);
    } catch {
      if (id === generation && !retained) body.textContent = "Progress evidence could not load. Select a section to retry.";
    }
  }

  tabs.forEach((tab, index) => {
    tab.id = `academic-tab-${tab.dataset.section}`;
    tab.setAttribute("aria-controls", content.id);
    tab.addEventListener("click", () => activate(tab.dataset.section));
    tab.addEventListener("keydown", event => {
      const destination = {ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1}[event.key];
      if (destination == null) return;
      event.preventDefault();
      tabs[destination].focus();
      activate(tabs[destination].dataset.section);
    });
  });

  return {async refresh() {
    const rendering = activate(section, true);
    if (section !== "overview" && section !== "report") {
      const {account} = await request("/course/ranked");
      renderRank(account);
    }
    await rendering;
  }};
}
