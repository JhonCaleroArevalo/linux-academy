import asyncio
import json
import re
import shlex
import sqlite3
import time
import uuid
from pathlib import Path

from aiohttp import web

from .native_course import AREAS
from .ranked_rules import (
    DECAY_GRACE_DAYS, DECAY_PER_DAY, HARDCORE_GAIN_TENTHS, SCORES, THRESHOLDS,
    abandonment_loss, reward, standing, streak_bonus_policy, terms,
)
from .resources import activities
from .progress_report import ProgressReport
from .ranked_state import transaction
from .reward_catalog import SOURCES
from .rapid_fire import RapidFire, published_bank

MAINTENANCE = Path("/run/linux-academy-maintenance")

PRACTICE_FIXTURES = {
    "network-observation-listen": ("listener.py", ()),
    "network-http-body": ("http_fixture.py", (
        ("/ready", "/go"), ("/health", "/status"), ("service=ready", "practice=ready"),
    )),
    "dns-private-address": ("dns_fixture.py", (
        ("api.academy.test", "www.practice.test"), ("mail.academy.test", "mx.practice.test"),
        ("192.0.2.40", "198.51.100.17"), ("192.0.2.25", "198.51.100.23"),
        ("2001:db8::40", "2001:db8::17"),
    )),
}


def transferable_example(exercise, example):
    command = example["command"]
    if not any(str(root) in command for root in (*AREAS.values(), Path("/srv/academy/work"))):
        return example
    fixture = PRACTICE_FIXTURES.get(exercise["id"])
    if not fixture:
        return None
    name, replacements = fixture
    launch = next((line.partition(" > ")[0] for line in command.splitlines()
                   if line.startswith("python3 ") and line.partition(" > ")[0].endswith("/" + name)), None)
    if not launch:
        return None
    program = exercise["native_inputs"][0]["files"][name]
    for old, new in replacements:
        program = program.replace(old, new)
        command = command.replace(old, new)
    return {"command": command.replace(launch, "python3 -c " + shlex.quote(program), 1),
            "explanation": "This standalone practice fixture uses its own loopback port and sample data."}



def maintenance():
    return any(MAINTENANCE.glob("linux-academy*"))


async def validator_request(socket_path, action, key, arguments=None):
    try:
        async with asyncio.timeout(6):
            reader, writer = await asyncio.open_unix_connection(socket_path, limit=8192)
            try:
                message = f"{action} {key}"
                if arguments is not None:
                    message += " " + json.dumps(arguments)
                writer.write((message + "\n").encode())
                await writer.drain()
                return json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()
    except (TimeoutError, OSError, ValueError):
        raise web.HTTPServiceUnavailable(text="Exercise service unavailable.") from None


async def prepare_account_evidence(account, socket_path):
    progress = account.progress()
    granted = progress.completed() | progress.review_completed()
    granted.update(key for key, in progress.db.execute("""
        SELECT a.exercise FROM ranked_attempt a LEFT JOIN ranked_work w USING (exercise)
        WHERE a.result IS NOT NULL OR w.ready IS NOT 0
    """))
    for key in tuple(granted):
        if key in progress.activities:
            granted.update(progress.activities[key]["native_dependencies"])
    keys = (item["id"] for item, _ in activities(progress.manifest))
    mask = format(sum(1 << index for index, key in enumerate(keys) if key in granted), "x")
    result = await validator_request(socket_path, "select-evidence", "catalog", mask)
    if not result.get("success"):
        raise web.HTTPServiceUnavailable(text="The exercise evidence could not be prepared.")


