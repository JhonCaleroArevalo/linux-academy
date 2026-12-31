"""Account-scoped academic evidence, history and export projections."""

import csv
import io
import json
from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean, median

from .ranked_analytics import DAY, records

CATALOG = """
    SELECT key AS exercise, value ->> 'title' AS title, value ->> 'area' AS area,
           value ->> 'difficulty' AS difficulty, value ->> 'review' AS review
    FROM json_each(:catalog)
"""
TIMED = """
    SELECT a.exercise, a.title, COALESCE(c.area, a.unit) AS area, a.started AS at,
        CASE WHEN r.result = 'Win' THEN 'Within time' WHEN r.result = 'Void' THEN 'Void'
             WHEN r.result = 'Protected Defeat' THEN 'Protected Defeat'
             WHEN q.attempt IS NOT NULL THEN 'Protection decision pending'
             WHEN r.reason = 'expired' THEN 'Timed out' WHEN r.reason = 'abandoned' THEN 'Abandoned'
             WHEN a.result IS NULL THEN 'In progress' ELSE 'Unrecorded' END AS result,
        a.deadline - a.started AS time_limit,
        CASE WHEN r.result = 'Win' AND r.captured_at >= a.started AND r.captured_at < a.deadline
             THEN r.captured_at - a.started END AS elapsed,
        o.hints, o.initial_hints,
        CASE WHEN o.checks_complete AND r.result IN ('Win', 'Loss', 'Protected Defeat') THEN o.failed END AS failed,
        CASE WHEN o.checks_complete AND r.result IN ('Win', 'Loss', 'Protected Defeat') THEN r.result = 'Win' END AS successful,
        r.before, r.after AS mmr, r.effective AS delta, r.nominal,
        CASE a.difficulty WHEN 'Normal' THEN 'Standard' ELSE a.difficulty END AS difficulty,
        a.hardcore, r.reason, 'Timed attempt' AS kind, a.rowid AS identity,
        a.attempt_id, r.at AS settled_at, r.previous_streak, r.streak,
        s.before AS shields_before, s.after AS shields_after
    FROM ranked_attempt a LEFT JOIN ranked_result r ON a.exercise = r.exercise
    LEFT JOIN progress_attempt_observation o ON o.exercise = a.exercise
    LEFT JOIN ranked_timeout_choice q ON q.attempt = a.attempt_id
    LEFT JOIN shield_use s ON s.attempt = a.attempt_id
    LEFT JOIN catalog c ON c.exercise = a.exercise
"""
RECOVERY = """
    SELECT e.exercise, a.title, COALESCE(c.area, a.unit) AS area, e.completed AS at,
        CASE WHEN r.reason = 'expired' THEN 'Completed after timeout' ELSE 'Academic recovery' END AS result,
        NULL AS time_limit, NULL AS elapsed, NULL AS hints, NULL AS initial_hints, NULL AS failed,
        NULL AS successful, NULL AS before, NULL AS mmr, NULL AS delta, NULL AS nominal, c.difficulty,
        NULL AS hardcore, NULL AS reason, 'Academic completion' AS kind, e.rowid AS identity,
        NULL, NULL, NULL, NULL, NULL, NULL
    FROM evaluated_completion e JOIN ranked_attempt a ON e.exercise = a.exercise
    JOIN ranked_result r ON e.exercise = r.exercise LEFT JOIN catalog c ON c.exercise = e.exercise
"""
UNTIMED = """
    SELECT e.exercise, COALESCE(c.title, e.exercise) AS title, c.area, unixepoch(e.recorded_at) AS at,
        CASE WHEN e.value = 0 THEN 'Validation unsuccessful'
             WHEN e.value = 1 AND c.review THEN 'Review verified'
             WHEN e.value = 1 THEN 'Academic verification' ELSE 'Unrecorded' END AS result,
        NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, c.difficulty, NULL, NULL,
        CASE WHEN c.review THEN 'Review validation' ELSE 'Academic validation' END AS kind, e.event_id AS identity, NULL, NULL, NULL, NULL, NULL, NULL
    FROM course_events e LEFT JOIN catalog c ON e.exercise = c.exercise
    WHERE e.release = :release AND e.event = 'validation'
      AND NOT EXISTS (SELECT 1 FROM ranked_attempt a WHERE a.exercise = e.exercise)
    UNION ALL
    SELECT e.exercise, COALESCE(c.title, e.exercise), c.area, NULL, 'Academic completion',
        NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, c.difficulty, NULL, NULL,
        'Academic completion', e.rowid, NULL, NULL, NULL, NULL, NULL, NULL
    FROM course_completions e LEFT JOIN catalog c ON e.exercise = c.exercise
    WHERE e.release = :release
      AND NOT EXISTS (SELECT 1 FROM ranked_attempt a WHERE a.exercise = e.exercise)
      AND NOT EXISTS (SELECT 1 FROM course_events v WHERE v.release = e.release AND v.exercise = e.exercise
                      AND v.event = 'validation' AND v.value = 1)
"""
HISTORY = f"WITH catalog AS ({CATALOG}), evidence AS ({TIMED} UNION ALL {RECOVERY} UNION ALL {UNTIMED})"
TIMELINE = """
    SELECT sequence, at, before, after AS mmr, effective AS delta, result, reason
    FROM ranked_result WHERE (:cutoff IS NULL OR at >= :cutoff) AND at <= :now
"""
PAGE = 15


