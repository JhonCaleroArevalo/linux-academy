"""Ranked reports based on persisted assessment and ledger facts."""

import json
from collections import defaultdict
from statistics import pstdev

from .ranked_rules import standing

DAY = 86400
PAGE = 25
MODES = ("Normal", "Difficult", "Normal Hardcore", "Difficult Hardcore")
ASSESSMENTS = """
    FROM ranked_attempt a JOIN ranked_result r ON a.exercise = r.exercise
"""
TIMED = "CASE WHEN r.result = 'Win' THEN r.captured_at - a.started END"


def records(db, sql, args=()):
    cursor = db.execute(sql, args)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def page(rows, limit=PAGE):
    return {"rows": rows[:limit], "more": len(rows) > limit}


def scored(rows):
    return [row for row in rows if row["result"] in ("Win", "Loss", "Protected Defeat")]


def totals(rows):
    wins = sum(row["result"] == "Win" for row in rows)
    losses = sum(row["result"] in ("Loss", "Protected Defeat") for row in rows)
    times = [row["seconds"] for row in rows if row["seconds"] is not None]
    return {"assessments": len(rows), "wins": wins, "losses": losses,
            "win_rate": wins / (wins + losses) if wins + losses else None,
            "average_seconds": round(sum(times) / len(times), 1) if times else None}


def recent(rows, now):
    current = [row for row in rows if now - 30 * DAY <= row["at"] <= now]
    prior = [row for row in rows if now - 60 * DAY <= row["at"] < now - 30 * DAY]
    return totals(current), totals(prior)


def performance(rows, now):
    current, prior = recent(rows, now)
    return totals(rows) | {"recent": current, "prior": prior}


def consistent(rows, now):
    weeks = [[row for row in rows if now - (week + 1) * 7 * DAY < row["at"] <= now - week * 7 * DAY]
             for week in reversed(range(4))]
    weeks = [totals(week) for week in weeks]
    if any(week["assessments"] < 3 for week in weeks):
        return None
    rates = [week["win_rate"] for week in weeks]
    return {"weeks": weeks, "spread": pstdev(rates),
            "loss_rate": sum(week["losses"] for week in weeks) / sum(week["assessments"] for week in weeks)}


def chart(db, now, offset, days):
    cutoff = now - days * DAY if days else -(2**63)
    rows = records(db, """
        SELECT sequence, at, result, reason, before, after, effective
        FROM ranked_result WHERE at BETWEEN ? AND ?
        ORDER BY at DESC, sequence DESC LIMIT 101 OFFSET ?
    """, (cutoff, now, offset))
    for row in rows[:100]:
        old, new = [standing(int(row[side])) for side in ("before", "after")]
        row["rank_change"] = f'{new["name"]} {new["subdivision"]}' if (
            old["name"], old["subdivision"]) != (new["name"], new["subdivision"]) else None
    peak = db.execute("SELECT peak FROM ranked_account WHERE slot = 1").fetchone()
    return page(rows, 100) | {"peak": peak[0] if peak else None}