def add_course_routes(app, store, accounts, socket_path, cookie, operation, catalog_info=None):
    def account(request):
        username = store.username(request.cookies.get(cookie))
        if username is None:
            raise web.HTTPUnauthorized()
        return accounts[store.profile(username)]

    def workspace(db):
        fields = "exercise, auto_next, auto_start, finish, session, hardcore, advance, advance_to, advance_revision, exited"
        state = dict(zip(fields.split(", "), db.execute(
            f"SELECT {fields} FROM workspace_session WHERE slot = 1",
        ).fetchone()))
        for flag in ("auto_next", "auto_start", "finish", "hardcore", "exited"):
            state[flag] = bool(state[flag])
        state["effective_auto_start"] = state["auto_start"] or state["hardcore"]
        state["effective_auto_next"] = state["auto_next"] or state["hardcore"]
        return state

    def select_workspace(db, key):
        db.execute("""UPDATE workspace_session
            SET exercise = ?, finish = 0, advance = NULL, advance_to = NULL, advance_revision = NULL, exited = 0
            WHERE slot = 1""", (key,))

    def close_workspace(db, ranked, state):
        if ranked is not None:
            db.execute("""
                UPDATE evaluated_session SET ended = ?, final_mmr = ? WHERE session = ? AND ended IS NULL
            """, (int(time.time()), ranked.account()["mmr"], state["session"]))
        db.execute("""UPDATE workspace_session
            SET finish = 0, advance = NULL, advance_to = NULL, advance_revision = NULL, exited = 1,
                hardcore = 0, session = session + 1 WHERE slot = 1""")

    def completion(progress, key, ranked):
        db = progress.db
        previously_complete = key in progress.completed() or bool(progress.review_completed(key))
        attempt = ranked.attempt(key) if ranked is not None else None
        if not previously_complete and attempt and attempt["result"] in ("Loss", "Void", "Protected Defeat"):
            db.execute("INSERT OR IGNORE INTO evaluated_completion VALUES (?, ?)", (key, int(time.time())))
        progress.record_validation(key, True)
        if ranked is not None and not previously_complete:
            ranked.rewards.complete(progress, key, int(time.time()))
        if ranked is not None and (previously_complete or not attempt or attempt["result"] != "Win"):
            competencies = progress.manifest.get("competencies", {}).get(key, {}).get("required", ())
            revision = progress.activities[key].get("content_revision")
            if competencies and revision:
                db.execute("INSERT OR IGNORE INTO progress_verified_curriculum VALUES (?, ?, ?, ?)",
                           (key, revision, int(time.time()), json.dumps(competencies)))
        state = workspace(db)
        if state["exercise"] != key:
            return {}
        if state["finish"]:
            close_workspace(db, ranked, state)
        elif ranked is None:
            select_workspace(db, None)
        elif not previously_complete and key in progress.exercises and state["effective_auto_next"]:
            if target := progress.next_required():
                db.execute("""UPDATE workspace_session
                    SET advance = ?, advance_to = ?, advance_revision = ? WHERE slot = 1""",
                    (uuid.uuid4().hex, target, progress.manifest.get("catalog_revision")))
        current = workspace(db)
        return {"finish": state["finish"],
                "auto_next": not state["finish"] and (bool(current["advance"]) if ranked else state["auto_next"]),
                "workspace": current}

    def require_session(request):
        account(request)

    def ranked_for(request):
        return account(request).ranked

    def hardcore_terms(evaluation):
        if evaluation:
            try:
                return terms(evaluation, True)
            except ValueError:
                return None

    def active(request):
        current = account(request)
        if request.method == "POST" and maintenance():
            raise web.HTTPServiceUnavailable(text="Academy maintenance is in progress.")
        current.ensure_profile(int(time.time()))
        return current.progress()

    def authorized_exercise(request, progress, complete=None, *, starting=False):
        require_session(request)
        key = request.match_info["key"]
        exercise = progress.activities.get(key)
        if exercise is None:
            raise web.HTTPNotFound()
        if progress.locked(exercise, complete):
            raise web.HTTPForbidden()
        ranked = ranked_for(request)
        if not starting and ranked is not None and key in progress.exercises:
            complete = progress.completed() if complete is None else complete
            if key not in complete:
                attempt = ranked.attempt(key)
                if attempt is None:
                    raise web.HTTPForbidden(text="Start this exercise first.")
                work = ranked.work(key)
                if attempt["result"] is None and work and not work["ready"]:
                    raise web.HTTPConflict(text="The attempt is being prepared.")
        return exercise

    async def overview(request):
        progress = active(request)
        return overview_response(progress, account(request), summary=request.query.get("view") == "summary",
                                 learner=store.account(store.username(request.cookies.get(cookie)))["display_name"])

    def overview_response(progress, current, *, summary=False, learner=None):
        assessed = current.ranked is not None
        return web.json_response(progress.overview(summary=summary or assessed, hide_next_task=assessed,
                                                   include_academic_rank=not assessed) | {
            "assessments": assessed,
            "rapid_fire": assessed and published_bank() is not None,
            "workspace": workspace(progress.db),
        } | ({"learner_name": learner} if progress.career and learner else {})
          | ({"catalog": catalog_info() | {"revision": progress.manifest.get("catalog_revision")}} if catalog_info else {}))

    def lesson_view(progress, exercise, complete, attempt, work):
        if work:
            exercise = exercise | {"native_work": exercise["native_work"] / work["name"]}
        projected = progress.lesson(exercise, complete)
        if attempt and attempt["result"] is None and attempt["hardcore"]:
            for field in ("lessons", "pipeline"):
                projected["exercise"].pop(field, None)
            reference = projected["exercise"].get("reference")
            if reference:
                projected["exercise"]["reference"] = reference | {"examples": []}
            projected["unit"].pop("examples", None)
        return projected

    async def progression_guide(request):
        progress = active(request)
        require_ranked_access(request)
        evaluations = [progress.assessment(exercise) for exercise in progress.exercises.values()]
        early_limits = [evaluation["base_seconds"] for evaluation in evaluations
                        if evaluation["position"] <= 20 or evaluation.get("protected_intro")]
        return web.json_response({
            "subdivisions": [standing(threshold) | {"minimum": threshold} for threshold in THRESHOLDS],
            "scores": [
                {"difficulty": "Standard" if tier == "Normal" else tier, "hardcore": hardcore,
                 "win": win, "expiry": loss, "abandon": abandonment_loss(loss)}
                for (tier, hardcore), (win, loss) in SCORES.items()
            ],
            "hardcore_gain": HARDCORE_GAIN_TENTHS / 10,
            "decay_grace_days": DECAY_GRACE_DAYS,
            "decay_per_day": DECAY_PER_DAY,
            "early_minimum_seconds": min(early_limits, default=None),
        })

    async def lesson(request):
        progress = active(request)
        complete = progress.completed()
        exercise = authorized_exercise(request, progress, complete)
        current = ranked_for(request)
        attempt = current.attempt(exercise["id"]) if current is not None else None
        work = await prepare_exercise_work(progress, exercise, current) if "native_work" in exercise else None
        return web.json_response(lesson_view(progress, exercise, complete, attempt, work))

    def study_view(progress, exercise):
        command = progress.manifest.get("instructions", {}).get(exercise["id"], {}).get("command")
        if not command:
            raise web.HTTPNotFound()
        reference = progress.manifest["commands"][command]
        lessons = [{"title": lesson["title"], "lesson": lesson["lesson"],
                    "example": transferable_example(exercise, lesson["example"])}
                   for lesson in exercise.get("lessons", ())]
        return {"command": command, "theory": reference["theory"], "syntax": reference["syntax"],
                "examples": reference["examples"], "lessons": lessons}

    async def study(request):
        progress = active(request)
        exercise = authorized_exercise(request, progress, starting=True)
        projected = study_view(progress, exercise)
        ranked = ranked_for(request)
        attempt = ranked.attempt(exercise["id"]) if ranked else None
        if attempt and attempt["result"] is None and attempt["hardcore"]:
            projected.update(examples=[], lessons=[])
        return web.json_response(projected)

    async def next_study(request):
        progress = active(request)
        ranked = ranked_for(request)
        key = request.match_info["key"]
        attempt = ranked.attempt() if ranked else None
        if (not attempt or attempt["exercise"] != key
                or ranked.shield_choice() or not workspace(progress.db)["effective_auto_next"]):
            raise web.HTTPForbidden()
        if progress.career and request.query.get("revision") not in (None, progress.manifest["catalog_revision"]):
            raise web.HTTPConflict(text="The curriculum has changed.")
        target = progress.next_required(progress.completed() | {key})
        if target is None:
            raise web.HTTPNotFound()
        return web.json_response(study_view(progress, progress.exercises[target]) | {
            "activity": target, "catalog_revision": progress.manifest.get("catalog_revision"),
        })

    async def report(request):
        return web.json_response(active(request).report())

    async def enroll(request):
        progress = active(request)
        data = await request.post()
        require_session(request)
        try:
            progress.change_enrollment(data.get("release"))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        return overview_response(progress, account(request), summary=request.query.get("view") == "summary",
                                 learner=store.account(store.username(request.cookies.get(cookie)))["display_name"])

    def hints_seen(progress, key):
        return progress.db.execute("""
            SELECT COALESCE(MAX(value), 0) FROM course_events
            WHERE release = ? AND exercise = ? AND event = 'hint'
        """, (progress.release, key)).fetchone()[0]

    async def hints(request):
        progress = active(request)
        exercise = authorized_exercise(request, progress)
        key = exercise["id"]
        current = ranked_for(request)
        attempt = current.attempt(key) if current is not None else None
        if attempt and attempt["result"] is None and attempt["hardcore"]:
            raise web.HTTPForbidden(text="Hints are unavailable during Hardcore.")
        hints = progress.manifest.get("instructions", {}).get(key, {}).get("hints", exercise["hints"])
        seen = hints_seen(progress, key)
        if request.method == "POST" and seen < len(hints):
            seen += 1
            with progress.db:
                progress.event(key, "hint", seen)
                if attempt and attempt["result"] is None and time.time() < attempt["deadline"]:
                    progress.db.execute("UPDATE progress_attempt_observation SET hints = hints + 1 WHERE exercise = ?", (key,))
        return web.json_response({"hints": hints[:seen]})

    async def solution(request):
        active(request)
        raise web.HTTPForbidden(text="Reference commands are reserved for curriculum verification.")

    async def worker(action, key, arguments=None):
        if operation.locked():
            raise web.HTTPConflict(text="Another exercise operation is running.")
        async with operation:
            return await service(action, key, arguments)

    async def service(action, key, arguments=None):
        return await validator_request(socket_path, action, key, arguments)

    def replay_row(progress, key):
        return progress.db.execute("SELECT work, cleanup FROM course_replay WHERE release = ? AND exercise = ?",
                                   (progress.release, key)).fetchone()

    def queue_output(progress, key, work, identity):
        if identity is not None:
            progress.db.execute("""
                INSERT INTO course_replay (release, exercise, work, cleanup) VALUES (?, ?, ?, ?)
                ON CONFLICT (release, exercise) DO UPDATE SET cleanup = excluded.cleanup
            """, (progress.release, key, json.dumps(work) if work else None, json.dumps(identity)))

    async def finish_output(progress, key, row):
        work, identity = row
        result = await service("finish-output", key, {"work": json.loads(work) if work else None,
                                                       "identity": json.loads(identity)})
        if not result["success"]:
            raise web.HTTPServiceUnavailable(text="Academy could not restore the practice output. Try again shortly.")
        with progress.db:
            progress.db.execute("UPDATE course_replay SET cleanup = NULL WHERE release = ? AND exercise = ?",
                                (progress.release, key))
        return result.get("preserved", False)

    async def exercise_work(progress, exercise, ranked):
        """Resolve work while holding the operation lock for any filesystem changes."""
        key = exercise["id"]
        complete = key in progress.completed() or bool(progress.review_completed(key))
        row = replay_row(progress, key)
        if row:
            encoded, cleanup = row
            if cleanup:
                if not complete:
                    raise web.HTTPConflict(text="The evaluation is being finalized.")
                await finish_output(progress, key, row)
            work = json.loads(encoded) if encoded else None
            if work is None or work["inode"]:
                return work
        elif not complete and key not in progress.reviews:
            work = ranked.work(key) if ranked else None
            return work if work and work["ready"] else None
        else:
            # Reviews have no Ranked work pin. Use an account-specific folder
            # for them and preserve any submissions made with an older runtime.
            work = {"name": f"attempt-{uuid.uuid4().hex}", "device": 0, "inode": 0}
            with progress.db:
                progress.db.execute("INSERT INTO course_replay (release, exercise, work) VALUES (?, ?, ?)",
                                    (progress.release, key, json.dumps(work)))
        result = await service("prepare-practice", key, work)
        if not result["success"]:
            raise web.HTTPServiceUnavailable(text="The practice workspace could not be prepared.")
        work = result["work"]
        with progress.db:
            progress.db.execute("UPDATE course_replay SET work = ? WHERE release = ? AND exercise = ?",
                                (json.dumps(work), progress.release, key))
        return work

    async def prepare_exercise_work(progress, exercise, ranked):
        if operation.locked() or maintenance():
            raise web.HTTPConflict(text="Another exercise operation is running. Try again shortly.")
        async with operation:
            return await exercise_work(progress, exercise, ranked)

    async def unit_operation(request):
        progress = active(request)
        key = request.match_info["key"]
        unit = progress.unit_by_id.get(key)
        if unit is None:
            raise web.HTTPNotFound()
        action = request.match_info["operation"]
        if ranked_for(request) is not None or progress.career or progress.unit_locked(unit, progress.completed()):
            raise web.HTTPForbidden()
        if action == "visualize" and not unit.get("visualization"):
            raise web.HTTPNotFound()
        return web.json_response(await worker(action, key))

    async def guided_pipeline(request):
        progress = active(request)
        exercise = authorized_exercise(request, progress)
        key = exercise["id"]
        current = ranked_for(request)
        attempt = current.attempt(key) if current is not None else None
        if attempt and attempt["result"] is None and attempt["hardcore"]:
                raise web.HTTPForbidden()
        if key not in progress.scenarios:
            raise web.HTTPNotFound()
        if operation.locked():
            raise web.HTTPConflict(text="Another exercise operation is running.")
        async with operation:
            result = await service("guided-pipeline", key, request.match_info["variant"])
            if result.get("stages") and current is not None:
                with transaction(progress.db):
                    current.rewards.assistance(key, int(time.time()))
        return web.json_response(result)

    async def prepare_review(request):
        progress = active(request)
        exercise = authorized_exercise(request, progress)
        if exercise["id"] not in progress.reviews:
            raise web.HTTPNotFound()
        return web.json_response(await worker("prepare-review", exercise["id"]))

    def check_session(state, form):
        if "session" in form and form["session"] != str(state["session"]):
            raise web.HTTPConflict(text="This Workspace session has ended.")

    async def workspace_open(request):
        form = await request.post()
        progress = active(request)
        exercise = authorized_exercise(request, progress, starting=True)
        key = exercise["id"]
        ranked = ranked_for(request)
        db = progress.db
        state = workspace(db)
        check_session(state, form)
        if ranked is None and (key in progress.reviews or key in progress.completed()):
            return web.json_response(state)
        if ranked and (attempt := ranked.attempt()) and attempt["exercise"] != key:
            raise web.HTTPConflict(text="Resume the active exercise first.")
        advance = form.get("advance")
        if advance and (advance != state["advance"] or key != state["advance_to"]
                        or state["advance_revision"] != progress.manifest.get("catalog_revision")
                        or not state["effective_auto_next"]):
            raise web.HTTPConflict(text="Automatic advance was canceled.")
        if state["exited"] and state["exercise"] == key:
            return web.json_response(state)
        new_assessment = ranked and key in progress.exercises and key not in progress.completed() and not ranked.attempt(key)
        held = state["hardcore"] and not hardcore_terms(progress.assessment(exercise))
        if new_assessment and state["effective_auto_start"] and not held:
            await start_attempt(request, progress, ranked, exercise, state, state["hardcore"], automatic=True,
                                advance=advance)
        elif state["exercise"] != key or state["exited"] or advance:
            with db:
                select_workspace(db, key)
        return web.json_response(workspace(db))

    async def workspace_change(request):
        form = await request.post()
        progress = active(request)
        ranked = ranked_for(request)
        db = progress.db
        state = workspace(db)
        check_session(state, form)
        attempt = ranked.attempt() if ranked else None
        with db:
            for preference in ("auto_next", "auto_start"):
                if (value := form.get(preference)) in ("true", "false") and not state["hardcore"]:
                    db.execute(f"UPDATE workspace_session SET {preference} = ? WHERE slot = 1", (value == "true",))
            if (form.get("auto_next") == "false" and not state["hardcore"]) or form.get("pause_advance") == "true":
                db.execute("UPDATE workspace_session SET advance = NULL, advance_to = NULL, advance_revision = NULL WHERE slot = 1")
            if (hardcore := form.get("hardcore")) in ("true", "false"):
                if "exercise" in form and form["exercise"] != state["exercise"]:
                    raise web.HTTPConflict(text="The selected exercise has changed.")
                exercise = progress.exercises.get(state["exercise"])
                enabling = hardcore == "true"
                if (ranked is None or attempt or not exercise or progress.locked(exercise)
                        or enabling and not hardcore_terms(progress.assessment(exercise))):
                    raise web.HTTPConflict(text="Change Hardcore between eligible attempts.")
                db.execute("UPDATE workspace_session SET hardcore = ? WHERE slot = 1", (hardcore == "true",))
                if hardcore == "false" and not state["auto_next"]:
                    db.execute("UPDATE workspace_session SET advance = NULL, advance_to = NULL, advance_revision = NULL WHERE slot = 1")
            if form.get("finish") in ("true", "false"):
                if form.get("exercise") != state["exercise"]:
                    raise web.HTTPConflict(text="The selected exercise has changed.")
                if form["finish"] == "false" or attempt or ranked is None:
                    db.execute("UPDATE workspace_session SET finish = ? WHERE slot = 1", (form["finish"] == "true",))
                else:
                    close_workspace(db, ranked, state)
            if form.get("leave") == "true" and ranked is None and not operation.locked():
                db.execute("""UPDATE workspace_session SET exercise = NULL, finish = 0
                    WHERE slot = 1 AND exercise = ?""", (form.get("exercise"),))
        return web.json_response(workspace(db))

    async def validate_or_reset(request):
        progress = active(request)
        exercise = authorized_exercise(request, progress)
        ranked = ranked_for(request)
        key, action = exercise["id"], request.match_info["operation"]
        arguments = None
        command = action
        if action == "validate" and exercise.get("assessment"):
            arguments = (await request.post()).get("arguments")
            if not isinstance(arguments, str) or not arguments.isascii() or len(arguments) > 160:
                raise web.HTTPBadRequest(text="Enter up to 160 ASCII characters of grep options and pattern.")
            command = "assess"
        if operation.locked():
            raise web.HTTPConflict(text="Another exercise operation is running.")
        async with operation:
            require_session(request)
            authorized_exercise(request, progress)
            return web.json_response(await submit_output(request, progress, exercise, ranked, action, command, arguments))

    async def submit_output(request, progress, exercise, ranked, action, command, arguments):
        key = exercise["id"]
        replay = "native_work" in exercise and (key in progress.completed() or bool(progress.review_completed(key)))
        attempt = ranked.attempt(key) if ranked is not None else None
        if attempt and attempt["result"] is None:
            ranked.expire(int(time.time()))
            require_no_shield_choice(ranked, key)
            attempt = ranked.attempt(key)
            if attempt["result"] is None and ranked.pending_submission():
                raise web.HTTPConflict(text="An evaluation is already running.")
        work = await exercise_work(progress, exercise, ranked) if "native_work" in exercise else None
        work_command = f"work-{command}" if work else command
        work_arguments = {"work": work, "options": arguments} if work else arguments
        now = int(time.time())
        if attempt and attempt["result"] is None and not replay:
            if now >= attempt["deadline"]:
                ranked.expire(now)
                require_no_shield_choice(ranked, key)
                if ranked.attempt(key)["result"] is None:
                    raise web.HTTPConflict(text="An evaluation is already running.")
            elif action == "validate":
                return await submit_ranked(progress, key, ranked, attempt, work, command, arguments, now)
        result = await service(work_command, key, work_arguments)
        require_session(request)
        if action == "validate":
            identity = result.pop("artifact_identity", None)
            with progress.db:
                if result["success"]:
                    queue_output(progress, key, work, identity)
                    result.update(completion(progress, key, ranked))
                else:
                    progress.record_validation(key, False)
            if replay and result["success"]:
                result["message"] = "Practice verified."
            await finish_verified_output(progress, key, result)
        elif result["success"]:
            progress.record(key, "reset")
        return result

    def require_no_shield_choice(ranked, key):
        if (choice := ranked.shield_choice()) and choice["exercise"] == key:
            raise web.HTTPConflict(text="Resolve the Streak Shield decision before validating or resetting output.")

    async def submit_ranked(progress, key, ranked, attempt, work, command, arguments, now):
        ranked.apply_decay(now, authenticated_activity=True)
        try:
            token = ranked.begin_submission(attempt, now)
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from None
        result = await service("ranked-assess" if command == "assess" else "ranked-validate", key, {
            "revision": attempt["revision"], "options": arguments,
            "submission": token, "deadline": attempt["deadline"], "work": work,
        })
        captured = result.pop("captured_at", None)
        incident = result.pop("incident", None)
        identity = result.pop("artifact_identity", None)
        recorded = result["success"] and ranked.save_receipt(
            key, attempt["revision"], captured, on_save=lambda: queue_output(progress, key, work, identity))
        if recorded:
            finish = {}
            settled = ranked.recover_receipt(int(time.time()), lambda key: finish.update(completion(progress, key, ranked)))
            result.update(finish)
        elif incident:
            settled = ranked.settle(key, int(time.time()), "server fault", incident=incident)
            result["ranked_result"] = "Void" if settled else None
        else:
            settled = ranked.settle(key, int(time.time()), "checked")
        if ranked.shield_choice():
            if not result["success"] and (captured is None or captured < attempt["deadline"]):
                with progress.db:
                    progress.record_validation(key, False)
                    progress.db.execute("UPDATE progress_attempt_observation SET failed = failed + 1 WHERE exercise = ?", (key,))
            ranked.finish_submission(token)
            await forget_snapshot(token)
            return {"success": False, "message": "Resolve the Streak Shield decision, then validate your work."}
        if not settled or ranked.attempt(key)["result"] != "Win":
            with progress.db:
                if result["success"]:
                    queue_output(progress, key, work, identity)
                    result.update(completion(progress, key, ranked))
                else:
                    progress.record_validation(key, False)
                    if not incident and (captured is None or captured < attempt["deadline"]):
                        progress.db.execute("UPDATE progress_attempt_observation SET failed = failed + 1 WHERE exercise = ?", (key,))
        ranked.finish_submission(token)
        await forget_snapshot(token)
        await finish_verified_output(progress, key, result)
        return result

    async def finish_verified_output(progress, key, result):
        if result["success"] and (row := replay_row(progress, key)) and row[1]:
            try:
                preserved = await finish_output(progress, key, row)
            except web.HTTPServiceUnavailable:
                result["message"] += " Academy will retry restoring the practice output."
            else:
                if preserved:
                    result["message"] += " A newer file at the output path was kept."

    async def catalog(request):
        progress = active(request)
        return web.json_response(catalog_info() | {"revision": progress.manifest.get("catalog_revision")})

    def require_ranked_access(request):
        active(request)
        if ranked_for(request) is None:
            raise web.HTTPNotFound()

    async def ranked_status(request):
        require_ranked_access(request)
        progress = active(request)
        key = request.query.get("exercise")
        item = progress.activities.get(key)
        ranked = ranked_for(request)
        now = int(time.time())
        if not operation.locked():
            ranked.expire(now)
        state = workspace(progress.db)
        evaluation = progress.assessment(item) if item and not progress.locked(item) else None
        attempt = ranked.attempt(key) if evaluation else None
        work = ranked.work(key) if attempt else None
        hardcore = hardcore_terms(evaluation)
        pending_activity = evaluation and key not in progress.completed()
        standing_now = ranked.account()
        active_attempt = ranked.attempt()
        shield_choice = ranked.shield_choice()
        next_hardcore_win = None
        if standing_now and pending_activity and not shield_choice:
            if active_attempt and active_attempt["exercise"] == key and active_attempt["hardcore"]:
                next_hardcore_win = reward(active_attempt["win"], standing_now["streak"] + 1, active_attempt["version"],
                                           shields_used=standing_now["streak_shields_used"])
            elif not active_attempt and not attempt and hardcore:
                next_hardcore_win = reward(hardcore.win, standing_now["streak"] + 1, hardcore.version,
                                           shields_used=standing_now["streak_shields_used"])
        return web.json_response({"account": standing_now, "attempt": active_attempt,
                                  "selected": attempt, "outcome": ranked.outcome(key) if attempt else None,
                                  "shield_choice": shield_choice, "shields": ranked.rewards.inventory(),
                                  "next_hardcore_win": str(next_hardcore_win) if next_hardcore_win is not None else None,
                                  "pending_work": bool(work and not work["ready"] and attempt["result"] is None),
                                  "workspace": state, "hardcore_available": bool(hardcore),
                                  "protected_wait": bool(pending_activity and not attempt and state["hardcore"] and not hardcore),
                                  "hardcore_penalties": {"expiry": hardcore.loss, "abandon": abandonment_loss(
                                      hardcore.loss, hardcore.version)} if hardcore else None,
                                  "limit": (attempt["deadline"] - attempt["started"] if attempt else
                                            (hardcore if state["hardcore"] and hardcore else
                                             terms(evaluation, False)).seconds
                                            if pending_activity else None),
                                  "abandonment": (ranked.abandonment(key, now)
                                                  if attempt and (not work or work["ready"])
                                                  and not ranked.pending_submission() else None),
                                  "server_time": now})

    async def release_work(ranked, attempt):
        key = attempt["exercise"]
        work = ranked.work(key)
        if not work or work["ready"]:
            return
        result = {}
        if int(time.time()) < attempt["deadline"]:
            try:
                result = await validator_request(socket_path, "release-ranked", key,
                                                 {"revision": attempt["revision"], "work": work})
            except web.HTTPServiceUnavailable:
                # The worker may have published its private directory pin before losing the response.
                # The clock retries the same release without changing the committed deadline.
                return
        if result.get("success") and result["work"]["name"] == work["name"]:
            ranked.work_ready(key, result["work"])
        else:
            ranked.settle(key, int(time.time()), "server fault",
                          incident="The validator could not make the timed work directory available.")

    async def start_attempt(request, progress, ranked, exercise, state, hardcore, *, automatic=False, advance=None):
        key = exercise["id"]
        if "evaluation" not in exercise or key in progress.completed():
            raise web.HTTPForbidden()
        try:
            evaluation = progress.assessment(exercise)
            if state["hardcore"] and not hardcore_terms(evaluation):
                raise ValueError("Leave Hardcore before starting this protected activity.")
            scoring = terms(evaluation, hardcore)
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        if operation.locked() or maintenance():
            raise web.HTTPConflict(text="Another exercise operation is running.")
        db = progress.db
        async with operation:
            ranked.expire(int(time.time()))
            if ranked.attempt() or ranked.attempt(key):
                raise web.HTTPConflict(text="A scoreable attempt already exists.")
            revision = exercise["content_revision"]
            draft = {"name": f"attempt-{uuid.uuid4().hex}"}
            prepared = await validator_request(socket_path, "prepare-ranked", key, {"revision": revision, "work": draft})
            if not prepared.get("success"):
                raise web.HTTPServiceUnavailable(text="The pinned assessment could not be prepared.")
            work = prepared["work"]
            try:
                require_session(request)
                current = workspace(db)
                if (current["session"] != state["session"] or maintenance()
                        or (advance and (current["advance"] != advance or not current["effective_auto_next"]
                                         or current["advance_revision"] != progress.manifest.get("catalog_revision")))
                        or (automatic and (not request.transport or request.transport.is_closing()
                                           or not current["effective_auto_start"] or current["hardcore"] != hardcore))
                        or (not advance and current["exercise"] != state["exercise"])):
                    raise web.HTTPConflict(text="The pending start was canceled.")
                now = int(time.time())
                skills = progress.manifest.get("competencies", {}).get(key, {}).get("required", ())

                def attach_attempt():
                    db.execute("INSERT INTO progress_attempt_observation (exercise, initial_hints) VALUES (?, ?)",
                               (key, hints_seen(progress, key)))
                    select_workspace(db, key)
                    db.execute("UPDATE workspace_session SET hardcore = ? WHERE slot = 1", (hardcore,))

                ranked.start(exercise, now, hardcore, progress.unit_by_exercise[key]["title"], skills=skills,
                             session=state["session"], blocked=maintenance, record_session=True, work=work,
                             on_start=attach_attempt, scoring=scoring)
                ranked.apply_decay(now, authenticated_activity=True)
                await release_work(ranked, ranked.attempt(key))
            except (sqlite3.IntegrityError, ValueError) as error:
                raise web.HTTPConflict(text="The selected assessment could not be started.") from error

    async def ranked_start(request):
        form = await request.post()
        require_ranked_access(request)
        progress = active(request)
        ranked = ranked_for(request)
        exercise = authorized_exercise(request, progress, starting=True)
        state = workspace(progress.db)
        check_session(state, form)
        hardcore = form.get("hardcore", str(state["hardcore"]).lower()) == "true"
        await start_attempt(request, progress, ranked, exercise, state, hardcore)
        attempt = ranked.attempt(exercise["id"])
        work = ranked.work(exercise["id"])
        lesson = (lesson_view(progress, exercise, set(), attempt, work if work and work["ready"] else None)
                  if attempt["result"] is not None or work["ready"] else None)
        return web.json_response({"attempt": attempt, "lesson": lesson, "workspace": workspace(progress.db)})

    async def ranked_abandon(request):
        require_ranked_access(request)
        ranked = ranked_for(request)
        key = request.match_info["key"]
        if operation.locked() or ranked.pending_submission():
            raise web.HTTPConflict(text="Wait for the current exercise operation to finish.")
        if (attempt := ranked.attempt(key)) and attempt["result"] is None:
            if (work := ranked.work(key)) and not work["ready"]:
                raise web.HTTPConflict(text="The attempt is being prepared.")
        now = int(time.time())
        changed = ranked.settle(key, now, "abandoned")
        if changed:
            ranked.apply_decay(now, authenticated_activity=True)
        return web.json_response({"settled": changed, "shield_choice": ranked.shield_choice()})

    async def shield_decision(request):
        form = await request.post()
        require_ranked_access(request)
        attempt, decision, quote = form.get("attempt"), form.get("decision"), form.get("mmr")
        if (not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt) or
                decision not in ("protect", "defeat") or not isinstance(quote, str) or
                not re.fullmatch(r"[0-9]{1,24}", quote)):
            raise web.HTTPBadRequest(text="Invalid protection decision.")
        ranked = ranked_for(request)
        now = int(time.time())
        ranked.apply_decay(now)
        try:
            outcome = ranked.choose_shield(attempt, decision, quote, now)
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from None
        if outcome is None:
            raise web.HTTPNotFound()
        return web.json_response({"outcome": outcome, "shields": ranked.rewards.inventory()})

    async def reward_overview(request):
        require_ranked_access(request)
        progress = active(request)
        ranked = ranked_for(request)
        required = len(progress.exercises)
        overview = ranked.rewards.overview(int(time.time()), required,
                                           required_remaining=required - len(progress.completed()))
        if published_bank() is None:
            overview["sources"] = {key: title for key, title in overview["sources"].items() if key != "rapid_fire"}
        return web.json_response(overview | {"streak_bonus_policy": streak_bonus_policy(),
                                             "protection": ranked.account()})

    async def reward_awards(request):
        require_ranked_access(request)
        source, cursor = request.query.get("source"), request.query.get("after")
        if source not in SOURCES or (cursor is not None and not re.fullmatch(r"[0-9]{1,18}", cursor)):
            raise web.HTTPBadRequest(text="Invalid reward filter.")
        status = request.query.get("status", "pending")
        if status not in ("pending", "claimed"):
            raise web.HTTPBadRequest(text="Invalid reward status.")
        if source == "rapid_fire" and published_bank() is None:
            raise web.HTTPNotFound()
        return web.json_response(ranked_for(request).rewards.awards(
            source, int(cursor) if cursor is not None else None, claimed=status == "claimed"))

    async def reward_claim(request):
        form = await request.post()
        require_ranked_access(request)
        token, award = form.get("request"), form.get("award")
        if (not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", token) or
                (award is not None and (not isinstance(award, str) or not re.fullmatch(r"[0-9]{1,18}", award)))):
            raise web.HTTPBadRequest(text="Invalid reward claim.")
        ranked = ranked_for(request)
        try:
            with transaction(ranked.db):
                claimed = ranked.rewards.claim(token, int(award) if award is not None else None, int(time.time()))
                snapshot = ranked.rewards.status()
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from None
        return web.json_response(claimed | snapshot)

    def rapid_for(request):
        require_ranked_access(request)
        bank = published_bank()
        if bank is None:
            raise web.HTTPNotFound()
        return RapidFire(ranked_for(request), bank)

    def round_id(value, *, first=False):
        if (first and value == "") or isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value):
            return value
        raise web.HTTPBadRequest(text="Invalid Rapid Fire round.")

    async def rapid_status(request):
        rapid = rapid_for(request)
        identifier = request.query.get("round")
        try:
            return web.json_response(rapid.status(round_id(identifier) if identifier is not None else None))
        except LookupError as error:
            raise web.HTTPNotFound(text=str(error)) from None

    async def rapid_change(request):
        if request.content_length is None or request.content_length > 512:
            raise web.HTTPBadRequest(text="Invalid Rapid Fire request.")
        form = await request.post()
        rapid = rapid_for(request)
        action = request.match_info["action"]
        try:
            if action == "start":
                identifier = round_id(form.get("previous"), first=True)
                if operation.locked():
                    raise web.HTTPConflict(text="Wait for the current Workspace operation to finish.")
                async with operation:
                    rapid = rapid_for(request)
                    return web.json_response(rapid.start(identifier))
            identifier = round_id(form.get("round"))
            if action == "submit":
                return web.json_response(rapid.update(identifier))
            index, version, choice = form.get("question"), form.get("version"), form.get("choice")
            if (not isinstance(index, str) or index not in ("0", "1", "2", "3", "4")
                    or not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,9}", version)):
                raise web.HTTPBadRequest(text="Invalid Rapid Fire answer.")
            selection = None if choice == "" else round_id(choice)
            return web.json_response(rapid.update(identifier, answer=(int(index), selection, int(version))))
        except LookupError as error:
            raise web.HTTPNotFound(text=str(error)) from None
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from None

    async def ranked_history(request):
        require_ranked_access(request)
        cursor = request.query.get("before")
        if cursor is not None and (not cursor.isascii() or not cursor.isdecimal() or len(cursor) > 18):
            raise web.HTTPBadRequest()
        ranked = ranked_for(request)
        username = store.username(request.cookies.get(cookie))
        rows = ranked.history(int(cursor) if cursor is not None else None)
        return web.json_response({"history": [row | {"user": username} for row in rows]})

    async def ranked_analytics(request):
        require_ranked_access(request)
        ranked = ranked_for(request)
        section = request.query.get("section", "overview")
        if section not in ("overview", "evolution", "competencies", "sessions", "activities"):
            raise web.HTTPBadRequest()
        try:
            offset = int(request.query.get("offset", "0"))
            days = int(request.query.get("days", "30"))
            session = int(request.query.get("session", "0"))
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not (0 <= offset <= 2**31 - 1 and days in (0, 30, 90, 365) and 0 <= session < 2**63):
            raise web.HTTPBadRequest()
        progress = active(request)
        reviews = {}
        if section == "overview":
            complete = progress.completed()
            for review in progress.reviews.values():
                if not progress.locked(review, complete):
                    for skill in progress.manifest.get("competencies", {}).get(review["id"], {}).get("required", ()):
                        reviews.setdefault(skill, []).append(review["title"])
        return web.json_response(ranked.analytics(section, int(time.time()), offset, days, session, reviews))

    async def academic_progress(request):
        progress = active(request)
        ranked = ranked_for(request)
        if ranked is None:
            raise web.HTTPNotFound()
        query = request.query
        days = query.get("days", "0")
        page = query.get("page", "1")
        section = query.get("section", "overview")
        search = query.get("q", "").strip()
        result = query.get("result", "")
        sort = query.get("sort", "desc")
        if (days not in ("0", "30", "90", "365") or len(page) > 7 or not page.isascii()
                or not page.isdecimal() or int(page) < 1 or len(search) > 160
                or result not in ("", *ProgressReport.RESULTS) or sort not in ("asc", "desc")
                or section not in ("overview", "history", "time", "mastery", "review", "report")):
            raise web.HTTPBadRequest(text="Invalid progress filters.")
        report = ProgressReport(progress, ranked.account(), int(time.time()), int(days))
        if request.match_info.get("format") == "csv":
            return web.Response(text=report.csv(), content_type="text/csv", charset="utf-8",
                                headers={"Content-Disposition": 'attachment; filename="academy-learning-report.csv"'})
        if section == "history":
            return web.json_response(report.history(int(page), search, result, sort))
        data = report.section(section, query.get("group", "area"), query.get("key"))
        if section == "report":
            data["learner"] = store.username(request.cookies.get(cookie))
        return web.json_response(data)

    async def forget_snapshot(token):
        try:
            await service("forget-ranked", token)
        except web.HTTPServiceUnavailable:
            app.logger.warning("Could not remove a consumed evaluation snapshot")

    async def recover_submission(ranked, current, now):
        pending = ranked.pending_submission()
        if not pending:
            return
        token, key, revision, started = pending
        attempt = ranked.attempt(key)
        if attempt["result"] is not None:
            if attempt["result"] != "Win":
                with current.db:
                    current.db.execute("UPDATE progress_attempt_observation SET checks_complete = 0 WHERE exercise = ?", (key,))
            ranked.finish_submission(token)
            await forget_snapshot(token)
            return
        if now < started + 8:
            return
        recovered = await service("recover-ranked", token)
        if recovered.get("found") and recovered.get("incident"):
            ranked.settle(key, now, "server fault", incident=recovered["incident"])
        elif recovered.get("found") and recovered["revision"] == revision and recovered["success"]:
            ranked.save_receipt(key, revision, recovered["captured_at"], on_save=lambda: queue_output(
                current, key, ranked.work(key), recovered.get("artifact_identity")))
            ranked.recover_receipt(now, lambda exercise: completion(current, exercise, ranked))
        if ranked.attempt(key)["result"] != "Win":
            with current.db:
                current.db.execute("UPDATE progress_attempt_observation SET checks_complete = 0 WHERE exercise = ?", (key,))
        ranked.finish_submission(token)
        await forget_snapshot(token)

    if any(current.ranked is not None for current in accounts.values()):
        async def ranked_clock(app):
            async def run():
                retry_at = {}
                while True:
                    if not operation.locked():
                        now = int(time.time())
                        for profile, current in accounts.items():
                            state = current.ranked
                            if state is None or time.monotonic() < retry_at.get(profile, 0):
                                continue
                            try:
                                target = current.progress()
                                if (attempt := state.attempt()) and (work := state.work(attempt["exercise"])) and not work["ready"]:
                                    async with operation:
                                        await release_work(state, attempt)
                                async with operation:
                                    state.recover_receipt(now, lambda key: completion(target, key, state))
                                    try:
                                        await recover_submission(state, target, now)
                                        pending = target.db.execute("""
                                            SELECT exercise, work, cleanup FROM course_replay
                                            WHERE release = ? AND cleanup IS NOT NULL ORDER BY exercise LIMIT 1
                                        """, (target.release,)).fetchone()
                                        if pending:
                                            key, work, identity = pending
                                            await finish_output(target, key, (work, identity))
                                    except web.HTTPServiceUnavailable:
                                        pass
                                    state.expire(now)
                                    state.apply_decay(now)
                            except Exception:
                                retry_at[profile] = time.monotonic() + 5
                                app.logger.exception("Ranked background settlement failed; retrying")
                    await asyncio.sleep(1)

            task = asyncio.create_task(run())
            yield
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        app.cleanup_ctx.append(ranked_clock)
        if bank := published_bank():
            async def rapid_clock(application):
                async def run():
                    retry_at = {}
                    while True:
                        for profile, current in accounts.items():
                            if current.ranked is not None and time.monotonic() >= retry_at.get(profile, 0):
                                try:
                                    RapidFire(current.ranked, bank).expire()
                                except Exception:
                                    retry_at[profile] = time.monotonic() + 5
                                    application.logger.exception("Rapid Fire settlement failed; retrying")
                        await asyncio.sleep(0.5)

                clock = asyncio.create_task(run())
                yield
                clock.cancel()
                await asyncio.gather(clock, return_exceptions=True)

            app.cleanup_ctx.append(rapid_clock)
        app.add_routes([web.get("/course/ranked", ranked_status), web.get("/course/ranked/guide", progression_guide),
                        web.get("/course/ranked/history", ranked_history),
                        web.get("/course/ranked/analytics", ranked_analytics),
                        web.get("/course/rewards", reward_overview),
                        web.get("/course/rapid-fire", rapid_status),
                        web.post("/course/rapid-fire/{action:start|answer|submit}", rapid_change),
                        web.get("/course/rewards/pending", reward_awards),
                        web.post("/course/rewards/claim", reward_claim),
                        web.post("/course/ranked/shield", shield_decision),
                        web.post("/course/ranked/{key}/start", ranked_start),
                        web.post("/course/ranked/{key}/abandon", ranked_abandon)])
    else:
        app.router.add_post("/course/enrollment", enroll)

    if catalog_info:
        app.router.add_get("/course/catalog", catalog)

    app.add_routes([
        web.get("/course", overview), web.get("/course/progress", report),
        web.get("/course/progress/academic", academic_progress),
        web.get(r"/course/progress/academic/{format:csv}", academic_progress),
        web.get("/course/{key}/lesson", lesson),
        web.get("/course/{key}/study", study),
        web.get("/course/{key}/next-study", next_study),
        web.post("/course/workspace", workspace_change),
        web.post("/course/{key}/workspace", workspace_open),
        web.post("/course/{key}/prepare-review", prepare_review),
        web.post(r"/course/unit/{key}/{operation:prepare|visualize}", unit_operation),
        web.get("/course/{key}/hint", hints), web.post("/course/{key}/hint", hints),
        web.get("/course/{key}/solution", solution),
        web.post(r"/course/{key}/pipeline/{variant:observed|corrected}", guided_pipeline),
        web.post(r"/course/{key}/{operation:validate|reset}", validate_or_reset),
    ])