def metric(numerator, denominator):
    return {"n": numerator, "total": denominator, "rate": numerator / denominator if denominator else None}


def period(at, cutoff, now):
    return (cutoff is None if at is None else (cutoff is None or cutoff <= at) and at <= now)


def outcome_metrics(rows):
    attempts = [row for row in rows if row["kind"] == "Timed attempt"]
    wins = [row for row in attempts if row["result"] == "Within time"]
    timed = [row for row in wins if row["elapsed"] is not None]
    losses = [row for row in attempts if row["result"] in ("Timed out", "Abandoned", "Protected Defeat")]
    early = [row for row in wins if row["failed"] is not None]
    observed = [row for row in wins if row["initial_hints"] is not None]
    times = [row["elapsed"] for row in timed]
    late = sum(row["result"] == "Completed after timeout" for row in rows)
    return {
        "attempts": len(attempts), "wins": len(wins), "losses": len(losses),
        "voids": sum(row["result"] == "Void" for row in attempts),
        "open": sum(row["result"] in ("In progress", "Protection decision pending") for row in attempts),
        "timeouts": sum(row["result"] in ("Timed out", "Protected Defeat") for row in losses), "late": late,
        "resolution": metric(len(wins), len(wins) + len(losses)),
        "within": metric(len(wins), len(wins) + late),
        "first": metric(sum(row["failed"] == 0 for row in early), len(early)),
        "autonomy": metric(sum(row["initial_hints"] + row["hints"] == 0 for row in observed), len(observed)),
        "timed_n": len(times),
        "mean": mean(times) if times else None,
        "median": median(times) if times else None,
        "limit_use": median(row["elapsed"] / row["time_limit"] for row in timed) if timed else None,
    }