def sessions(db, offset):
    groups = records(db, f"""
        SELECT a.session, min(a.started) AS first_attempt, max(r.at) AS last_result,
            s.started, s.ended, s.initial_mmr, s.final_mmr, count(*) AS assessments,
            count(*) FILTER (WHERE r.result = 'Win') AS wins,
            count(*) FILTER (WHERE r.result IN ('Loss', 'Protected Defeat')) AS losses,
            count(*) FILTER (WHERE r.result = 'Void') AS voids,
            count(*) FILTER (WHERE r.result = 'Win' OR c.completed IS NOT NULL) AS completed,
            avg({TIMED}) AS average_seconds,
            sum(CASE r.result WHEN 'Win' THEN r.captured_at - a.started
                WHEN 'Loss' THEN max(0, min(r.at, a.deadline) - a.started)
                WHEN 'Protected Defeat' THEN a.deadline - a.started END) AS timed_seconds
        {ASSESSMENTS}
        LEFT JOIN evaluated_session s ON s.session = a.session
        LEFT JOIN evaluated_completion c ON c.exercise = a.exercise
        GROUP BY a.session ORDER BY a.session DESC LIMIT ? OFFSET ?
    """, (PAGE + 1, offset))
    for row in groups[:PAGE]:
        for label, column, direction in (("initial_mmr", "before", "ASC"), ("final_mmr", "after", "DESC")):
            if row[label] is not None:
                continue
            row[label] = db.execute(f"""
                SELECT r.{column} {ASSESSMENTS} WHERE a.session = ?
                ORDER BY r.sequence {direction} LIMIT 1
            """, (row["session"],)).fetchone()[0]
        row["delta"] = str(int(row["final_mmr"]) - int(row["initial_mmr"]))
        row["elapsed"] = row["ended"] - row["started"] if row["ended"] is not None and row["started"] is not None else None
    return page(groups)


def report(db, section, now, offset, days, session, reviews):
    if section == "sessions":
        return sessions(db, offset)
    if section == "activities":
        return page(records(db, f"""
            SELECT a.title, a.exercise, a.revision, a.difficulty, a.hardcore, a.started,
                r.result, r.reason, r.at, r.before, r.after, {TIMED} AS seconds,
                c.completed AS recovered
            {ASSESSMENTS} LEFT JOIN evaluated_completion c ON c.exercise = a.exercise
            WHERE a.session = ? ORDER BY a.started, a.exercise LIMIT ? OFFSET ?
        """, (session, PAGE + 1, offset)))
    if section == "evolution":
        return chart(db, now, offset, days)
    rows = records(db, f"""
        SELECT a.unit, a.difficulty, a.hardcore, a.competencies, r.result, r.at, {TIMED} AS seconds
        {ASSESSMENTS} ORDER BY r.sequence
    """)
    by_skill = defaultdict(list)
    for row in rows:
        for skill in set(json.loads(row["competencies"])):
            by_skill[skill].append(row)
    if section == "competencies":
        result = []
        for skill in sorted(by_skill)[offset:offset + PAGE + 1]:
            source = by_skill[skill]
            result.append({"label": skill, "voids": len(source) - len(scored(source)),
                           **performance(scored(source), now),
                           "conventional": totals(scored([row for row in source if not row["hardcore"]])),
                           "hardcore": totals(scored([row for row in source if row["hardcore"]])),
                           "consistency": consistent(scored(source), now)})
        return page(result)
    eligible = scored(rows)
    by_mode = defaultdict(list)
    by_unit = defaultdict(list)
    for row in eligible:
        by_mode[row["difficulty"] + (" Hardcore" if row["hardcore"] else "")].append(row)
        by_unit[row["unit"]].append(row)
    suggestions = []
    for skill, results in by_skill.items():
        current, prior = recent(scored(results), now)
        if all(window["assessments"] >= 4 and window["losses"] >= 2 and window["win_rate"] <= .5
               for window in (current, prior)):
            suggestions.append({"label": skill, "recent": current, "prior": prior, "reviews": reviews.get(skill, [])[:3]})
    suggestions.sort(key=lambda item: (-item["recent"]["losses"] - item["prior"]["losses"], item["label"]))
    return {"overview": totals(eligible) | {"assessments": len(rows), "voids": len(rows) - len(eligible)},
            "modes": [{"label": mode, **performance(by_mode[mode], now),
                       "consistency": consistent(by_mode[mode], now)} for mode in MODES],
            "modules": [{"label": unit, **totals(results)} for unit, results in by_unit.items()],
            "consistency": consistent(eligible, now), "recommendations": suggestions[:10],
            "suggestions_evaluable": any(all(window["assessments"] >= 4 for window in recent(scored(results), now))
                                         for results in by_skill.values())}