class ProgressReport:
    RESULTS = ("Within time", "Timed out", "Protected Defeat", "Abandoned", "Void", "In progress",
               "Protection decision pending", "Completed after timeout",
               "Academic recovery", "Academic verification", "Validation unsuccessful", "Review verified",
               "Academic completion", "Unrecorded")

    def __init__(self, progress, account, now, days):
        self.progress = progress
        self.db = progress.db
        self.account = account
        self.now = now
        self.days = days
        self.cutoff = now - days * DAY if days else None
        self.meta = {}
        self.skills = progress.manifest.get("competencies", {})
        self.topics = progress.manifest.get("topics", {})
        self.teaching = progress.manifest.get("teaching", {})
        for key, activity in progress.activities.items():
            unit = progress.unit_by_exercise[activity.get("parent", key)]
            reporting = activity.get("reporting_unit", unit)
            self.meta[key] = {
                "title": activity["title"], "area": reporting.get("stage") or
                ("Shell and files" if unit["unit"] == "shell-terminal" else "Composition and text"),
                "unit": reporting["title"], "difficulty": activity["difficulty"], "review": key in progress.reviews,
            }
        self.args = {"catalog": json.dumps(self.meta), "release": progress.release,
                     "cutoff": self.cutoff, "now": self.now}

    def history_rows(self, search="", result="", sort="desc", page=None):
        direction = "ASC" if sort == "asc" else "DESC"
        where = """
            WHERE (:cutoff IS NULL OR at >= :cutoff) AND (at IS NULL OR at <= :now)
            AND (:result = '' OR result = :result)
            AND instr(lower(title || ' ' || coalesce(area, '')), lower(:search)) > 0
        """
        # SQLite instr(text, '') is 1, so an empty search includes every row.
        statement = f"""{HISTORY}
            SELECT * FROM evidence {where} ORDER BY at IS NULL, at {direction}, kind, identity {direction}
        """
        args = self.args | {"search": search, "result": result}
        if page is not None:
            statement += " LIMIT :limit OFFSET :offset"
            args |= {"limit": PAGE + 1, "offset": (page - 1) * PAGE}
        return records(self.db, statement, args)

    def history(self, page, search, result, sort):
        rows = self.history_rows(search, result, sort, page)
        return {"rows": rows[:PAGE], "more": len(rows) > PAGE, "page": page, "days": self.days}

    def academic_evidence(self):
        activity = {row["exercise"]: row for row in records(self.db, """
            SELECT exercise, count(*) FILTER (WHERE event = 'validation' AND value IN (0, 1)) AS checks,
                   count(*) FILTER (WHERE event = 'validation' AND value = 1) AS passed,
                   count(*) FILTER (WHERE event = 'hint') AS hints
            FROM course_events WHERE release = :release AND event IN ('validation', 'hint')
              AND (:cutoff IS NULL OR unixepoch(recorded_at) >= :cutoff)
              AND (unixepoch(recorded_at) IS NULL OR unixepoch(recorded_at) <= :now)
            GROUP BY exercise
        """, self.args)}
        first = dict(self.db.execute("""
            SELECT exercise, min(unixepoch(recorded_at))
            FROM course_events WHERE release = :release AND event = 'validation' AND value = 1 GROUP BY exercise
        """, self.args))
        active_days = dict(self.db.execute("""
            SELECT unixepoch(recorded_at) / 86400, count(*) FROM course_events
            WHERE release = :release AND event = 'validation'
              AND unixepoch(recorded_at) BETWEEN coalesce(:cutoff, -9223372036854775808) AND :now
            GROUP BY unixepoch(recorded_at) / 86400
        """, self.args))
        return activity, first, active_days

    def analyses(self):
        rows = records(self.db, f"""
            WITH catalog AS ({CATALOG}), attempts AS ({TIMED} UNION ALL {RECOVERY})
            SELECT * FROM attempts WHERE (:cutoff IS NULL OR at >= :cutoff) AND at <= :now
        """, self.args)
        activity, first, active_days = self.academic_evidence()
        required = self.progress.completed()
        reviewed = self.progress.review_completed()
        if self.cutoff is not None:
            required = {key for key in required if period(first.get(key), self.cutoff, self.now)}
            reviewed = {key for key in reviewed if period(first.get(key), self.cutoff, self.now)}
        return rows, activity, required, reviewed, active_days

    def skill_title(self, key):
        return self.teaching.get(key, {}).get("title", key)

    def covered_skills(self):
        observed = self.db.execute("""
            SELECT a.competencies FROM ranked_attempt a JOIN ranked_result r ON a.exercise = r.exercise
            WHERE r.result = 'Win' AND coalesce(r.captured_at, r.at)
                BETWEEN coalesce(:cutoff, -9223372036854775808) AND :now
            UNION ALL
            SELECT competencies FROM progress_verified_curriculum
            WHERE verified BETWEEN coalesce(:cutoff, -9223372036854775808) AND :now
        """, self.args)
        skills = {skill for raw, in observed for skill in json.loads(raw)}
        return [{"id": key, "title": self.skill_title(key)} for key in sorted(skills, key=self.skill_title)]

    def by_scope(self, group, rows, activity, completed, reviewed):
        scopes = defaultdict(set)
        for key, meta in self.meta.items():
            if group == "topic":
                labels = self.topics.get(key, ())
            elif group == "competency":
                labels = self.skills.get(key, {}).get("required", ())
            else:
                labels = (meta[group],)
            for label in labels:
                scopes[label].add(key)
        by_activity = defaultdict(list)
        for row in rows:
            by_activity[row["exercise"]].append(row)
        result = []
        label_for = self.skill_title if group == "competency" else str
        for key, keys in sorted(scopes.items(), key=lambda pair: label_for(pair[0])):
            label = label_for(key)
            observations = [row for key in keys for row in by_activity[key]]
            coverage = metric(len(keys & completed), len(keys & self.progress.exercises.keys()))
            academic = [activity[key] for key in keys if key in activity]
            checks = sum(row["checks"] for row in academic)
            passed = sum(row["passed"] for row in academic)
            result.append({"key": key, "label": label, "coverage": coverage, "reviews": len(keys & reviewed),
                           "checks": checks, "failed": checks - passed, "hints": sum(row["hints"] for row in academic),
                           "timing": outcome_metrics(observations),
                           "activities": [{"id": key, "title": self.meta[key]["title"],
                                           "review": self.meta[key]["review"], "verified": key in completed | reviewed,
                                           "academic": activity.get(key), "timing": outcome_metrics(by_activity[key])}
                                          for key in sorted(keys)]})
        return result

    def recommendations(self, rows, activity):
        complete = self.progress.completed()
        losses = {row["exercise"]: row["result"] for row in rows if row["result"] in ("Timed out", "Abandoned", "Protected Defeat")}
        suggestions = []
        for key, item in self.progress.exercises.items():
            if self.progress.locked(item, complete):
                continue
            seen = activity.get(key)
            failures = seen["checks"] - seen["passed"] if seen else 0
            hints = seen["hints"] if seen else 0
            reasons = []
            if failures >= 2:
                reasons.append(f"{failures} unsuccessful validations")
            if hints >= 2:
                reasons.append(f"{hints} hints revealed")
            if key in losses:
                reasons.append(losses[key])
            if reasons:
                variants = [{"id": review["id"], "title": review["title"]} for review in self.progress.reviews.values()
                            if review["parent"] == key and not self.progress.locked(review, complete)]
                suggestions.append({"id": key, "title": item["title"], "area": self.meta[key]["area"],
                                    "reasons": reasons, "reviews": variants, "weight": failures + hints + (key in losses)})
        return sorted(suggestions, key=lambda row: (-row["weight"], row["title"]))

    def chart(self):
        return records(self.db, f"""
            WITH timeline AS ({TIMELINE}), numbered AS (
                SELECT *, row_number() OVER (ORDER BY at, sequence) AS pos, count(*) OVER () AS total
                FROM timeline
            )
            SELECT at, before, mmr, delta, result, reason FROM numbered
            WHERE pos = 1 OR pos = total OR pos % max(1, (total + 197) / 198) = 0
            ORDER BY at, sequence
        """, self.args)

    def section(self, section, group, key):
        rows, activity, completed, reviewed, active_days = self.analyses()
        if section == "mastery":
            if group not in ("area", "unit", "topic", "competency"):
                group = "area"
            scopes = self.by_scope(group, rows, activity, completed, reviewed)
            verified = {item["id"] for item in self.covered_skills()}
            if group == "competency":
                for scope in scopes:
                    scope["verified"] = scope["key"] in verified
            if key is not None:
                return {"detail": next((scope for scope in scopes if scope["key"] == key), None)}
            return {"groups": [{k: v for k, v in scope.items() if k != "activities"} for scope in scopes],
                    "verified_skills": len(verified)}
        timing = outcome_metrics(rows)
        if section == "time":
            areas = defaultdict(list)
            comparable = defaultdict(list)
            monthly = defaultdict(list)
            topics = defaultdict(list)
            for row in rows:
                if row["kind"] != "Timed attempt":
                    continue
                label = row["difficulty"] + (" Hardcore" if row["hardcore"] else "")
                month = datetime.fromtimestamp(row["at"], timezone.utc).strftime("%Y-%m")
                areas[row["area"] or "Archived activity"].append(row)
                comparable[label].append(row)
                monthly[month, label].append(row)
                for topic in self.topics.get(row["exercise"], ()):
                    topics[topic].append(row)
            measured_topics = [{"label": label, **outcome_metrics(entries)} for label, entries in topics.items()]
            measured_topics = [row for row in measured_topics if row["limit_use"] is not None]
            measured_topics.sort(key=lambda row: (-row["limit_use"], row["label"]))
            return {"timing": timing, "topics": measured_topics[:10],
                    "areas": [{"label": label, **outcome_metrics(entries)} for label, entries in sorted(areas.items())],
                    "difficulty": [{"label": label, **outcome_metrics(entries)} for label, entries in sorted(comparable.items())],
                    "trend": [{"month": month, "label": label, **outcome_metrics(entries)}
                              for (month, label), entries in sorted(monthly.items())],
                    "timeouts": [row for row in rows if row["result"] in ("Timed out", "Protected Defeat", "Completed after timeout")]}
        suggestions = self.recommendations(rows, activity)
        if section == "review":
            complete = self.progress.completed()
            return {"recommendations": suggestions, "reviews": [
                {"id": item["id"], "title": item["title"], "verified": item["id"] in reviewed}
                for item in self.progress.reviews.values() if not self.progress.locked(item, complete)
            ]}
        checks = sum(item["checks"] for item in activity.values())
        passed = sum(item["passed"] for item in activity.values())
        by_week = defaultdict(lambda: {"days": 0, "checks": 0})
        for day, count in active_days.items():
            monday = day - (day + 3) % 7
            week = datetime.fromtimestamp(monday * DAY, timezone.utc).strftime("%Y-%m-%d")
            by_week[week]["days"] += 1
            by_week[week]["checks"] += count
        base = {"account": self.account, "days": self.days, "start": self.cutoff, "end": self.now,
                "coverage": metric(len(completed), len(self.progress.exercises)), "reviews": len(reviewed),
                "competencies": self.covered_skills(), "timing": timing,
                "validation": metric(passed, checks), "chart": self.chart(),
                "recommendations": suggestions[:5], "active_days": len(active_days),
                "weeks": [{"week": week, **counts} for week, counts in sorted(by_week.items())]}
        if section == "overview":
            base["recent"] = self.history_rows(page=1)[:5]
        else:
            scope = self.by_scope("area", rows, activity, completed, reviewed)
            base["areas"] = [{k: v for k, v in row.items() if k != "activities"} for row in scope]
            cohorts = defaultdict(lambda: ([], []))
            cutoff = self.cutoff if self.cutoff is not None else min((row["at"] for row in rows), default=self.now)
            midpoint = (cutoff + self.now) // 2
            for row in rows:
                if row["kind"] == "Timed attempt":
                    label = row["difficulty"] + (" Hardcore" if row["hardcore"] else "")
                    cohorts[label][row["at"] >= midpoint].append(row)
            base["comparison"] = [{"label": label, "earlier": outcome_metrics(early), "later": outcome_metrics(late)}
                                  for label, (early, late) in sorted(cohorts.items()) if early and late]
        return base

    def csv(self):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("Record type", "Date (UTC)", "Exercise ID", "Exercise / Topic", "Area", "Time limit (s)",
                         "Result", "Hints", "MMR", "Effective MMR change", "Previous MMR",
                         "Elapsed (s)", "Successful validations", "Unsuccessful validations", "Difficulty", "Hardcore",
                         "Attempt ID", "Settlement date (UTC)", "Previous Hardcore streak", "Hardcore streak",
                         "Shields before", "Shields after"))
        for row in self.history_rows():
            writer.writerow((row["kind"], utc(row["at"]), safe_cell(row["exercise"]), safe_cell(row["title"]),
                             safe_cell(row["area"]), row["time_limit"], row["result"], row["hints"], row["mmr"],
                             row["delta"], row["before"], row["elapsed"], row["successful"], row["failed"],
                             row["difficulty"], row["hardcore"], row["attempt_id"], utc(row["settled_at"]),
                             row["previous_streak"], row["streak"], row["shields_before"], row["shields_after"]))
        for row in records(self.db, TIMELINE + " ORDER BY at DESC, sequence DESC", self.args):
            writer.writerow(("Rating ledger", utc(row["at"]), "", "", "", "", row["result"], "",
                             row["mmr"], row["delta"], row["before"]))
        _, activity, completed, reviewed, _ = self.analyses()
        for key in sorted(activity.keys() | completed | reviewed):
            item = self.meta.get(key, {})
            evidence = activity.get(key, {})
            status = "Required verified" if key in completed else "Review verified" if key in reviewed else ""
            passed = evidence.get("passed")
            writer.writerow(("Academic activity totals", "", safe_cell(key), safe_cell(item.get("title")),
                             safe_cell(item.get("area")), "", status, evidence.get("hints"), "", "", "", "",
                             passed, evidence["checks"] - passed if passed is not None else None,
                             item.get("difficulty")))
        for skill in self.covered_skills():
            writer.writerow(("Verified competency", "", safe_cell(skill["id"]), safe_cell(skill["title"])))
        return output.getvalue()


def utc(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat() if at is not None else ""


def safe_cell(value):
    return "'" + value if value and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value
