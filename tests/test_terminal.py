import asyncio
import base64
import hashlib
import json
import os
import re
import shlex
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from uuid import uuid4

from aiohttp import ClientConnectionError, ClientSession, CookieJar, TCPConnector, WSServerHandshakeError, web

from academy.auth import Sessions, generate
from academy.web import COOKIE, HTTP_COOKIE, CourseAccount, create_app
from academy.course import LAB_PATH, Progress, install_fixtures, read_manifest
from academy.distribution import join_packages
from academy.native_course import read_course
from academy.migrations import migrate
from academy.validator import execute
from academy.ranking import rank
from academy.ranked_state import RankedState, initialize, transaction
from career_fixture import BACKFILL, with_protected_backfill

BROKER = """
import os, socket, sys
from academy.broker import run
run(socket.socket(fileno=int(sys.argv[1])), sys.argv[2], os.getuid())
"""


async def reveal_auto(page):
    auto = page.locator("#workspace-auto")
    if await auto.get_attribute("open") is None:
        await auto.locator("summary").click()


class TerminalTest(unittest.IsolatedAsyncioTestCase):
    def configure_app(self, app, accounts, operation):
        pass

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.enterContext(patch("academy.course_web.MAINTENANCE", root / "maintenance"))
        home = root / "home"
        home.mkdir()
        path = root / "pty.sock"
        self.processes = []

        def accept():
            sock, _ = listener.accept()
            with sock:
                proc = subprocess.Popen(
                    [sys.executable, "-B", "-c", BROKER, str(sock.fileno()), str(home)],
                    pass_fds=[sock.fileno()],
                )
                self.processes.append(proc)

        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(path))
        listener.listen()
        listener.setblocking(False)
        loop = asyncio.get_running_loop()
        loop.add_reader(listener.fileno(), accept)
        self.addCleanup(loop.remove_reader, listener.fileno())

        def reap():
            for proc in self.processes:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        self.addCleanup(reap)
        key, cert = root / "key.pem", root / "cert.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
             "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
             "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True,
        )
        self.certificate = cert
        self.certificate_key = key
        self.work_root = root
        self.broker_path = path
        self.client_tls = ssl.create_default_context(cafile=str(cert))
        http = socket.socket()
        self.addCleanup(http.close)
        http.bind(("127.0.0.1", 0))
        self.backend = f"http://127.0.0.1:{http.getsockname()[1]}"
        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            https_port = port_probe.getsockname()[1]
        self.base = f"https://127.0.0.1:{https_port}"
        self.origin = {"Origin": self.base}
        verifier = root / "verifier"
        admin_verifier = root / "second-test-verifier"
        fresh = self._testMethodName == "test_ranked_first_run_account"
        self.password = generate(verifier, setup=fresh)
        self.admin_password = generate(admin_verifier)
        database = root / "academy.sqlite"
        migrate(database)
        self.store = Sessions(database, verifier, extra_verifiers=None if fresh else {"admin": admin_verifier})
        ranked_test = self._testMethodName.startswith("test_ranked_") and self._testMethodName != (
            "test_ranked_release_switch_requires_auth_origin_and_valid_target")
        native = ranked_test or self._testMethodName == "test_in_browser"
        preview = os.environ.get("ACADEMY_PEDAGOGY_PREVIEW")
        self.manifest = (
            read_course(Path("course/v7/manifest.json"), prefix=root,
                        pedagogy_path=Path(preview) if preview else None) if native
            else read_manifest(Path("course/v4/manifest.json"))
        )
        if self._testMethodName in ("test_ranked_enterprise_curriculum_browser", "test_ranked_protected_backfill",
                                    "test_ranked_shields_and_rewards_browser", "test_ranked_shield_forecast_matches_settlement",
                                    "test_ranked_shields_preserve_attempt_and_require_academic_validation"):
            catalog = json.loads(subprocess.check_output([sys.executable, "-B", "deploy/catalog-build.py"]))
            if self._testMethodName == "test_ranked_protected_backfill":
                catalog = with_protected_backfill(catalog)
            self.manifest = join_packages([catalog], root)
        self.progress = Progress(self.store.db, self.manifest)
        self.lab = root / "course"
        self.lab.mkdir()
        snapshots = root / "snapshots"
        snapshots.mkdir()
        (self.lab / ".quarantine").mkdir()
        for exercise in self.progress.activities.values():
            if native:
                exercise["native_work"].mkdir(parents=True)
                for bundle in exercise["native_inputs"]:
                    bundle["path"].mkdir(parents=True)
                    install_fixtures(bundle["path"], {"fixtures": bundle["files"], "links": bundle["links"]})
                continue
            work = self.lab / exercise["id"] / "work"
            work.mkdir(parents=True)
            inputs = work.parent / "input"
            inputs.mkdir()
            install_fixtures(inputs, exercise)

        self.preparation_target = None
        self.preparation_entered = asyncio.Event()
        self.resume_preparation = asyncio.Event()
        drop_capture_response = self._testMethodName in ("test_ranked_recovers_validator_transport_loss",
                                                         "test_ranked_shield_recovers_in_time_win")
        drop_release_response = self._testMethodName == "test_ranked_workspace_recovers_start_transport"
        skip_cleanup = self._testMethodName == "test_ranked_retries_interrupted_output_cleanup"

        async def validator(reader, writer):
            nonlocal drop_capture_response, drop_release_response, skip_cleanup
            try:
                fields = (await reader.readline()).decode().strip().split(maxsplit=2)
                action, key = fields[:2]
                arguments = json.loads(fields[2]) if len(fields) == 3 else ""
                if action == "prepare-ranked" and key == self.preparation_target:
                    self.preparation_entered.set()
                    await self.resume_preparation.wait()
                if skip_cleanup and action == "finish-output":
                    skip_cleanup = False
                    return
                result = execute(self.lab, self.manifest, action, key, arguments, storage=snapshots)
                if drop_release_response and action == "release-ranked" and result["success"]:
                    drop_release_response = False
                    return
                if drop_capture_response and action == "ranked-validate" and result["success"]:
                    drop_capture_response = False
                    return
                writer.write(json.dumps(result).encode() + b"\n")
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        validator_path = root / "validator.sock"
        validator_server = await asyncio.start_unix_server(validator, path=validator_path)
        async def stop_validator():
            validator_server.close()
            await validator_server.wait_closed()

        self.addAsyncCleanup(stop_validator)
        if ranked_test:
            initialize(self.store.db)
        ranked = RankedState(self.store.db) if ranked_test else None
        admin_database = root / "admin.sqlite"
        migrate(admin_database)
        admin_db = sqlite3.connect(admin_database)
        self.addCleanup(admin_db.close)
        self.admin_progress = Progress(admin_db, self.manifest)
        initialize(admin_db)
        self.admin_ranked = RankedState(admin_db) if ranked_test else None
        operation = asyncio.Lock()
        accounts = {"learner": CourseAccount(lambda: self.progress, ranked),
                    "admin": CourseAccount(lambda: self.admin_progress, self.admin_ranked)}
        app = create_app(self.base, self.store, path, "127.0.0.2", (self.progress, validator_path),
                         accounts=accounts, operation=operation)
        self.configure_app(app, accounts, operation)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.SockSite(runner, http).start()
        (root / "nginx.conf").write_text(f"""
daemon off;
pid nginx.pid;
error_log stderr;
events {{}}
http {{
    map $http_x_forwarded_proto $x_forwarded_proto {{
        http http;
        https https;
        default $scheme;
    }}
    access_log off;
    client_body_temp_path body;
    proxy_temp_path proxy;
    fastcgi_temp_path fastcgi;
    uwsgi_temp_path uwsgi;
    scgi_temp_path scgi;
    server {{
        listen 127.0.0.1:{https_port} ssl;
        ssl_certificate {cert};
        ssl_certificate_key {key};
        set $x_forwarded_proto $scheme;
        location / {{
            proxy_bind 127.0.0.2;
            proxy_pass {self.backend};
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            proxy_set_header X-Forwarded-Proto $x_forwarded_proto;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection $http_connection;
        }}
    }}
}}
""")
        nginx = subprocess.Popen(
            [os.environ.get("ACADEMY_TEST_NGINX", "nginx"), "-p", str(root), "-c", "nginx.conf"],
        )
        def stop_proxy():
            if nginx.poll() is None:
                nginx.terminate()
            nginx.wait(timeout=5)

        self.addCleanup(stop_proxy)
        self.client = ClientSession(cookie_jar=CookieJar(unsafe=True))
        self.addAsyncCleanup(self.client.close)
        async with asyncio.timeout(4):
            while True:
                try:
                    async with self.client.get(self.base, ssl=self.client_tls) as response:
                        self.assertEqual(response.status, 200)
                    break
                except ClientConnectionError:
                    if nginx.poll() is not None:
                        self.fail("The test proxy failed to start.")
                    await asyncio.sleep(0.05)

    async def test_direct_https(self):
        root = self.work_root
        verifier = root / "direct-verifier"
        password = generate(verifier)
        http = socket.socket()
        self.addCleanup(http.close)
        http.bind(("127.0.0.1", 0))
        direct = f"https://127.0.0.1:{http.getsockname()[1]}"
        store = Sessions(root / "direct.sqlite", verifier)
        runner = web.AppRunner(create_app(direct, store, self.broker_path))
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.certificate, self.certificate_key)
        await web.SockSite(runner, http, ssl_context=tls).start()
        async with self.client.post(direct + "/login", headers={"Origin": "https://other.invalid"},
                                    data={"password": password}, ssl=self.client_tls) as result:
            self.assertEqual(result.status, 403)
        async with self.client.post(direct + "/login", headers={
            "Origin": direct, "X-Forwarded-Proto": "http",
        }, data={"password": password}, ssl=self.client_tls, allow_redirects=False) as result:
            self.assertEqual(result.status, 303)
            self.assertTrue(result.cookies[COOKIE]["secure"])
        async with self.client.ws_connect(direct + "/terminal", headers={"Origin": direct},
                                          ssl=self.client_tls) as ws:
            await ws.send_bytes(b"\x00printf '%s\\n' direct-mode\r")
            await self.output_until(ws, b"\rdirect-mode\r\n")

    async def test_direct_http_boundary(self):
        verifier = self.work_root / "http-verifier"
        password = generate(verifier)
        with socket.socket() as listener:
            listener.bind(("0.0.0.0", 0))
            origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            store = Sessions(self.work_root / "http.sqlite", verifier)
            runner = web.AppRunner(create_app(None, store, self.broker_path))
            await runner.setup()
            self.addAsyncCleanup(runner.cleanup)
            await web.SockSite(runner, listener.dup()).start()

        async with self.client.get(origin, headers={"Host": "untrusted.example"}) as result:
            self.assertEqual(result.status, 403)
        for path in ("/login", "/logout", "/setup"):
            async with self.client.post(origin + path, headers={"Origin": "http://untrusted.example"}) as result:
                self.assertEqual(result.status, 403)
        connector = TCPConnector(local_addr=("127.0.0.2", 0))
        async with ClientSession(connector=connector, cookie_jar=CookieJar(unsafe=True)) as client:
            async with client.post(origin + "/login", headers={"Origin": origin, "X-Forwarded-Proto": "https"},
                                   data={"password": password}, allow_redirects=False) as result:
                self.assertEqual(result.status, 303)
                self.assertNotIn("Strict-Transport-Security", result.headers)
                self.assertNotIn(COOKIE, result.cookies)
                self.assertFalse(result.cookies[HTTP_COOKIE]["secure"])
                self.assertTrue(result.cookies[HTTP_COOKIE]["httponly"])
                self.assertEqual(result.cookies[HTTP_COOKIE]["samesite"], "Strict")
                self.assertFalse(result.cookies[HTTP_COOKIE]["domain"])
            with self.assertRaises(WSServerHandshakeError) as error:
                await client.ws_connect(origin + "/terminal", headers={"Origin": "http://untrusted.example"})
            self.assertEqual(error.exception.status, 403)
            async with client.ws_connect(origin + "/terminal", headers={"Origin": origin}) as ws:
                await ws.send_bytes(b"\x00printf '%s\\n' direct-http\r")
                await self.output_until(ws, b"\rdirect-http\r\n")

    async def test_proxy_boundary(self):
        headers = {
            "Host": self.base.removeprefix("https://"),
            "X-Forwarded-Proto": "https",
            "X-Forwarded-For": "127.0.0.2",
        }
        async with self.client.get(self.backend, headers=headers) as response:
            self.assertEqual(response.status, 403)
        connector = TCPConnector(local_addr=("127.0.0.2", 0))
        async with ClientSession(connector=connector) as trusted:
            for scheme in ("http", "https, http"):
                async with trusted.get(self.backend, headers={
                    **headers, "X-Forwarded-Proto": scheme,
                }) as response:
                    self.assertEqual(response.status, 403)
            async with trusted.get(self.backend, headers=[
                ("Host", headers["Host"]), ("X-Forwarded-Proto", "https"),
                ("X-Forwarded-Proto", "https"),
            ]) as response:
                self.assertEqual(response.status, 403)
            async with trusted.get(self.backend, headers={
                **headers, "Host": "other.invalid", "X-Forwarded-Host": headers["Host"],
            }) as response:
                self.assertEqual(response.status, 403)
        async with self.client.get(self.base, headers={
            "X-Forwarded-Proto": "http", "X-Forwarded-Host": "other.invalid",
        }, ssl=self.client_tls) as response:
            self.assertEqual(response.status, 200)

    async def login(self, data=None, expected=303):
        async with self.client.post(self.base + "/login", headers=self.origin,
                                    data=data or {"password": self.password}, ssl=self.client_tls,
                                    allow_redirects=False) as result:
            self.assertEqual(result.status, expected)
            if expected != 303:
                return
            cookie = result.cookies[COOKIE]
            self.assertTrue(cookie["secure"])
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Strict")
            self.assertEqual(cookie["path"], "/")
            return cookie

    async def connect(self):
        async with asyncio.timeout(3):
            while True:
                try:
                    return await self.client.ws_connect(
                        self.base + "/terminal", headers=self.origin, ssl=self.client_tls,
                    )
                except WSServerHandshakeError as error:
                    if error.status not in (409, 503):
                        raise
                    await asyncio.sleep(0.05)

    async def output_until(self, ws, expected):
        output = b""
        try:
            async with asyncio.timeout(5):
                while expected not in output:
                    output += await ws.receive_bytes()
                    self.assertLess(len(output), 65536)
        except TimeoutError:
            self.fail(f"Expected {expected!r} in PTY output {output!r}")
        return output

    async def assert_handshake(self, status, origin):
        with self.assertRaises(WSServerHandshakeError) as context:
            await self.client.ws_connect(
                self.base + "/terminal", headers={"Origin": origin}, ssl=self.client_tls,
            )
        self.assertEqual(context.exception.status, status)

    async def test_origin_password_and_assets(self):
        await self.assert_handshake(401, self.base)
        async with self.client.post(self.base + "/login", headers={"Origin": "https://other.invalid"},
                                    data={"password": self.password}, ssl=self.client_tls) as response:
            self.assertEqual(response.status, 403)
        async with self.client.post(self.base + "/login", headers=self.origin,
                                    data={"password": "wrong"}, ssl=self.client_tls) as response:
            self.assertEqual(response.status, 401)
        await asyncio.sleep(1)
        await self.login()
        await self.assert_handshake(403, "https://other.invalid")
        async with self.client.get(self.base, ssl=self.client_tls) as response:
            self.assertIn('id="terminal"', await response.text())
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        async with self.client.get(self.base + "/assets/xterm.js", ssl=self.client_tls) as response:
            self.assertEqual(response.status, 200)
            self.assertGreater(len(await response.read()), 10000)

    async def test_bash_resize_signals_reconnect_and_logout(self):
        await self.login()
        async with await self.connect() as ws:
            await self.assert_handshake(409, self.base)
            await ws.send_bytes(struct.pack("!BHH", 1, 29, 93))
            await ws.send_bytes(b"\x00test -t 0 && test -t 1 && stty size && printf '%s\\n' alpha beta | grep beta > work.txt\r")
            await self.output_until(ws, b"\r29 93\r\n")
            await ws.send_bytes(b"\x00sleep 90\r")
            await self.output_until(ws, b"sleep 90\r\n")
            await asyncio.sleep(0.15)
            await ws.send_bytes(b"\x00\x03")
            await ws.send_bytes(b"\x00printf '__SIG_%s__\\n' OK\r")
            await self.output_until(ws, b"\r__SIG_OK__\r\n")
        async with await self.connect() as ws:
            await ws.send_bytes(b"\x00cat work.txt\r")
            await self.output_until(ws, b"\rbeta\r\n")
            async with self.client.post(self.base + "/logout", headers=self.origin,
                                        ssl=self.client_tls, allow_redirects=False) as response:
                self.assertEqual(response.status, 303)
            async with asyncio.timeout(4):
                async for _ in ws:
                    pass
        await self.assert_handshake(401, self.base)

    async def test_ranked_route_integration(self):
        async def call(path, status=200, method="GET", data=None):
            async with self.client.request(method, self.base + path, ssl=self.client_tls,
                                           headers=self.origin, data=data) as response:
                self.assertEqual(response.status, status, await response.text())
                return await response.json() if status == 200 else None

        await call("/course/ranked", 401)
        await self.login()
        profile = await call("/course/ranked")
        self.assertEqual((profile["account"]["mmr"], profile["account"]["rank"]["subdivision"]), ("0", "I"))
        self.assertIsNone(profile["attempt"])
        self.assertEqual((await call("/course/ranked/history"))["history"], [])
        self.assertEqual((await call("/course/ranked/analytics"))["overview"]["assessments"], 0)
        await call("/course/ranked/activate", 404, "POST", {"confirm": "ranked-v1"})
        await call("/course/enrollment", 404, "POST", {"release": "foundation-v7"})
        summary = await call("/course")
        self.assertTrue(summary["assessments"])
        self.assertNotIn("ranked_active", summary)
        self.assertNotIn("rank", summary)
        self.assertIsNone(summary["next_task"])
        self.assertFalse(summary["workspace"]["auto_next"])
        self.assertFalse(summary["workspace"]["auto_start"])
        preferences = await call("/course/workspace", method="POST", data={"auto_start": "true"})
        self.assertTrue(preferences["auto_start"])
        self.assertFalse(preferences["auto_next"])
        await call("/course/site-record/lesson", 403)
        self.assertEqual(set(await call("/course/site-record/study")), {"command", "theory", "syntax", "examples", "lessons"})
        await call("/course/site-record/validate", 403, "POST")
        await call("/course/site-record/reset", 403, "POST")
        await call("/course/site-record/hint", 403)
        await call("/course/site-record/solution", 403)
        await call("/course/unit/shell-terminal/prepare", 403, "POST")
        await call("/course/field-empty/study", 403)
        await call("/course/ranked/site-record/start", 400, "POST", {"hardcore": "true"})
        started = await call("/course/ranked/site-record/start", method="POST")
        self.assertEqual(started["attempt"]["deadline"] - started["attempt"]["started"], 300)
        preferences = await call("/course/workspace", method="POST",
                                 data={"auto_next": "true", "finish": "true", "exercise": "site-record"})
        self.assertTrue(preferences["auto_start"])
        self.assertEqual((await call("/course/ranked"))["attempt"], started["attempt"])
        await call("/course/ranked/site-record/start", 409, "POST")
        lesson = (await call("/course/site-record/lesson"))["exercise"]
        self.assertTrue(lesson["brief"])
        exercise = self.progress.exercises["site-record"]
        Path(lesson["path"]).write_text(exercise["expected"])
        validation = await call("/course/site-record/validate", method="POST")
        self.assertTrue(validation["success"])
        self.assertFalse(Path(lesson["path"]).exists())
        self.assertTrue(validation["finish"])
        self.assertFalse(validation["auto_next"])
        self.assertIn("site-record", self.progress.completed())
        result = (await call("/course/ranked/history"))["history"][0]
        self.assertEqual((result["result"], result["effective"]), ("Win", "200"))
        report = await call("/course/ranked/analytics")
        self.assertEqual((report["overview"]["assessments"], report["overview"]["wins"]), (1, 1))
        self.assertIsNone(report["consistency"])
        sessions = await call("/course/ranked/analytics?section=sessions")
        session = sessions["rows"][0]
        self.assertEqual((session["initial_mmr"], session["final_mmr"], session["completed"]), ("0", "200", 1))
        self.assertIsNotNone(session["elapsed"])
        evolution = await call("/course/ranked/analytics?section=evolution")
        self.assertEqual((evolution["peak"], evolution["rows"][0]["after"]), ("200", "200"))
        await call("/course/ranked/analytics?offset=-1", 400)
        preferences = (await call("/course"))["workspace"]
        self.assertTrue(preferences["auto_start"])
        self.assertTrue(preferences["auto_next"])
        await call("/course/site-record/workspace", method="POST", data={})
        for _ in range(2):
            replay = (await call("/course/site-record/lesson"))["exercise"]
            self.assertEqual(replay["path"], lesson["path"])
            output = Path(replay["path"])
            subprocess.run(["/bin/bash", "-C", "-c", 'cat -- "$1" > "$2"', "bash",
                            str(exercise["native_input"] / ".site-record"), str(output)], check=True)
            output.chmod(0o440)
            validation = await call("/course/site-record/validate", method="POST")
            self.assertEqual(validation["message"], "Practice verified.")
            self.assertFalse(validation["auto_next"])
            self.assertFalse(output.exists())
        self.assertEqual((await call("/course/ranked/history"))["history"], [result])
        self.assertEqual((await call("/course/ranked"))["account"]["mmr"], "200")
        self.assertEqual(self.progress.completed(), {"site-record"})
        self.assertEqual(self.progress.db.execute("SELECT count(*) FROM evaluated_completion").fetchone(), (0,))

    async def test_ranked_replays_legacy_completion_and_optional_review(self):
        await self.login()
        key = "site-record"
        exercise = self.progress.exercises[key]
        original = exercise["native_work"] / exercise["artifact"]
        original.write_text("historical work")
        self.progress.validate(key, True)
        self.assertEqual((await self.workspace_api("/ranked"))["account"]["mmr"], "0")
        output = Path((await self.workspace_api(f"/{key}/lesson"))["exercise"]["path"])
        self.assertNotEqual(output, original)
        self.assertFalse(output.exists())
        await self.workspace_api(f"/{key}/solution", expected=403)
        review = "review-list-hidden"
        self.assertEqual(self.progress.reviews[review]["parent"], key)
        previous_review = self.progress.reviews[review]["native_work"] / self.progress.reviews[review]["artifact"]
        previous_review.write_text("Earlier review draft")
        await self.workspace_api(f"/{review}/prepare-review", {})
        review_output = Path((await self.workspace_api(f"/{review}/lesson"))["exercise"]["path"])
        self.assertNotEqual(review_output, previous_review)
        for activity, path in ((key, output), (review, review_output), (review, review_output)):
            path.write_text(self.progress.activities[activity]["expected"])
            checked = await self.workspace_api(f"/{activity}/validate", {})
            self.assertTrue(checked["success"])
            self.assertFalse(path.exists())
        self.assertEqual(original.read_text(), "historical work")
        self.assertEqual(previous_review.read_text(), "Earlier review draft")
        self.assertEqual((await self.workspace_api("/ranked/history"))["history"], [])
        self.assertEqual((await self.workspace_api("/ranked"))["account"]["mmr"], "0")
        self.assertEqual(self.progress.completed(), {key})
        self.assertEqual(self.progress.review_completed(), {review})
        review_output.write_text("Learner practice draft")
        self.admin_progress.validate(key, True)
        await asyncio.sleep(1.05)
        await self.login({"username": "admin", "password": self.admin_password})
        admin_output = Path((await self.workspace_api(f"/{review}/lesson"))["exercise"]["path"])
        self.assertNotEqual(admin_output, review_output)
        admin_output.write_text(self.admin_progress.activities[review]["expected"])
        self.assertTrue((await self.workspace_api(f"/{review}/validate", {}))["success"])
        self.assertFalse(admin_output.exists())
        self.assertEqual(review_output.read_text(), "Learner practice draft")
        self.assertEqual((await self.workspace_api("/ranked/history"))["history"], [])

    async def test_ranked_retries_interrupted_output_cleanup(self):
        await self.login()
        key = "site-record"
        started = await self.workspace_api(f"/ranked/{key}/start", {})
        output = Path(started["lesson"]["exercise"]["path"])
        output.write_text(self.progress.exercises[key]["expected"])
        result = await self.workspace_api(f"/{key}/validate", {})
        self.assertTrue(result["success"])
        self.assertIn("will retry", result["message"])
        self.assertIn(key, self.progress.completed())
        async with asyncio.timeout(5):
            while output.exists() or self.progress.db.execute(
                "SELECT cleanup FROM course_replay"
            ).fetchone() != (None,):
                await asyncio.sleep(.1)
        self.assertEqual(self.progress.db.execute("SELECT cleanup FROM course_replay").fetchone(), (None,))
        self.assertEqual((await self.workspace_api("/ranked"))["account"]["mmr"], "200")
        self.assertEqual(len((await self.workspace_api("/ranked/history"))["history"]), 1)

    async def test_ranked_workspace_finish_pauses_reentry_until_explicit_start(self):
        await self.login()
        key = "site-record"
        await self.workspace_api(f"/{key}/workspace", {})
        await self.workspace_api("/workspace", {"auto_start": "true", "auto_next": "true"})
        finished = await self.workspace_api("/workspace", {"exercise": key, "finish": "true"})
        self.assertTrue(finished["exited"])
        self.assertEqual(finished["exercise"], key)
        self.assertEqual(await self.workspace_api(f"/{key}/workspace", {}), finished)
        self.assertIsNone((await self.workspace_api("/ranked"))["attempt"])
        await self.workspace_api(f"/ranked/{key}/start", {})
        self.assertFalse((await self.workspace_api("/ranked"))["workspace"]["exited"])

    async def workspace_api(self, path, data=None, expected=200):
        method = "GET" if data is None else "POST"
        async with self.client.request(method, self.base + "/course" + path, headers=self.origin,
                                       data=data, ssl=self.client_tls) as response:
            self.assertEqual(response.status, expected, await response.text())
            return await response.json() if expected == 200 else None

    async def solve_timed(self, key):
        lesson = (await self.workspace_api(f"/{key}/lesson"))["exercise"]
        Path(lesson["path"]).write_text(self.progress.exercises[key]["expected"])
        result = await self.workspace_api(f"/{key}/validate", {})
        self.assertTrue(result["success"], result)
        return result["workspace"]

    async def test_ranked_workspace_four_automation_combinations(self):
        await self.login()
        first, second, third, fourth, fifth = list(self.progress.exercises)[:5]
        initial = self.progress.exercises[first]
        old_output = initial["native_work"] / initial["artifact"]
        old_output.write_text(initial["expected"])
        initial_state = await self.workspace_api(f"/{first}/workspace", {})
        self.assertFalse(initial_state["effective_auto_start"])
        self.assertFalse(initial_state["effective_auto_next"])
        self.assertIsNone((await self.workspace_api("/ranked"))["attempt"])
        await self.workspace_api(f"/{first}/validate", {}, expected=403)
        start = await self.workspace_api(f"/ranked/{first}/start", {})
        target = Path(start["lesson"]["exercise"]["path"])
        self.assertNotEqual(target, old_output)
        self.assertFalse((await self.workspace_api(f"/{first}/validate", {}))["success"])
        self.assertTrue(old_output.exists())
        target.write_text("draft")
        self.assertTrue((await self.workspace_api(f"/{first}/reset", {}))["success"])
        self.assertFalse(target.exists())
        self.assertEqual((await self.workspace_api("/ranked"))["attempt"], start["attempt"])
        self.assertIsNone((await self.solve_timed(first))["advance"])

        await self.workspace_api("/workspace", {"auto_start": "true"})
        self.assertIsNone((await self.workspace_api("/ranked"))["attempt"])
        await self.workspace_api(f"/{second}/workspace", {})
        self.assertEqual((await self.workspace_api("/ranked"))["attempt"]["exercise"], second)
        self.assertIsNone((await self.solve_timed(second))["advance"])

        await self.workspace_api("/workspace", {"auto_start": "false", "auto_next": "true"})
        await self.workspace_api(f"/{third}/workspace", {})
        self.assertIsNone((await self.workspace_api("/ranked"))["attempt"])
        await self.workspace_api(f"/ranked/{third}/start", {})
        pending = await self.solve_timed(third)
        self.assertEqual(pending["advance_to"], fourth)
        await self.workspace_api(f"/{fourth}/workspace", {"advance": pending["advance"]})
        self.assertIsNone((await self.workspace_api("/ranked"))["attempt"])
        started = await self.workspace_api(f"/ranked/{fourth}/start", {})
        await self.workspace_api("/workspace", {"auto_start": "true"})
        self.assertEqual((await self.workspace_api("/ranked"))["attempt"], started["attempt"])
        pending = await self.solve_timed(fourth)
        request = {"advance": pending["advance"]}
        await self.workspace_api(f"/{fifth}/workspace", request)
        self.assertEqual((await self.workspace_api("/ranked"))["attempt"]["exercise"], fifth)
        await self.workspace_api(f"/{fifth}/workspace", request, expected=409)
        self.assertEqual(old_output.read_text(), initial["expected"])

    async def test_ranked_workspace_finish_cancels_inflight_auto_next(self):
        await self.login()
        current, following = list(self.progress.exercises)[:2]
        await self.workspace_api("/workspace", {"auto_start": "true", "auto_next": "true"})
        await self.workspace_api(f"/{current}/workspace", {})
        pending = await self.solve_timed(current)
        self.preparation_target = following
        advancing = asyncio.create_task(self.workspace_api(
            f"/{following}/workspace", {"advance": pending["advance"], "session": str(pending["session"])},
            expected=409,
        ))
        async with asyncio.timeout(5):
            await self.preparation_entered.wait()
            exited = await self.workspace_api("/workspace", {
                "finish": "true", "exercise": current, "session": str(pending["session"]),
            })
            self.assertTrue(exited["exited"])
            self.assertTrue(exited["auto_next"])
            self.assertTrue(exited["auto_start"])
            self.resume_preparation.set()
            await advancing
        profile = await self.workspace_api(f"/ranked?exercise={following}")
        self.assertIsNone(profile["selected"])
        self.assertIsNone(profile["attempt"])
        self.assertEqual(profile["account"]["mmr"], "200")
        self.assertEqual(len((await self.workspace_api("/ranked/history"))["history"]), 1)

    async def test_ranked_workspace_hardcore_forces_preferences_and_abandons_once(self):
        progress = self.progress
        ordered = list(progress.exercises)
        for key in ordered[:20]:
            progress.validate(key, True)
        key, next_key = ordered[20:22]
        await self.login()
        await self.workspace_api(f"/{key}/workspace", {})
        await self.workspace_api("/workspace", {"exercise": next_key, "hardcore": "true"}, expected=409)
        guide = await self.workspace_api("/ranked/guide")
        self.assertEqual([(row["difficulty"], row["hardcore"], row["win"], row["expiry"], row["abandon"])
                          for row in guide["scores"]],
                         [("Standard", False, 200, 170, 270), ("Difficult", False, 300, 120, 220),
                          ("Standard", True, 440, 1320, 1420), ("Difficult", True, 660, 1980, 2080)])
        state = await self.workspace_api("/workspace", {"hardcore": "true"})
        self.assertTrue(state["effective_auto_start"] and state["effective_auto_next"])
        self.assertFalse(state["auto_start"] or state["auto_next"])
        start = await self.workspace_api(f"/ranked/{key}/start", {})
        self.assertTrue(start["attempt"]["hardcore"])
        self.assertEqual(start["attempt"]["deadline"] - start["attempt"]["started"],
                         progress.exercises[key]["evaluation"]["base_seconds"] // 2)
        await self.workspace_api(f"/{key}/hint", {}, expected=403)
        study = await self.workspace_api(f"/{key}/study")
        self.assertEqual((study["examples"], study["lessons"]), ([], []))
        next_study = await self.workspace_api(f"/{key}/next-study")
        self.assertTrue(next_study["examples"])
        await self.workspace_api(f"/{next_key}/study", expected=403)
        forced = await self.workspace_api("/workspace", {"auto_next": "false", "auto_start": "false"})
        self.assertTrue(forced["effective_auto_start"] and forced["effective_auto_next"])
        self.assertFalse(forced["auto_next"] or forced["auto_start"])
        pending = await self.solve_timed(key)
        self.assertEqual(pending["advance_to"], next_key)
        await self.workspace_api(f"/{next_key}/workspace", {"advance": pending["advance"]})
        quote = (await self.workspace_api(f"/ranked?exercise={next_key}"))["abandonment"]
        self.assertTrue(quote["hardcore"])
        self.assertEqual(quote["streak"], 1)
        results = await asyncio.gather(self.workspace_api(f"/ranked/{next_key}/abandon", {}),
                                       self.workspace_api(f"/ranked/{next_key}/abandon", {}))
        self.assertEqual(sum(item["settled"] for item in results), 1)
        profile = await self.workspace_api(f"/ranked?exercise={next_key}")
        self.assertEqual((profile["account"]["mmr"], profile["account"]["streak"]), ("0", 0))
        loss, win = (await self.workspace_api("/ranked/history"))["history"]
        self.assertEqual((loss["reason"], loss["nominal"], loss["effective"]),
                         ("abandoned", str(-quote["penalty"]), "-" + quote["effective_loss"]))
        self.assertIn(win["effective"], ("440", "660"))
        ordinary = await self.workspace_api("/workspace", {"hardcore": "false"})
        self.assertFalse(ordinary["effective_auto_start"] or ordinary["effective_auto_next"])

    async def test_ranked_shields_preserve_attempt_and_require_academic_validation(self):
        ordered = list(self.progress.exercises)
        for key in ordered[:20]:
            self.progress.validate(key, True)
        first, second, next_key = ordered[20:23]
        await self.workspace_api("/rewards", expected=401)
        await self.login()
        rewards = await self.workspace_api("/rewards")
        self.assertEqual((rewards["inventory"], rewards["pending"]), (0, 1))
        self.assertEqual(len(rewards["achievements"]), 48)
        self.assertEqual(len(rewards["daily"]), 5)
        self.assertEqual((await self.workspace_api("/rewards/claim", {
            "request": "5d66982f-8494-4676-8d2e-59a9ccfccad3",
        }))["inventory"], 1)
        await self.workspace_api(f"/{first}/workspace", {})
        await self.workspace_api("/workspace", {"hardcore": "true"})
        await self.workspace_api(f"/ranked/{first}/start", {})
        movement = await self.solve_timed(first)
        await self.workspace_api(f"/{second}/workspace", {"advance": movement["advance"]})
        before = (await self.workspace_api(f"/ranked?exercise={second}"))["account"]
        lesson = (await self.workspace_api(f"/{second}/lesson"))["exercise"]
        output = Path(lesson["path"])
        output.write_text(self.progress.exercises[second]["expected"])
        with self.progress.db:
            self.progress.db.execute("UPDATE ranked_attempt SET deadline = started WHERE exercise = ?", (second,))
        choice = (await self.workspace_api(f"/ranked?exercise={second}"))["shield_choice"]
        self.assertEqual((choice["mmr"], choice["streak"], choice["inventory"]), (before["mmr"], 1, 1))
        await self.workspace_api(f"/{second}/validate", {}, expected=409)
        await self.workspace_api(f"/{second}/reset", {}, expected=409)
        await self.workspace_api(f"/{first}/workspace", {}, expected=409)
        await self.workspace_api(f"/{next_key}/workspace", {}, expected=403)
        await self.workspace_api("/rewards/claim", {"request": "b50036ea-ca34-4f5e-a4d5-f696f6a7f590"}, expected=409)
        self.assertTrue(output.exists())
        self.assertNotIn(second, self.progress.completed())
        self.assertEqual((await self.workspace_api(f"/ranked/{second}/abandon", {}))["shield_choice"], choice)
        await self.workspace_api("/workspace", {"exercise": second, "finish": "true"})
        form = {"attempt": choice["attempt_id"], "decision": "protect", "mmr": choice["mmr"]}
        resolved = await self.workspace_api("/ranked/shield", form)
        self.assertEqual(resolved["outcome"]["result"], "Protected Defeat")
        self.assertEqual((await self.workspace_api("/ranked/shield", form | {"decision": "defeat"})), resolved)
        state = await self.workspace_api(f"/ranked?exercise={second}")
        self.assertEqual(state["account"]["mmr"], before["mmr"])
        self.assertEqual(state["account"]["streak"], before["streak"])
        self.assertIsNone(state["workspace"]["advance"])
        self.assertNotIn(second, self.progress.completed())
        history = (await self.workspace_api("/ranked/history"))["history"]
        self.assertEqual((history[0]["user"], history[0]["shields_used"], history[0]["shields_after"]), ("learner", 1, 0))
        report = await self.workspace_api("/progress/academic?section=history&result=Protected%20Defeat")
        self.assertEqual([row["result"] for row in report["rows"]], ["Protected Defeat"])
        finished = await self.workspace_api(f"/{second}/validate", {})
        self.assertTrue(finished["workspace"]["exited"])
        self.assertTrue(finished["success"])
        self.assertFalse(output.exists())
        self.assertIn(second, self.progress.completed())
        repeat = await self.workspace_api("/rewards")
        self.assertEqual(next(row["progress"] for row in repeat["daily"] if row["name"] == "Warm Up"), 2)
        self.assertEqual(next(row["progress"] for row in repeat["daily"] if row["name"] == "Quick Thinker"), 1)
        self.assertEqual(len((await self.workspace_api("/ranked/history"))["history"]), 2)

    async def test_ranked_shield_forecast_matches_settlement(self):
        ordered = list(self.progress.exercises)
        for key in ordered[:20]:
            self.progress.validate(key, True)
        ranked = RankedState(self.progress.db)
        start = int(time.time()) - 30000
        ranked.create_profile(start)
        with transaction(ranked.db):
            ranked.rewards.issue("static", "fixture", "Test award", 6, start)
            ranked.rewards.claim(str(uuid4()), None, start)
        for index, key in enumerate(ordered[20:49]):
            item = self.progress.exercises[key]
            at = start + 600 * index
            ranked.start(item | {"evaluation": self.progress.assessment(item)}, at, hardcore=True)
            if index < 24:
                self.assertTrue(ranked.settle(key, at + 1, "verified", captured_at=at + 1))
            else:
                deadline = ranked.attempt(key)["deadline"]
                ranked.expire(deadline)
                choice = ranked.shield_choice()
                ranked.choose_shield(choice["attempt_id"], "protect", choice["mmr"], deadline + 1)
            self.progress.validate(key, True)
        await self.login()
        timeout, next_case = ordered[49:51]
        await self.workspace_api("/rewards/claim", {"request": str(uuid4())})
        await self.workspace_api(f"/{timeout}/workspace", {})
        await self.workspace_api("/workspace", {"hardcore": "true"})
        await self.workspace_api(f"/ranked/{timeout}/start", {})
        lesson = (await self.workspace_api(f"/{timeout}/lesson"))["exercise"]
        Path(lesson["path"]).write_text(self.progress.exercises[timeout]["expected"])
        with ranked.db:
            ranked.db.execute("UPDATE ranked_attempt SET deadline = started WHERE exercise = ?", (timeout,))
        pending = await self.workspace_api(f"/ranked?exercise={timeout}")
        choice = pending["shield_choice"]
        self.assertEqual((choice["streak_bonus_reduction"], choice["streak_bonus_reduction_after"]), (0, 1))
        self.assertEqual((choice["cost"], choice["remaining"]), (2, choice["inventory"] - 2))
        self.assertIsNone(pending["next_hardcore_win"])
        await self.workspace_api("/ranked/shield", {
            "attempt": choice["attempt_id"], "decision": "protect", "mmr": choice["mmr"],
        })
        academic = await self.workspace_api(f"/{timeout}/validate", {})
        self.assertTrue(academic["success"])
        await self.workspace_api(f"/{next_case}/workspace", {"advance": academic["workspace"]["advance"]})
        current = await self.workspace_api(f"/ranked?exercise={next_case}")
        expected = {"Normal": "1093", "Difficult": "1640"}[current["attempt"]["difficulty"]]
        self.assertEqual(current["account"]["streak_shields_used"], 6)
        self.assertEqual(current["next_hardcore_win"], expected)
        await self.solve_timed(next_case)
        result = ranked.history()[0]
        self.assertEqual((result["nominal"], result["streak_shields_used"], result["streak"]), (expected, 6, 25))
        self.assertEqual(ranked.audit(), [])

    async def test_ranked_rapid_fire_workspace_coordination(self):
        await self.login()
        round_ = await self.workspace_api("/rapid-fire/start", {"previous": ""})
        key = next(iter(self.progress.exercises))
        started = await self.workspace_api(f"/ranked/{key}/start", {})
        attempt = started["attempt"]
        self.assertGreater(attempt["deadline"], attempt["started"])
        ongoing = await self.workspace_api("/rapid-fire")
        self.assertEqual(ongoing["round"], round_["round"])
        self.assertTrue(ongoing["blocked"])
        self.assertIsNone(ongoing["score"])
        finished = await self.workspace_api("/rapid-fire/submit", {"round": round_["round"]})
        self.assertEqual(finished["score"], 0)
        await self.workspace_api("/rapid-fire/start", {"previous": round_["round"]}, expected=409)
        self.assertEqual((await self.workspace_api("/ranked"))["attempt"]["deadline"], attempt["deadline"])

    async def test_ranked_clock_retries_after_unexpected_failure(self):
        failed = asyncio.Event()
        recovered = asyncio.Event()
        original = RankedState.recover_receipt

        def recover(state, now, complete):
            if state.db is not self.store.db:
                return original(state, now, complete)
            if not failed.is_set():
                failed.set()
                raise RuntimeError("injected background failure")
            recovered.set()
            return original(state, now, complete)

        with patch.object(RankedState, "recover_receipt", recover):
            with self.assertLogs("aiohttp.web", "ERROR") as messages:
                await asyncio.wait_for(failed.wait(), timeout=3)
                await asyncio.wait_for(recovered.wait(), timeout=8)
        self.assertTrue(any("Ranked background settlement failed" in line for line in messages.output))

    async def test_ranked_rapid_fire_clock_without_requests(self):
        await self.workspace_api("/rapid-fire", expected=401)
        await self.login()
        from academy.rapid_fire import BANK, load_bank
        sample = load_bank(BANK)
        keys = {item["prompt"]: item["options"][item["answer"]] for item in sample}
        first, second = await asyncio.gather(*(
            self.workspace_api("/rapid-fire/start", {"previous": ""}) for _ in range(2)
        ))
        round_id = first["round"]
        self.assertEqual(round_id, second["round"])
        self.assertEqual(first["remaining_ms"], 40_000)
        for index, question in enumerate(first["questions"][:2]):
            self.assertNotIn("answer", question)
            self.assertNotIn("explanation", question)
            choice = next(option["id"] for option in question["options"] if option["text"] == keys[question["prompt"]])
            await self.workspace_api("/rapid-fire/answer", {"round": round_id, "question": str(index),
                                                          "choice": choice, "version": "0"})
        # Observe the independent server worker without a request that could settle the round.
        async with asyncio.timeout(44):
            while True:
                finished, deadline, score = self.store.db.execute(
                    "SELECT finished, deadline, score FROM rapid_round WHERE id = ?", (round_id,)).fetchone()
                if finished is not None:
                    break
                await asyncio.sleep(0.2)
        self.assertEqual((finished, score), (deadline, 2))
        reply = await self.workspace_api("/rapid-fire/submit", {"round": round_id})
        self.assertEqual((reply["score"], reply["duration_ms"], reply["shields"]), (2, 40_000, 1))
        self.assertEqual(self.store.db.execute(
            "SELECT units, pending FROM reward_award WHERE source = 'rapid_fire'").fetchall(), [(1, 1)])
        await self.login({"username": "admin", "password": self.admin_password})
        await self.workspace_api(f"/rapid-fire?round={round_id}", expected=404)
        self.assertIsNone((await self.workspace_api("/rapid-fire"))["round"])

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_rapid_fire_browser(self):
        from playwright.async_api import async_playwright, expect

        from academy.rapid_fire import BANK, load_bank
        sample = load_bank(BANK)
        correct = {q["prompt"]: q["options"][q["answer"]] for q in sample}
        output = os.environ.get("ACADEMY_VISUAL_DIR")
        async with async_playwright() as runtime:
            browser = await runtime.chromium.launch(executable_path="/usr/bin/chromium")
            self.addAsyncCleanup(browser.close)
            for width, height in ((1366, 768), (1920, 1080), (683, 620)):
                page = await browser.new_page(ignore_https_errors=True, reduced_motion="reduce",
                                              viewport={"width": width, "height": height})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(self.base)
                await page.get_by_label("Username", exact=True).fill("learner")
                await page.get_by_label("Password", exact=True).fill(self.password)
                summary_requested = asyncio.Event()
                release_summary = asyncio.Event()

                async def hold_summary(route):
                    summary_requested.set()
                    await release_summary.wait()
                    await route.continue_()

                if width == 1366:
                    await page.route("**/course?view=summary", hold_summary)
                await page.get_by_role("button", name="Sign in", exact=True).click()
                nav = page.get_by_role("navigation", name="Academy sections")
                if width == 1366:
                    try:
                        await asyncio.wait_for(summary_requested.wait(), timeout=5)
                        await page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                        initial_menu = await nav.get_by_role("button").all_text_contents()
                    finally:
                        release_summary.set()
                await expect(nav.get_by_role("button", name=re.compile(r"^(Achievements|Rapid Fire)$"))).to_have_count(0)
                await expect(nav.get_by_role("button")).to_have_text([
                    "Overview", "Learning Path", "Workspace", "Progress",
                    "Challenges & Rewards", "Settings", "Support",
                ])
                await nav.get_by_role("button", name="Challenges & Rewards", exact=True).click()
                rapid_tab = page.get_by_role("tab", name="Rapid Fire", exact=True)
                await page.get_by_role("tab", name="Achievements", exact=True).press("Home")
                await expect(rapid_tab).to_be_focused()
                await expect(rapid_tab).to_have_attribute("aria-selected", "true")
                if width == 1366:
                    await expect(page.get_by_text("Questions in the bank")).to_be_visible()
                if width != 683 and output:
                    await page.screenshot(path=Path(output) / f"rapid-lobby-{width}.png")
                start = page.get_by_role("button", name="Start Rapid Fire", exact=True)
                await start.click(timeout=5000)
                grid = page.locator(".rapid-grid")
                await expect(grid.get_by_role("radio")).to_have_count(20)
                self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                async def capture(name):
                    if output:
                        await page.screenshot(path=Path(output) / f"rapid-{name}-{width}.png")

                self.assertEqual(await grid.get_by_role("radio", checked=True).count(), 0)
                await expect(grid.get_by_role("group").first).to_be_in_viewport()
                await capture("active")
                if width != 683:
                    # Stretch real assigned content in the browser to cover wrapped and unbroken strings.
                    geometry = await grid.evaluate("""grid => {
                      const [left, right] = grid.querySelectorAll('.rapid-question');
                      const prompt = left.querySelector('.rapid-prompt-text');
                      const option = left.querySelector('.rapid-option > span:last-child');
                      const originalPrompt = prompt.textContent;
                      const originalOption = option.textContent;
                      prompt.textContent += ' ' + 'long-context-'.repeat(28);
                      option.textContent += ' /' + 'unbroken'.repeat(40);
                      const edges = element => {
                        const {top, bottom, width} = element.getBoundingClientRect();
                        return [top, bottom, width];
                      };
                      const aligns = JSON.stringify(edges(left)) === JSON.stringify(edges(right)) &&
                        [...left.querySelectorAll('.rapid-option')].every((box, index) =>
                          JSON.stringify(edges(box)) === JSON.stringify(edges(right.querySelectorAll('.rapid-option')[index])));
                      const fits = ![left, right, prompt, option].some(node =>
                        node.scrollWidth > node.clientWidth + 1 || node.scrollHeight > node.clientHeight + 1);
                      prompt.textContent = originalPrompt;
                      option.textContent = originalOption;
                      return {aligns, fits};
                    }""")
                    self.assertEqual(geometry, {"aligns": True, "fits": True})
                if width == 683:
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    toolbar = await page.locator(".rapid-toolbar").bounding_box()
                    header = await page.locator(".app-header").bounding_box()
                    self.assertGreaterEqual(toolbar["y"], header["height"] - 1)
                    self.assertLess(toolbar["y"] + toolbar["height"], height)
                    await capture("sticky")
                for index, field in enumerate(await grid.get_by_role("group").all(), 1):
                    prompt = await field.locator(".rapid-prompt-text").inner_text()
                    await field.get_by_role("radio", name=correct[prompt], exact=True).check()
                    await expect(page.get_by_text(f"{index} of 5 answered", exact=True)).to_be_visible()
                    if index == 1 and width == 1366:
                        await page.get_by_role("tab", name="Daily Challenges").click()
                        await expect(grid).to_be_hidden()
                        await rapid_tab.click()
                        await expect(grid.get_by_role("radio", checked=True)).to_have_count(1)
                        await capture("selected")
                await page.reload()
                await expect(page.get_by_text("5 of 5 answered", exact=True)).to_be_visible()
                await page.get_by_role("button", name="Submit answers").click()
                await expect(page.get_by_text("5/5 correct · 100%")).to_be_visible()
                await expect(page.locator(".rapid-outcome")).to_have_count(5)
                self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                await capture("result")
                await page.get_by_role("button", name="Back to Rapid Fire", exact=True).press("Enter")
                await expect(nav.get_by_role("button", name="Challenges & Rewards", exact=True)).to_have_attribute("aria-current", "page")
                await expect(rapid_tab).to_have_attribute("aria-selected", "true")
                await expect(page).to_have_url(self.base + "/#challenges/rapid-fire")
                await expect(page.get_by_role("heading", name="Rapid Fire", exact=True)).to_be_focused()
                with self.subTest(check="Rapid Fire re-entry"):
                    await expect(start).to_be_visible(timeout=2000)
                    await expect(page.get_by_text("Rewards per round", exact=True)).to_be_visible()
                    await expect(page.locator(".rapid-result")).to_have_count(0)
                    await capture("return")
                if width == 1366:
                    with self.subTest(check="First navigation paint"):
                        self.assertEqual(initial_menu, [])
                await page.get_by_role("tab", name="Achievements", exact=True).click()
                await expect(page.locator(".achievement-grid").first).to_be_visible()
                await capture("achievements")
                await page.get_by_role("tab", name="Daily Challenges").click()
                daily = page.get_by_role("button", name="Claim Daily Login")
                if width == 1366:
                    await daily.click()
                await expect(page.get_by_role("button", name="Claimed", exact=True)).to_be_disabled()
                await capture("daily")
                await page.get_by_role("tab", name="Rewards", exact=True).click()
                await page.get_by_text("Rapid Fire · 5/5 correct answers · 3 Streak Shields", exact=True).first.click()
                await expect(page.get_by_text("Originally awarded 3 · Pending 3", exact=True).first).to_be_visible()
                await expect(page.get_by_text("Claimed rewards", exact=True)).to_have_count(0)
                await capture("rewards")
                await page.get_by_role("tab", name="Inventory", exact=True).click()
                await page.get_by_text("Shield details", exact=True).click()
                await expect(page.get_by_text("Streak Shield ×1", exact=True)).to_be_visible()
                await capture("inventory")
                if width == 683:
                    await page.get_by_role("tab", name="Rewards", exact=True).click()
                    await page.get_by_role("button", name="Claim All").click()
                    await expect(page.get_by_text("9 Streak Shields claimed.")).to_be_visible()
                    await expect(page.get_by_text("No pending rewards.")).to_be_visible()
                    await expect(page.get_by_text("Claimed rewards", exact=True)).to_have_count(0)
                    await page.evaluate("history.replaceState(null, '', '#rapid-fire')")
                    await page.reload()
                    await expect(start).to_be_visible()
                    await start.click()
                    await page.get_by_role("button", name="Submit answers").click()
                    await expect(page.get_by_text("0/5 correct · 0%")).to_be_visible()
                    await expect(page.get_by_text("Unanswered", exact=True)).to_have_count(5)
                    await page.get_by_role("button", name="Play again").click()
                    await expect(grid.get_by_role("radio")).to_have_count(20)
                    await expect(grid.get_by_role("radio", checked=True)).to_have_count(0)
                    await page.get_by_role("tab", name="Achievements").click()
                    # Expire the disposable round while its view is closed.
                    with self.store.db:
                        self.store.db.execute("""UPDATE rapid_round
                            SET started = started - 40000, deadline = deadline - 40000
                            WHERE finished IS NULL""")
                    await rapid_tab.click()
                    await expect(page.get_by_text("0/5 correct · 0%")).to_be_visible()
                    await expect(page.get_by_text("Correct answer", exact=True)).to_have_count(5)
                    await page.get_by_role("tab", name="Achievements").click()
                    await rapid_tab.click()
                    await expect(start).to_be_visible()
                self.assertEqual(errors, [])
                await page.close()

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_shields_and_rewards_browser(self):
        from playwright.async_api import async_playwright, expect

        ordered = list(self.progress.exercises)
        for key in ordered[:20]:
            self.progress.validate(key, True)
        key = ordered[20]
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path="/usr/bin/chromium")
            self.addAsyncCleanup(browser.close)
            page = await browser.new_page(ignore_https_errors=True, viewport={"width": 1366, "height": 768})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(self.base)
            await page.get_by_label("Username").fill("learner")
            await page.locator('[name="password"]').fill(self.password)
            await page.get_by_role("button", name="Sign in").click()
            await page.get_by_role("navigation", name="Academy sections").get_by_role("button", name="Challenges & Rewards").click()
            await expect(page.get_by_text("0 of 48 unlocked")).to_be_visible()
            scoring = page.locator(".reward-calculation")
            await scoring.locator("summary").press("Enter")
            await expect(scoring.get_by_text("floor(B + A × (1 − P))")).to_be_visible()
            await expect(scoring.get_by_text("5,115 MMR", exact=False)).to_be_visible()
            row = page.locator(".achievement-row").filter(has_text="Hello, World")
            await expect(row.locator(".achievement-state")).to_have_text("Locked")
            await expect(row.locator(".achievement-state .icon-lock")).to_be_visible()
            await row.locator("summary").press("Enter")
            await expect(row.get_by_text("Complete your first required activity.")).to_be_visible()
            for width, height in ((1366, 768), (1920, 1080)):
                await page.set_viewport_size({"width": width, "height": height})
                if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                    await page.screenshot(path=Path(output) / f"shields-achievements-{width}.png")
            await page.get_by_role("tab", name="Achievements").press("ArrowRight")
            await expect(page.get_by_text("Daily Login", exact=True)).to_be_visible()
            if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                await page.screenshot(path=Path(output) / "shields-daily-1920.png")
            await page.get_by_role("tab", name="Rewards", exact=True).click()
            await expect(page.get_by_text("1 pending · 1 claimable")).to_be_visible()
            await expect(page.get_by_role("button", name="Claim Daily Login")).to_be_visible()
            await expect(page.get_by_text("No pending rewards.", exact=True)).to_have_count(0)
            if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                await page.screenshot(path=Path(output) / "shields-rewards-1920.png")
            await page.get_by_role("button", name="Claim All").click()
            await expect(page.get_by_text("1 Streak Shield claimed.")).to_be_visible()
            await page.get_by_role("tab", name="Inventory").click()
            balance = page.get_by_text("1 available")
            await expect(balance).to_be_visible()
            await page.get_by_text("Shield details", exact=True).press("Enter")
            await expect(page.get_by_text("Streak Shield ×1", exact=True)).to_be_visible()
            await expect(page.get_by_role("tab", name="Inventory")).to_have_attribute("aria-selected", "true")
            if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                await page.screenshot(path=Path(output) / "shields-inventory-1920.png")
            await page.get_by_role("button", name="Workspace", exact=True).click()
            await expect(page.locator("#workspace-hardcore")).to_have_attribute("aria-disabled", "false")
            await page.locator("#workspace-hardcore").hover()
            await expect(page.get_by_text("Protected defeats 0", exact=True)).to_be_visible()
            await expect(page.get_by_text("Next Hardcore win +", exact=False)).to_be_visible()
            await page.locator("#workspace-hardcore").click()
            await page.get_by_role("dialog").get_by_role("button", name="Enable Hardcore").click()
            await page.get_by_role("button", name="Start attempt").click()
            await expect(page.locator("#terminal-hardcore")).to_be_visible()
            await page.set_viewport_size({"width": 1366, "height": 768})
            toolbar = page.locator("#terminal-panel .terminal-bar")
            before = (await toolbar.bounding_box())["height"]
            with self.progress.db:
                self.progress.db.execute("UPDATE ranked_attempt SET deadline = started WHERE exercise = ?", (key,))
            await page.reload()
            dialog = page.get_by_role("dialog", name="Protect your streak")
            await expect(dialog).to_be_visible()
            await expect(dialog.get_by_text("Full protection.", exact=False)).to_be_visible()
            await expect(dialog.get_by_text("MMR lost if you accept defeat")).to_be_visible()
            await expect(dialog.get_by_text("Protection cost", exact=True)).to_be_visible()
            await expect(dialog.get_by_text("Remaining after protection", exact=True)).to_be_visible()
            self.assertAlmostEqual((await toolbar.bounding_box())["height"], before, delta=2)
            for width, height in ((1366, 768), (1920, 1080)):
                await page.set_viewport_size({"width": width, "height": height})
                if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                    await page.screenshot(path=Path(output) / f"shields-timeout-{width}.png")
            await page.keyboard.press("Escape")
            await expect(dialog).not_to_be_visible()
            await page.get_by_role("tab", name="Theory").click()
            await expect(page.get_by_text("Prepare for the next exercise", exact=True)).to_have_count(0)
            await page.get_by_role("tab", name="Exercise").click()
            await expect(page.get_by_role("button", name="Validate", exact=True)).to_be_disabled()
            await page.get_by_role("button", name="Protect your streak").click()
            await dialog.get_by_role("button", name="Use Streak Shield").click()
            await expect(dialog).not_to_be_visible()
            await expect(page.get_by_text("Protected Defeat · academic completion available")).to_be_visible()
            await expect(page.get_by_role("button", name="Validate", exact=True)).to_be_enabled()
            # Reconcile an already verified completion through the reward engine in the disposable account.
            with self.progress.db:
                RankedState(self.progress.db).rewards.complete(self.progress, ordered[0], int(time.time()))
            await page.get_by_role("button", name="Challenges & Rewards").click()
            await page.get_by_role("tab", name="Achievements").click()
            await expect(row.locator(".achievement-state")).to_have_text("Unlocked")
            await expect(row.locator(".achievement-state .icon-circle-check")).to_be_visible()
            locked = page.locator(".achievement-row").filter(has_text="Bash Apprentice")
            await expect(locked.locator(".achievement-state .icon-lock")).to_be_visible()

            for width, height in ((1366, 768), (1920, 1080), (683, 620)):
                await page.set_viewport_size({"width": width, "height": height})
                await expect(row.locator(".achievement-label strong")).to_have_css("color", "rgb(240, 240, 240)")
                await expect(locked.locator(".achievement-label strong")).to_have_css("color", "rgb(163, 163, 163)")
                await expect(row.locator(".reward-icon")).to_have_css("color", "rgb(119, 203, 187)")
                await expect(locked.locator(".reward-icon")).to_have_css("color", "rgb(163, 163, 163)")
                await expect(row.locator(".shield-units")).to_have_css("color", "rgb(137, 184, 247)")
                await expect(locked.locator(".shield-units .icon")).to_have_css("color", "rgb(163, 163, 163)")
                self.assertTrue(await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"))
                if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                    await page.evaluate("window.scrollTo(0, 0)")
                    await page.screenshot(path=Path(output) / f"achievements-states-{width}.png")
            await locked.locator("summary").press("Enter")
            await expect(locked.locator(".achievement-requirement")).to_be_visible()
            await locked.locator("summary").press("Space")
            await expect(locked.locator(".achievement-requirement")).to_be_hidden()
            self.assertEqual(errors, [])

    async def test_ranked_shield_recovers_in_time_win(self):
        ordered = list(self.progress.exercises)
        for key in ordered[:20]:
            self.progress.validate(key, True)
        key = ordered[20]
        await self.login()
        await self.workspace_api("/rewards/claim", {"request": "d5faa064-602e-4ef5-b08c-98f2e4a0a704"})
        await self.workspace_api(f"/{key}/workspace", {})
        await self.workspace_api("/workspace", {"hardcore": "true"})
        attempt = (await self.workspace_api(f"/ranked/{key}/start", {}))["attempt"]
        lesson = (await self.workspace_api(f"/{key}/lesson"))["exercise"]
        output = Path(lesson["path"])
        output.write_text(self.progress.exercises[key]["expected"])
        await self.workspace_api(f"/{key}/validate", {}, expected=503)
        await self.workspace_api(f"/{key}/reset", {}, expected=409)
        await self.workspace_api("/rewards/claim", {"request": "d395ef55-14e8-4b9d-9bdd-019607c79f53"}, expected=409)
        self.assertTrue(output.exists())
        self.assertNotIn(key, self.progress.completed())
        await asyncio.sleep(1.1)
        with self.progress.db:
            self.progress.db.execute("UPDATE ranked_attempt SET deadline = ? WHERE exercise = ?", (int(time.time()), key))
        expired = await self.workspace_api(f"/ranked?exercise={key}")
        self.assertIsNone(expired["shield_choice"])
        await self.workspace_api("/ranked/shield", {
            "attempt": attempt["attempt_id"], "decision": "protect", "mmr": "0",
        }, expected=409)
        async with asyncio.timeout(12):
            while key not in self.progress.completed():
                await asyncio.sleep(.2)
        state = await self.workspace_api(f"/ranked?exercise={key}")
        self.assertEqual((state["outcome"]["result"], state["shields"]), ("Win", 1))
        self.assertEqual(state["account"]["wins"], 1)
        self.assertIsNone(state["shield_choice"])

    async def test_ranked_reward_claim_during_uncommitted_preparation(self):
        await self.login()
        maintenance = self.work_root / "maintenance"
        maintenance.mkdir()
        flag = maintenance / "linux-academy-test"
        flag.touch()
        await self.workspace_api("/rewards/claim", {
            "request": "bf31af09-164d-4930-b5ca-092a94b535ad",
        }, expected=503)
        flag.unlink()
        self.preparation_target = "site-record"
        started = asyncio.create_task(self.workspace_api("/ranked/site-record/start", {}))
        try:
            await asyncio.wait_for(self.preparation_entered.wait(), timeout=3)
            claim = await self.workspace_api("/rewards/claim", {"request": "bec01cf1-8447-47a4-ad0d-2375622b7a07"})
            self.assertEqual((claim["moved"], claim["inventory"]), (1, 1))
        finally:
            self.resume_preparation.set()
            await started
        recorded = self.progress.db.execute("SELECT starting_shields FROM ranked_attempt").fetchone()
        self.assertEqual(recorded, (1,))
        await self.workspace_api("/rewards/claim", {"request": "d998de56-cdbb-4ced-b6e7-32f0c9703cf9"}, expected=409)

    async def test_ranked_rewards_five_daily_from_whole_learner_workflow(self):
        await self.login()
        for key in list(self.progress.exercises)[:5]:
            await self.workspace_api(f"/ranked/{key}/start", {})
            await self.solve_timed(key)
        day = await self.workspace_api("/rewards")
        self.assertEqual([(row["name"], row["progress"]) for row in day["daily"]],
                         [("Daily Login", 1), ("Warm Up", 3), ("Quick Thinker", 3),
                          ("Self-Reliant", 3), ("Daily Duty", 5)])
        rows = (await self.workspace_api("/rewards/pending?source=daily"))["awards"]
        self.assertEqual({row["label"] for row in rows}, {row["name"] for row in day["daily"]})
        self.assertTrue(all(row["units"] == row["pending"] == 1 for row in rows))
        self.assertEqual((await self.workspace_api("/rewards"))["daily"], day["daily"])
        logins, = self.progress.db.execute("SELECT COUNT(*) FROM reward_login").fetchone()
        self.assertEqual(logins, 1)
        blob = await self.workspace_api("/rewards/claim", {"request": "1853c864-da2a-4586-af04-7a0d4d50214a"})
        self.assertEqual((blob["moved"], blob["inventory"], blob["pending"]), (12, 12, 0))

    async def test_ranked_workspace_recovers_start_transport(self):
        await self.login()
        key = "site-record"
        started = await self.workspace_api(f"/ranked/{key}/start", {})
        self.assertIsNone(started["lesson"])
        async with asyncio.timeout(5):
            while (state := await self.workspace_api(f"/ranked?exercise={key}"))["pending_work"]:
                await asyncio.sleep(.08)
        self.assertEqual(state["selected"], started["attempt"])
        self.assertIsNotNone(state["abandonment"])
        stem = self.progress.exercises[key]["native_work"]
        self.assertEqual(len(list(stem.glob("attempt-*"))), 1)
        await self.solve_timed(key)
        self.assertEqual((await self.workspace_api("/ranked"))["account"]["mmr"], "200")

    async def test_ranked_workspace_expiry_keeps_academic_work(self):
        await self.login()
        key = "site-record"
        started = await self.workspace_api(f"/ranked/{key}/start", {})
        before = started["attempt"]
        self.assertEqual((await self.workspace_api(f"/{key}/workspace", {}))["exercise"], key)
        self.assertEqual((await self.workspace_api("/ranked"))["attempt"], before)
        with self.store.db:
            self.store.db.execute("UPDATE ranked_attempt SET started = 100, deadline = 400")
        ended = await self.workspace_api(f"/ranked?exercise={key}")
        self.assertEqual(ended["outcome"]["reason"], "expired")
        self.assertIsNone(ended["abandonment"])
        await self.solve_timed(key)
        log = (await self.workspace_api("/ranked/history"))["history"]
        self.assertEqual([(event["result"], event["effective"]) for event in log], [("Loss", "0")])
        self.assertIn(key, self.progress.completed())
        observation = self.store.db.execute("SELECT competencies FROM progress_verified_curriculum WHERE exercise = ?", (key,))
        self.assertEqual(json.loads(observation.fetchone()[0]), self.manifest["competencies"][key]["required"])
        history = (await self.workspace_api("/progress/academic?section=history"))["rows"]
        self.assertEqual({row["result"]: row["successful"] for row in history},
                         {"Completed after timeout": None, "Timed out": 0})

    async def test_ranked_migrated_untimed_account_with_existing_session(self):
        exercise = self.progress.exercises["site-record"]
        output = exercise["native_work"] / exercise["artifact"]
        output.write_text(exercise["expected"])
        self.progress.record("site-record", "hint", 1)
        self.progress.validate("site-record", True)
        db = self.store.db
        with db:
            db.execute("UPDATE workspace_session SET auto_next = 1 WHERE slot = 1")
        token = self.store.issue()
        headers = {"Cookie": f"{COOKIE}={token}"} | self.origin

        async with self.client.get(self.base + "/course", headers=headers, ssl=self.client_tls) as response:
            self.assertEqual(response.status, 200)
            summary = await response.json()
        self.assertEqual(summary["completed"], 1)
        self.assertTrue(summary["workspace"]["auto_next"])
        self.assertFalse(summary["workspace"]["auto_start"])
        self.assertEqual([(row["completed"], row["total"]) for row in summary["rank_history"]], [(1, 385)])
        self.assertTrue(self.store.valid(token))
        async with self.client.get(self.base + "/course/ranked", headers=headers, ssl=self.client_tls) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["account"]["mmr"], "0")
        async with self.client.post(self.base + "/course/ranked/site-record/start",
                                    headers=headers, ssl=self.client_tls) as response:
            self.assertEqual(response.status, 403)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM ranked_attempt").fetchone(), (0,))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM ranked_result").fetchone(), (0,))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM course_events").fetchone(), (2,))
        self.assertEqual(output.read_text(), exercise["expected"])

    async def test_ranked_first_run_account(self):
        async def send(path, data, origin=None):
            async with self.client.post(self.base + path, json=data, headers=self.origin if origin is None else origin,
                                        ssl=self.client_tls, allow_redirects=False) as response:
                return response.status

        async def get(path):
            async with self.client.get(self.base + path, ssl=self.client_tls) as response:
                self.assertEqual(response.status, 200)
                return await response.json()

        async with self.client.get(self.base, ssl=self.client_tls) as response:
            self.assertIn("Create account", await response.text())
        payload = {"key": self.password, "username": "case-worker", "display_name": "Case Worker",
                   "password": "A private example password", "confirm_password": "A private example password"}
        self.assertEqual(await send("/setup", payload, {"Origin": "https://example.invalid"}), 403)
        self.assertEqual(await send("/setup", payload | {"key": "invalid"}), 403)
        self.assertEqual(await send("/setup", payload | {"username": "admin"}), 400)
        self.assertEqual(await send("/setup", payload | {"role": "admin"}), 400)
        self.assertEqual(await send("/setup", payload | {"confirm_password": "wrong"}), 400)
        outcomes = await asyncio.gather(*(send("/setup", payload) for _ in range(3)))
        self.assertEqual(outcomes.count(201), 1)
        self.assertTrue(set(outcomes) <= {201, 409, 429})
        self.assertEqual(await send("/setup", payload), 409)
        self.assertEqual(await send("/account", {"display_name": "Other"}), 401)
        await asyncio.sleep(1.05)
        await self.login({"username": payload["username"], "password": payload["password"]})
        ranked = await get("/course/ranked")
        self.assertEqual(ranked["account"]["mmr"], "0")
        self.assertEqual(ranked["account"]["rank"]["name"], "Initiate")
        self.assertEqual(ranked["account"]["rank"]["subdivision"], "I")
        self.assertEqual(await get("/account"), {
            "username": "case-worker", "display_name": "Case Worker", "appearance": "standard",
        })
        self.assertEqual(await send("/account", {"appearance": []}), 400)
        self.assertEqual(await send("/account", {"username": "admin"}), 400)
        self.assertEqual(await send("/account", {"display_name": "New Name", "appearance": "minimal"}), 200)
        changed = {"current_password": payload["password"], "password": "A new private example password",
                   "confirm_password": "A new private example password"}
        await asyncio.sleep(1.05)
        self.assertEqual(await send("/account/password", changed | {"current_password": "wrong"}), 403)
        await asyncio.sleep(1.05)
        self.assertEqual(await send("/account/password", changed), 200)
        self.assertEqual((await get("/account"))["display_name"], "New Name")
        async with self.client.post(self.base + "/logout", headers=self.origin, ssl=self.client_tls,
                                    allow_redirects=False) as response:
            self.assertEqual(response.status, 303)
        await asyncio.sleep(1.05)
        await self.login({"username": payload["username"], "password": payload["password"]}, expected=401)
        await asyncio.sleep(1.05)
        await self.login({"username": payload["username"], "password": changed["password"]})
        self.assertEqual((await get("/account"))["appearance"], "minimal")
        self.assertEqual((await get("/course/ranked"))["account"], ranked["account"])

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_account_appearance_browser(self):
        from playwright.async_api import async_playwright, expect

        from time import time

        now = int(time())
        RankedState(self.store.db).create_profile(now)
        with self.store.db:
            self.store.db.execute(
                "UPDATE ranked_account SET mmr = '100000', peak = '100000', last_activity = ?", (now,),
            )
        for key in list(self.progress.exercises)[:20]:
            self.progress.validate(key, True)
        output = os.environ.get("ACADEMY_VISUAL_DIR")
        async with async_playwright() as runtime:
            browser = await runtime.chromium.launch(executable_path="/usr/bin/chromium", args=["--disable-webgl"])
            self.addAsyncCleanup(browser.close)
            page = await browser.new_page(ignore_https_errors=True, viewport={"width": 1366, "height": 768})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(self.base)
            await page.locator('[name="username"]').fill("learner")
            await page.locator('[name="password"]').fill(self.password)
            await page.get_by_role("button", name="Sign in").click()
            await expect(page.locator("#rank-name")).to_have_text("ROOT V")
            await expect(page.locator("html")).to_have_attribute("data-appearance", "immersive")
            await expect(page.locator("#rank-medal").locator("..").locator("canvas").first).to_be_visible()
            await page.evaluate("window.appearanceTest = 1")
            metrics = await page.context.new_cdp_session(page)
            await metrics.send("Performance.enable")
            cpu = {}

            async def view(name):
                await page.get_by_role("navigation", name="Academy sections").get_by_role("button", name=name).click()

            async def appearance(mode):
                await view("Settings")
                await expect(page.get_by_role("button", name="Save streak")).to_have_count(0)
                await page.get_by_role("radio", name=mode, exact=False).click()
                await expect(page.locator("#appearance-feedback")).to_have_text("Appearance saved.")
                await expect(page.locator("html")).to_have_attribute("data-appearance", mode.lower())
                self.assertEqual(await page.evaluate("window.appearanceTest"), 1)

            async def screenshot(name):
                if output:
                    await page.screenshot(path=Path(output) / f"experience-{name}.png")

            for mode in ("Immersive", "Standard", "Minimal"):
                if mode != "Immersive":
                    await appearance(mode)
                await view("Overview")
                await expect(page.locator("#rank-mmr")).to_have_text("100,000 MMR")
                if mode == "Minimal":
                    await expect(page.locator("#rank-medal")).to_be_hidden()
                else:
                    await expect(page.locator("#rank-medal")).to_be_visible()
                if mode != "Immersive":
                    await expect(page.locator("rank-medal-visual canvas, .outline-electricity")).to_have_count(0)
                def task_duration(values):
                    return next(item["value"] for item in values["metrics"] if item["name"] == "TaskDuration")
                begin = task_duration(await metrics.send("Performance.getMetrics"))
                await asyncio.sleep(1)
                cpu[mode] = round(task_duration(await metrics.send("Performance.getMetrics")) - begin, 4)
                await screenshot(f"overview-{mode.lower()}")
                await view("Workspace")
                skull = page.get_by_role("button", name="Hardcore", exact=True)
                await expect(skull).to_have_attribute("aria-pressed", "false")
                await skull.click()
                await page.get_by_role("dialog").get_by_role("button", name="Enable Hardcore").click()
                await expect(skull).to_have_attribute("aria-pressed", "true")
                await expect(skull.locator(".hardcore-state-label")).to_have_text("Enabled")
                await expect(skull.locator("canvas")).to_have_count(1 if mode == "Immersive" else 0)
                if mode == "Minimal":
                    await expect(skull.locator("img")).to_be_hidden()
                if mode == "Standard":
                    await expect(skull.locator("img")).to_be_visible()
                await screenshot(f"workspace-{mode.lower()}")
                await skull.click()
                await expect(skull).to_have_attribute("aria-pressed", "false")
            if output:
                (Path(output) / "appearance-cpu.json").write_text(json.dumps(cpu))

            await page.get_by_role("button", name="Start attempt", exact=True).click()
            await expect(page.locator("#workspace-abandon")).to_be_visible()
            before = await (await page.request.get(self.base + "/course/ranked")).json()
            self.assertIsNotNone(before["attempt"])
            for mode in ("Standard", "Immersive", "Minimal"):
                await appearance(mode)
                after = await (await page.request.get(self.base + "/course/ranked")).json()
                for field in ("account", "attempt", "workspace"):
                    self.assertEqual(before[field], after[field])
            await view("Workspace")
            await expect(page.locator("#status")).to_have_text("Connected to Bash")
            await expect(page.locator("#terminal-panel")).to_be_in_viewport()
            await expect(page.locator(".brand-mark")).to_have_attribute("src", "/assets/tux.png")
            await expect(page.locator(".exercise-body")).to_have_css("font-size", "13px")
            await view("Progress")
            await expect(page.locator("#progress-rank")).to_contain_text("100,000 MMR")
            await expect(page.locator("#progress-rank img")).to_be_hidden()
            await view("Settings")
            await page.get_by_label("Display name").fill("Case Reviewer")
            await page.get_by_role("button", name="Save display name").click()
            await expect(page.get_by_text("Display name saved.")).to_be_visible()
            await screenshot("settings-1366")
            await page.set_viewport_size({"width": 1920, "height": 1080})
            await screenshot("settings-1920")
            await view("Workspace")
            await expect(page.locator("#workspace-abandon")).to_have_attribute("aria-disabled", "false")
            await page.evaluate("""() => {
                window.navigationTitle = document.querySelector('#exercise-title').firstChild;
                window.navigationTerminal = document.querySelector('.xterm');
            }""")
            requests = []
            page.on("request", lambda request: requests.append(request.url))
            navigation_metrics = await page.context.new_cdp_session(page)
            await navigation_metrics.send("Performance.enable")
            before_navigation = await navigation_metrics.send("Performance.getMetrics")
            await view("Workspace")
            await view("Progress")
            await view("Learning Path")
            await view("Overview")
            await view("Settings")
            await view("Workspace")
            await expect(page.locator("#attempt-state")).to_contain_text("Attempt in progress")
            self.assertFalse(any("/lesson" in url or "/study" in url for url in requests))
            after_navigation = await navigation_metrics.send("Performance.getMetrics")
            if output:
                Path(output, "navigation-metrics.json").write_text(json.dumps({
                    "before": before_navigation["metrics"], "after": after_navigation["metrics"],
                    "requests": requests,
                }))
            self.assertTrue(await page.evaluate("""() =>
                navigationTitle === document.querySelector('#exercise-title').firstChild &&
                navigationTerminal === document.querySelector('.xterm')
            """))
            await view("Overview")
            with self.store.db:
                self.store.db.execute("UPDATE ranked_attempt SET deadline = ? WHERE result IS NULL", (now - 1,))
            await view("Workspace")
            await expect(page.locator("#attempt-state")).to_contain_text("Time expired")
            await expect(page.get_by_role("button", name="Validate", exact=True)).to_be_enabled()
            await view("Settings")
            count = sum("/lesson" in url for url in requests)
            await view("Workspace")
            await expect(page.locator("#attempt-state")).to_contain_text("Time expired")
            self.assertEqual(sum("/lesson" in url for url in requests), count)
            self.assertFalse(errors)

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_workspace_hardcore_browser(self):
        from playwright.async_api import async_playwright, expect

        ordered = list(self.progress.exercises)
        for key in ordered[:20]:
            self.progress.validate(key, True)
        first, second = ordered[20:22]
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path="/usr/bin/chromium")
            try:
                page = await browser.new_page(ignore_https_errors=True, viewport={"width": 1366, "height": 768})
                await page.goto(self.base)
                await page.get_by_label("Username").fill("learner")
                await page.locator('[name="password"]').fill(self.password)
                await page.get_by_role("button", name="Sign in").click()
                await page.get_by_role("button", name="Continue learning").click()
                skull = page.get_by_role("button", name="Hardcore", exact=True)
                await expect(skull).to_have_attribute("aria-pressed", "false")
                await expect(skull.locator("canvas")).to_have_count(0)
                await reveal_auto(page)
                for switch, tooltip, text in (
                    ("Auto-start", "#auto-start-tip", "Start the countdown"),
                    ("Auto-next", "#auto-next-tip", "Open the next exercise"),
                ):
                    await page.get_by_role("switch", name=switch).hover()
                    await expect(page.locator(tooltip)).to_be_visible()
                    await expect(page.locator(tooltip)).to_contain_text(text)
                await page.locator("#exercise-tab").click()
                await expect(page.locator("#workspace-auto")).not_to_have_attribute("open", "")
                await skull.hover()
                await expect(page.locator("#hardcore-tip")).to_contain_text("×2.2")
                await expect(page.locator("#hardcore-tip")).to_be_visible()
                if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                    await page.screenshot(path=Path(output) / "workspace-hardcore-off.png")
                terminal = page.locator("#terminal-panel")
                geometry = await terminal.bounding_box()
                await skull.focus()
                await page.keyboard.press("Space")
                dialog = page.get_by_role("dialog", name="Enable Hardcore?")
                await expect(dialog).to_be_visible()
                penalties = (await (await page.request.get(self.base + f"/course/ranked?exercise={first}")).json())[
                    "hardcore_penalties"]
                await expect(dialog).to_contain_text(f'{penalties["expiry"]:,} MMR')
                await expect(dialog).to_contain_text(f'{penalties["abandon"]:,} MMR')
                await expect(dialog).to_contain_text("0 MMR")
                if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                    await page.screenshot(path=Path(output) / "workspace-hardcore-confirm.png")
                self.assertFalse((await (await page.request.get(self.base + "/course/ranked")).json())["workspace"]["hardcore"])
                await dialog.get_by_role("button", name="Cancel").click()
                await expect(skull).to_have_attribute("aria-pressed", "false")
                await expect(skull).to_have_attribute("aria-disabled", "false")
                await skull.click()
                await dialog.get_by_role("button", name="Enable Hardcore").click()
                await expect(skull).to_have_attribute("aria-pressed", "true")
                await expect(skull.locator("canvas")).to_have_count(1)
                self.assertEqual(await terminal.bounding_box(), geometry)
                await page.wait_for_function("""() => {
                    const canvas = document.querySelector("#workspace-hardcore canvas");
                    const context = canvas.getContext("2d");
                    const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
                    return canvas.height <= 192 && pixels.some((byte, index) => index % 4 === 3 && byte > 90);
                }""")
                await page.emulate_media(reduced_motion="reduce")
                await expect(skull.locator("canvas")).to_have_count(0)
                await page.emulate_media(reduced_motion="no-preference")
                await expect(skull.locator("canvas")).to_have_count(1)
                await skull.click()
                await expect(skull).to_have_attribute("aria-pressed", "false")
                await expect(skull.locator("canvas")).to_have_count(0)
                self.assertFalse((await (await page.request.get(self.base + "/course/ranked")).json())["workspace"]["hardcore"])
                await skull.click()
                await expect(dialog).to_be_visible()
                await dialog.get_by_role("button", name="Enable Hardcore").click()
                await expect(skull).to_have_attribute("aria-pressed", "true")
                await reveal_auto(page)
                for name in ("Auto-start", "Auto-next"):
                    toggle = page.get_by_role("switch", name=name)
                    await expect(toggle).to_have_attribute("aria-checked", "true")
                    await expect(toggle).to_have_attribute("aria-disabled", "true")
                await page.get_by_role("button", name="Start attempt", exact=True).click()
                await expect(page.locator("#terminal-hardcore")).to_be_visible()
                await expect(skull).to_have_attribute("aria-disabled", "true")
                await expect(skull).to_have_attribute("aria-pressed", "true")
                await skull.focus()
                await page.keyboard.press("Space")
                await expect(page.locator("#hardcore-tip")).to_contain_text("locked during a timed attempt")
                state = await (await page.request.get(self.base + "/course/ranked")).json()
                self.assertTrue(state["attempt"]["hardcore"])
                await page.keyboard.press("Escape")
                await expect(page.locator("#examples-tab")).to_be_hidden()
                await expect(page.locator("#hints-tab")).to_be_hidden()
                await page.get_by_role("tab", name="Essential Linux Skills", exact=True).click()
                await expect(page.get_by_role("heading", name="Essential Linux Skills")).to_be_visible()
                await expect(page.locator("#theory-tab")).to_be_visible()
                await page.get_by_role("tab", name="Exercise", exact=True).click()
                validate = page.get_by_role("button", name="Validate", exact=True)
                await expect(validate).to_be_enabled()
                self.assertTrue(await page.locator("#workspace-hardcore img").evaluate("""img => {
                    const art = img.getBoundingClientRect();
                    const box = img.parentElement.getBoundingClientRect();
                    return art.height >= box.height * .85 && art.top >= box.top &&
                        art.left >= box.left && art.right <= box.right && art.bottom <= box.bottom;
                }"""))
                if output := os.environ.get("ACADEMY_VISUAL_DIR"):
                    for width, height in ((1366, 768), (1920, 1080)):
                        await page.set_viewport_size({"width": width, "height": height})
                        await page.mouse.move(width - 10, height - 10)
                        await page.locator("#exercise-tab").focus()
                        await page.screenshot(path=Path(output) / f"workspace-hardcore-{width}.png")
                for index, key in enumerate((first, second)):
                    title = self.progress.exercises[key]["title"]
                    await expect(page.locator("#exercise-title")).to_have_text(title)
                    await expect(validate).to_be_enabled()
                    Path(await page.locator("#exercise-path").text_content()).write_text(
                        self.progress.exercises[key]["expected"])
                    if index:
                        await page.get_by_role("button", name="Finish & Exit", exact=True).click()
                    await reveal_auto(page)
                    auto_start = page.get_by_role("switch", name="Auto-start")
                    await auto_start.focus()
                    tooltip = page.locator("#auto-start-tip")
                    await expect(tooltip).to_be_visible()
                    self.assertTrue(await tooltip.evaluate("""tip => {
                        const menu = tip.closest(".workspace-auto-options").getBoundingClientRect();
                        const panel = tip.closest("#lesson-side").getBoundingClientRect();
                        const bounds = tip.getBoundingClientRect();
                        return bounds.top >= panel.top && bounds.bottom <= menu.top &&
                            getComputedStyle(tip).pointerEvents === "none";
                    }"""))
                    await page.keyboard.press("Escape")
                    await expect(tooltip).to_be_hidden()
                    await validate.click()
                await expect(page.locator('[data-view="workspace"]')).to_have_attribute("aria-current", "page")
                await expect(page.locator("#exercise-state")).to_have_text("Complete")
                status = self.base + "/course/ranked"
                final = await (await page.request.get(status)).json()
                self.assertIsNone(final["attempt"])
                self.assertEqual(final["account"]["streak"], 2)
                self.assertFalse(final["workspace"]["hardcore"])
                self.assertFalse(final["workspace"]["effective_auto_start"] or final["workspace"]["effective_auto_next"])
                await page.get_by_role("button", name="Next exercise", exact=True).click()
                await expect(page.get_by_role("button", name="Start attempt", exact=True)).to_be_visible()
                self.assertIsNone((await (await page.request.get(status)).json())["attempt"])
                self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM ranked_attempt").fetchone(), (2,))
            finally:
                await browser.close()

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_universal_browser(self):
        from playwright.async_api import async_playwright, expect

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path="/usr/bin/chromium")
            try:
                context = await browser.new_context(ignore_https_errors=True, reduced_motion="reduce")
                page = await context.new_page()
                navigation = page.get_by_role("navigation", name="Academy sections")
                output = os.environ.get("ACADEMY_VISUAL_DIR")

                async def capture(view):
                    for width, height in ((1366, 768), (1920, 1080)):
                        await page.set_viewport_size({"width": width, "height": height})
                        self.assertTrue(await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"))
                        if output:
                            await page.screenshot(path=Path(output) / f"universal-{view}-{width}.png")

                await page.goto(self.base)
                await page.get_by_label("Username").fill("learner")
                await page.locator('[name="password"]').fill(self.password)
                await page.get_by_role("button", name="Sign in").click()
                await expect(page.locator("#rank-name")).to_have_text("Initiate I")
                await expect(page.locator("#rank-mmr")).to_have_text("0 MMR")
                philosophy = page.locator("#overview-philosophy")
                await expect(philosophy.locator("p")).to_have_count(5)
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    await philosophy.scroll_into_view_if_needed()
                    if output:
                        await page.screenshot(path=Path(output) / f"essential-overview-{width}.png")
                await page.evaluate("window.scrollTo(0, 0)")
                await capture("overview")
                await navigation.get_by_role("button", name="Learning Path", exact=True).click()
                await expect(page.get_by_role("heading", name="Learning Path", exact=True)).to_be_visible()
                await capture("learning-path")
                await navigation.get_by_role("button", name="Settings", exact=True).click()
                await expect(page.get_by_role("slider", name="Font size")).to_be_visible()
                await expect(page.get_by_role("button", name="Activate Ranked Mode")).to_have_count(0)
                await expect(page.get_by_role("button", name="Save MMR")).to_have_count(0)
                await capture("settings")
                await navigation.get_by_role("button", name="Workspace", exact=True).click()
                skills = page.get_by_role("tab", name="Essential Linux Skills", exact=True)
                await page.get_by_role("tab", name="Exercise", exact=True).focus()
                await page.keyboard.press("End")
                await expect(skills).to_be_focused()
                await expect(skills).to_have_attribute("aria-selected", "true")
                await expect(page.locator("#skills-panel details")).to_have_count(7)
                self.assertEqual(await philosophy.locator("p").all_text_contents(),
                                 await page.locator("#skills-philosophy p").all_text_contents())
                self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM ranked_attempt").fetchone(), (0,))
                await capture("essential-skills")
                await page.get_by_text("Documentation & Help", exact=True).click()
                await expect(page.get_by_text("man 1 sort", exact=False)).to_be_visible()
                await capture("essential-documentation")
                await page.get_by_role("tab", name="Theory", exact=True).click()
                await expect(page.locator("#theory pre")).to_be_visible()
                await page.get_by_role("tab", name="Examples", exact=True).click()
                await expect(page.locator("#examples pre").first).to_be_visible()
                await page.get_by_role("tab", name="Exercise", exact=True).click()
                await reveal_auto(page)
                await expect(page.get_by_role("switch", name="Auto-start")).to_have_attribute("aria-checked", "false")
                await expect(page.get_by_role("switch", name="Auto-next")).to_have_attribute("aria-checked", "false")
                await expect(page.get_by_role("button", name="Validate", exact=True)).to_be_disabled()
                await capture("workspace-ready")
                await reveal_auto(page)
                for setting in ("Auto-start", "Auto-next"):
                    await page.get_by_role("switch", name=setting).click()
                await page.get_by_role("button", name="Finish & Exit", exact=True).click()
                await expect(page.get_by_text("Session finished. Choose an exercise when you are ready.")).to_be_visible()
                await navigation.get_by_role("button", name="Progress", exact=True).click()
                await navigation.get_by_role("button", name="Workspace", exact=True).click()
                await page.reload()
                await expect(page.get_by_role("button", name="Start attempt", exact=True)).to_be_visible()
                await reveal_auto(page)
                for setting in ("Auto-start", "Auto-next"):
                    toggle = page.get_by_role("switch", name=setting)
                    await expect(toggle).to_have_attribute("aria-checked", "true")
                    await toggle.click()
                await page.get_by_role("button", name="Start attempt", exact=True).click()
                await expect(page.get_by_role("heading", name="Recover the site identifier")).to_be_visible()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                await expect(page.get_by_label("Exercise time")).to_be_visible()
                status_path = self.base + "/course/ranked?exercise=site-record"
                original = (await (await page.request.get(status_path)).json())["selected"]
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.type("ACADEMY_SKILLS_TEST=retained")
                await page.keyboard.press("Enter")
                geometry = await page.locator(".terminal-panel").bounding_box()
                await skills.click()
                for summary in await page.locator("#skills-panel summary").all():
                    if not await summary.evaluate("item => item.parentElement.open"):
                        await summary.click()
                await page.locator("#skills-panel").evaluate("panel => { panel.scrollTop = panel.scrollHeight; }")
                self.assertGreater(await page.locator("#skills-panel").evaluate("panel => panel.scrollTop"), 0)
                self.assertEqual(await page.locator(".terminal-panel").bounding_box(), geometry)
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.type('printf "%s%s\\n" "$ACADEMY_SKILLS_TEST" SESSION')
                await page.keyboard.press("Enter")
                await expect(page.locator(".xterm-rows")).to_contain_text("retainedSESSION")
                self.assertEqual((await (await page.request.get(status_path)).json())["selected"], original)
                await capture("essential-skills-long")
                await page.reload()
                await expect(page.get_by_role("button", name="Validate", exact=True)).to_be_enabled()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.type("exit")
                await page.keyboard.press("Enter")
                await expect(page.locator("#status")).to_have_text("Disconnected")
                await page.get_by_role("button", name="Reconnect").click()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                self.assertEqual((await (await page.request.get(status_path)).json())["selected"], original)
                await page.close()
                page = await context.new_page()
                navigation = page.get_by_role("navigation", name="Academy sections")
                await page.goto(self.base + "/#workspace")
                await expect(page.get_by_role("button", name="Validate", exact=True)).to_be_enabled()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                self.assertEqual((await (await page.request.get(status_path)).json())["selected"], original)
                await page.get_by_role("button", name="Abandon attempt").focus()
                await expect(page.get_by_role("tooltip").filter(has_text="270 MMR")).to_be_visible()
                await page.keyboard.press("Escape")
                await expect(page.get_by_role("tooltip").filter(has_text="270 MMR")).to_be_hidden()
                await page.get_by_role("button", name="Abandon attempt").click()
                dialog = page.get_by_role("dialog", name="Abandon attempt?")
                await expect(dialog).to_contain_text("will lose 0 MMR")
                await capture("workspace-abandon")
                await dialog.get_by_role("button", name="Cancel").click()
                await expect(page.get_by_role("button", name="Validate", exact=True)).to_be_enabled()
                await page.get_by_role("tab", name="Hints", exact=True).click()
                await page.get_by_role("button", name="Next hint", exact=True).click()
                await expect(page.locator("#hints-output li")).to_have_count(1)
                await page.get_by_role("tab", name="Exercise", exact=True).click()
                await reveal_auto(page)
                await page.get_by_role("switch", name="Auto-next").click()
                await expect(page.get_by_role("switch", name="Auto-next")).to_have_attribute("aria-checked", "true")
                await page.get_by_role("button", name="Finish & Exit", exact=True).click()
                await expect(page.get_by_role("button", name="Cancel exit")).to_have_attribute("aria-pressed", "true")
                await capture("workspace-finish")
                await page.get_by_role("button", name="Cancel exit", exact=True).click()
                await page.mouse.move(10, 110)
                await page.locator("#exercise-path").focus()
                await capture("workspace")
                site = self.progress.exercises["site-record"]
                source = shlex.quote(str(site["native_input"] / ".site-record"))
                target = Path(await page.locator("#exercise-path").text_content())
                self.assertNotEqual(target, site["native_work"] / site["artifact"])
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.type(f"cp {source} {shlex.quote(str(target))}")
                await page.keyboard.press("Enter")
                async with asyncio.timeout(5):
                    while not target.is_file():
                        await asyncio.sleep(.05)
                await page.get_by_role("button", name="Validate", exact=True).click()
                await expect(page.locator("#auto-advance-note")).to_be_visible()
                await page.get_by_role("button", name="Finish & Exit", exact=True).click()
                await expect(page.locator('[data-view="workspace"]')).to_have_attribute("aria-current", "page")
                await expect(page.locator("#exercise-state")).to_have_text("Complete")
                await page.wait_for_timeout(2500)
                self.assertIsNone((await (await page.request.get(status_path)).json())["attempt"])
                self.assertFalse(target.exists())
                await navigation.get_by_role("button", name="Learning Path", exact=True).click()
                disclosure = page.locator('[aria-controls="path-activities-shell-terminal"]')
                if await disclosure.get_attribute("aria-expanded") == "false":
                    await disclosure.click()
                await page.get_by_role("button", name="Revisit · Recover the site identifier", exact=True).click()
                await expect(page.locator("#exercise-state")).to_have_text("Complete")
                await expect(page.get_by_role("button", name="Reset output", exact=True)).to_be_enabled()
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.type(f"set -C; cat -- {source} > {shlex.quote(str(target))}")
                await page.keyboard.press("Enter")
                async with asyncio.timeout(5):
                    while not target.is_file():
                        await asyncio.sleep(.05)
                await page.get_by_role("button", name="Validate", exact=True).click()
                await expect(page.get_by_text("Practice verified.", exact=True)).to_be_visible()
                self.assertFalse(target.exists())
                await capture("workspace-practice")
                await navigation.get_by_role("button", name="Progress", exact=True).click()
                await expect(page.locator("#progress-rank")).to_contain_text("200 MMR")
                await page.get_by_role("tab", name="Exercise History").click()
                await expect(page.get_by_role("cell", name="200 (+200)")).to_be_visible()
                await expect(page.get_by_role("cell", name="1", exact=True)).to_be_visible()
                await page.get_by_role("button", name="Recover the site identifier", exact=True).click()
                await expect(page.get_by_text("Successful validations", exact=True)).to_be_visible()
                await capture("progress")
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    header = await navigation.bounding_box()
                    for view in ("Workspace", "Overview", "Progress", "Learning Path", "Workspace"):
                        await navigation.get_by_role("button", name=view, exact=True).click()
                        current = await navigation.bounding_box()
                        self.assertAlmostEqual(current["x"], header["x"], delta=1)
                        if view == "Workspace":
                            self.assertTrue(await page.evaluate("document.scrollingElement.scrollHeight <= innerHeight"))
            finally:
                await browser.close()

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_enterprise_curriculum_browser(self):
        from playwright.async_api import async_playwright, expect

        key = "ops-cpu-topology"
        title = self.progress.exercises[key]["title"]
        output = os.environ.get("ACADEMY_VISUAL_DIR")
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path="/usr/bin/chromium")
            self.addAsyncCleanup(browser.close)
            page = await browser.new_page(ignore_https_errors=True, reduced_motion="reduce")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(self.base)
            await page.get_by_label("Username", exact=True).fill("learner")
            await page.get_by_label("Password", exact=True).fill(self.password)
            await page.get_by_role("button", name="Sign in", exact=True).click()
            await page.get_by_role("button", name="Learning Path", exact=True).click()
            await expect(page.locator("#path-stages button")).to_have_count(8)
            await expect(page.locator(".career-card")).to_have_attribute("data-kind", "hire")
            await expect(page.locator(".career-card h3")).to_have_text("Welcome aboard, learner.")
            await expect(page.locator(".career-card img")).to_be_visible()
            for width, height in ((1366, 768), (1920, 1080)):
                await page.set_viewport_size({"width": width, "height": height})
                await page.evaluate("window.scrollTo(0, 0)")
                columns = await page.locator(".path-layout").evaluate(
                    "(grid) => [...grid.children].map(column => column.getBoundingClientRect().top)"
                )
                self.assertLessEqual(max(columns) - min(columns), 1)
                self.assertLess(columns[0], 165)
                if output:
                    await page.screenshot(path=Path(output) / f"experience-path-{width}.png")
            if output:
                await page.locator(".career-card").screenshot(path=Path(output) / "career-hiring-card.png")
            stage = page.locator("#path-stages button").filter(has_text="Chapter 5")
            await stage.focus()
            await page.keyboard.press("Enter")
            await expect(stage).to_have_attribute("aria-pressed", "true")
            await expect(stage).to_contain_text("Locked")
            await expect(page.get_by_text("0 / 98 activities complete", exact=True)).to_be_visible()
            await expect(page.locator(".path-unit")).to_have_count(17)
            await page.get_by_role("button", name="View unit outline").click()
            await expect(page.locator(".path-unit").first.locator(".path-activity button").first).to_be_disabled()
            locked = await page.request.get(self.base + f"/course/{key}/lesson")
            self.assertEqual(locked.status, 403)
            for width, height in ((1366, 768), (1920, 1080)):
                await page.set_viewport_size({"width": width, "height": height})
                self.assertTrue(await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"))
                if output:
                    await page.screenshot(path=Path(output) / f"enterprise-path-{width}.png")

            for prior in self.progress.exercises:
                if prior == key:
                    break
                self.progress.validate(prior, True)
            await page.reload()
            await page.get_by_role("button", name="Learning Path", exact=True).click()
            await stage.click()
            await expect(page.locator(".career-card")).to_have_attribute("data-kind", "promotion")
            await expect(page.locator(".career-card")).to_contain_text("Junior Linux Administrator")
            await expect(stage).to_contain_text("Current role")
            unit = page.locator(".path-unit").filter(has=page.get_by_role("heading", name="Hardware and operating system"))
            await unit.get_by_role("button", name="View activities").click()
            if output:
                await page.locator(".career-card").screenshot(path=Path(output) / "career-promotion-card.png")
            await unit.get_by_role("button", name=f"Open activity · {title}").click()
            await page.get_by_role("button", name="Start attempt", exact=True).click()
            await expect(page.locator("#status")).to_have_text("Connected to Bash")
            await expect(page.locator("#workspace-lesson")).to_have_text(
                "Chapter 5 · Linux Systems Administrator · Hardware and operating system")
            await expect(page.locator("#exercise-context")).to_contain_text("A scheduling change needs a physical-core count.")
            await page.get_by_role("tab", name="Examples", exact=True).click()
            await expect(page.locator("#examples pre").first).to_be_visible()
            await page.get_by_role("tab", name="Exercise", exact=True).click()
            for width, height in ((1366, 768), (1920, 1080)):
                await page.set_viewport_size({"width": width, "height": height})
                self.assertTrue(await page.evaluate("document.scrollingElement.scrollHeight <= innerHeight"))
                if output:
                    await page.screenshot(path=Path(output) / f"enterprise-workspace-{width}.png")
            source = self.progress.exercises[key]["native_input"] / "observation.txt"
            destination = await page.locator("#exercise-path").text_content()
            command = f"awk '$4==\"yes\" && !seen[$2,$3]++ {{n++}} END {{print n}}' {shlex.quote(str(source))} > {shlex.quote(destination)}"
            await page.locator(".xterm-helper-textarea").focus()
            await page.keyboard.type(command)
            await page.keyboard.press("Enter")
            for _ in range(30):
                if Path(destination).is_file():
                    break
                await asyncio.sleep(.05)
            await page.get_by_role("button", name="Validate", exact=True).click()
            await expect(page.locator("#exercise-state")).to_have_text("Complete")
            self.assertFalse(Path(destination).exists())
            self.assertIn(key, self.progress.completed())
            self.assertEqual(errors, [])

    async def test_ranked_protected_backfill(self):
        # Model an account granted later access before an early activity was added.
        current, successor = "field-line-endings", "field-normalize"
        for key in self.progress.exercises:
            if key == current:
                break
            if key != BACKFILL:
                self.progress.validate(key, True)
        self.progress.grant("activity", (current,))
        self.store.db.commit()
        await self.login()
        overview = await self.workspace_api("?view=summary")
        revision = overview["catalog_revision"]
        self.assertEqual(overview["next_required"], BACKFILL)
        self.assertEqual(overview["learner_name"], "learner")
        await self.workspace_api(f"/{successor}/lesson", expected=403)
        await self.workspace_api(f"/{current}/workspace", {})
        await self.workspace_api("/workspace", {"exercise": current, "hardcore": "true"})
        started = await self.workspace_api(f"/ranked/{current}/start", {})
        self.assertEqual(started["attempt"]["hardcore"], 1)
        study = await self.workspace_api(f"/{current}/next-study?revision={revision}")
        self.assertEqual(study["activity"], BACKFILL)
        await self.workspace_api(f"/{current}/next-study?revision=stale", expected=409)
        state = await self.solve_timed(current)
        self.assertEqual(state["advance_to"], BACKFILL)
        await self.workspace_api(f"/{BACKFILL}/workspace", {"advance": "stale"}, expected=409)
        held = await self.workspace_api(f"/{BACKFILL}/workspace", {"advance": state["advance"]})
        self.assertTrue(held["hardcore"])
        self.assertIsNone(held["advance"])
        status = await self.workspace_api(f"/ranked?exercise={BACKFILL}")
        self.assertTrue(status["protected_wait"])
        self.assertFalse(status["hardcore_available"])
        self.assertIsNone(status["attempt"])
        self.assertEqual(status["account"]["streak"], 1)
        await self.workspace_api(f"/ranked/{BACKFILL}/start", {"hardcore": "false"}, expected=400)
        await self.workspace_api(f"/{BACKFILL}/workspace", {"advance": state["advance"]}, expected=409)
        await self.workspace_api("/workspace", {"exercise": BACKFILL, "finish": "true"})
        self.assertEqual((await self.workspace_api("/ranked"))["account"]["streak"], 1)
        standard = await self.workspace_api(f"/ranked/{BACKFILL}/start", {})
        self.assertEqual(standard["attempt"]["deadline"] - standard["attempt"]["started"], 300)
        self.assertEqual(standard["attempt"]["hardcore"], 0)

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_interface_guides_browser(self):
        from playwright.async_api import async_playwright, expect

        address = "jacnixlat@outlook.com"
        output = os.environ.get("ACADEMY_INTERFACE_VISUAL_DIR")
        async with async_playwright() as runtime:
            browser = await runtime.chromium.launch(executable_path="/usr/bin/chromium")
            self.addAsyncCleanup(browser.close)
            context = await browser.new_context(ignore_https_errors=True, reduced_motion="reduce",
                                                permissions=["clipboard-read", "clipboard-write"])
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(self.base)
            await page.get_by_label("Username").fill("learner")
            await page.get_by_label("Password", exact=True).fill(self.password)
            await page.get_by_role("button", name="Sign in").click()
            nav = page.get_by_role("navigation", name="Academy sections")

            async def capture(name, full_page=False):
                self.assertTrue(await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"))
                if output:
                    if full_page:
                        await page.evaluate("window.scrollTo(0, 0)")
                    width = page.viewport_size["width"]
                    await page.screenshot(path=Path(output) / f"{name}-{width}.png", full_page=full_page)

            async def verify_challenge_width():
                active = page.locator('[data-panel="challenges"] [role="tabpanel"]:not([hidden])')
                self.assertTrue(await active.evaluate("""panel => {
                  const {left, right} = panel.getBoundingClientRect();
                  const frame = panel.closest("main").getBoundingClientRect();
                  return left - frame.left === 16 && frame.right - right === 16;
                }"""))

            async def verify_settings_scroll():
                rail = page.get_by_role("navigation", name="Settings sections")
                await page.evaluate("window.scrollTo(0, 0)")
                await page.get_by_text("Change password", exact=True).press("Enter")
                self.assertTrue(await page.evaluate("document.scrollingElement.scrollHeight > innerHeight + 120"))
                await page.evaluate("window.scrollTo(0, 100)")
                pinned_top = (await rail.bounding_box())["y"]
                await page.evaluate("window.scrollTo(0, document.scrollingElement.scrollHeight)")
                self.assertGreater(await page.evaluate("scrollY"), 120)
                self.assertAlmostEqual((await rail.bounding_box())["y"], pinned_top, delta=1)
                self.assertGreater(pinned_top, (await page.locator(".app-header").bounding_box())["height"])
                await rail.get_by_role("link", name="Account").press("Enter")
                await expect(page.get_by_role("heading", name="Account", exact=True)).to_be_in_viewport()
                await page.get_by_text("Change password", exact=True).press("Enter")

            for width, height in ((1366, 768), (1920, 1080)):
                await page.set_viewport_size({"width": width, "height": height})
                await nav.get_by_role("button", name="Overview").click()
                await expect(page.locator("#rank-ladder li")).to_have_count(8)
                await expect(page.get_by_role("heading", name="Reviews", exact=True)).to_have_count(0)
                await expect(page.get_by_text("About Academy", exact=True)).to_be_visible()
                await expect(page.get_by_role("heading", name="Study habits in Bash")).to_be_visible()
                await expect(page.locator("#overview-philosophy > p:last-child")).to_be_visible()
                await capture("overview", full_page=True)

                await page.get_by_role("link", name="Rapid Fire", exact=True).press("Enter")
                await expect(page.get_by_role("tab", name="Rapid Fire")).to_be_focused()
                guide = page.get_by_text("How rounds work", exact=True)
                await guide.press("Enter")
                await expect(page.get_by_text("What you reinforce", exact=True)).to_be_visible()
                await verify_challenge_width()
                await capture("rapid-fire", full_page=True)

                for tab in ("Achievements", "Inventory"):
                    await page.get_by_role("tab", name=tab).click()
                    await page.get_by_text("How Streak Shields work", exact=True).press("Enter")
                    await expect(page.get_by_text("When the counter resets", exact=True)).to_be_visible()
                    await expect(page.get_by_text("36+", exact=True)).to_be_visible()
                    await verify_challenge_width()
                    await capture(tab.lower(), full_page=True)
                for tab in ("Daily Challenges", "Rewards"):
                    await page.get_by_role("tab", name=tab).click()
                    await expect(page.locator("#reward-content")).to_have_attribute("aria-busy", "false")
                    await verify_challenge_width()
                    await capture(tab.lower().replace(" ", "-"))

                await nav.get_by_role("button", name="Settings").click()
                await capture("settings")
                if height == 768:
                    await verify_settings_scroll()

                await nav.get_by_role("button", name="Support").click()
                email = page.get_by_role("link", name=address)
                await expect(email).to_have_attribute("href", f"mailto:{address}")
                await page.get_by_role("button", name="Copy email address").press("Enter")
                await expect(page.get_by_text("Email address copied.")).to_be_visible()
                self.assertEqual(await page.evaluate("navigator.clipboard.readText()"), address)
                await capture("support", full_page=True)

            for width, height in ((1366, 768), (1920, 1080)):
                await page.set_viewport_size({"width": width, "height": height})
                await nav.get_by_role("button", name="Workspace").click()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                if width == 1366:
                    await page.get_by_role("button", name="Start attempt").click()
                await page.get_by_role("tab", name="Exercise", exact=True).click()
                await expect(page.get_by_role("heading", name="Context", exact=True)).to_be_visible()
                await expect(page.get_by_role("heading", name="Expected Output")).to_be_visible()
                colors = await page.locator(".exercise-section h3").evaluate_all("""headings =>
                  headings.map(h => getComputedStyle(h).color)""")
                self.assertLessEqual(len(set(colors[:-1])), 2)
                self.assertEqual(colors[-1], await page.locator(".exercise-paths h3").evaluate(
                    "h => getComputedStyle(h.parentElement).color"))
                self.assertTrue(await page.locator("#exercise-path").evaluate("""el => {
                  const [red, green, blue] = getComputedStyle(el).color.match(/[0-9]+/g);
                  return red === green && green === blue;
                }"""))
                for control, label in (('[data-operation="validate"]', "span:last-child"),
                                       ("#workspace-auto summary", None)):
                    action = page.locator(control)
                    box = await action.bounding_box()
                    if label:
                        text = await action.locator(label).bounding_box()
                    else:
                        text = await action.evaluate("""el => {
                          const range = document.createRange();
                          range.selectNodeContents(el);
                          const {x, y, width, height} = range.getBoundingClientRect();
                          return {x, y, width, height};
                        }""")
                    for axis, size in (("x", "width"), ("y", "height")):
                        self.assertAlmostEqual(box[axis] + box[size] / 2,
                                               text[axis] + text[size] / 2, delta=1.5)
                await capture("workspace")
                await page.locator("#workspace-auto summary").press("Enter")
                await expect(page.get_by_role("switch", name="Auto-start")).to_be_visible()
                await page.keyboard.press("Escape")
                await expect(page.get_by_role("switch", name="Auto-start")).to_be_hidden()
            self.assertEqual(errors, [])

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_overview_and_learning_path_browser(self):
        from playwright.async_api import async_playwright, expect
        from time import time

        from academy.ranked_rules import THRESHOLDS

        now = int(time())
        self.admin_ranked.create_profile(now)
        required = list(self.admin_progress.exercises)
        for key in required[:45]:
            self.admin_progress.validate(key, True)
        with self.admin_progress.db:
            self.admin_progress.db.execute(
                "UPDATE ranked_account SET mmr = '88000', peak = '95000', last_activity = ?", (now,))
            self.admin_progress.db.execute("UPDATE workspace_session SET auto_start = 1, auto_next = 1")

        output = os.environ.get("ACADEMY_PHASE3_VISUAL_DIR")
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path="/usr/bin/chromium",
                args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
            self.addAsyncCleanup(browser.close)
            page = await browser.new_page(ignore_https_errors=True, viewport={"width": 1366, "height": 768})
            browser_errors = []
            page.on("pageerror", lambda error: browser_errors.append(str(error)))
            nav = page.get_by_role("navigation", name="Academy sections")
            stages = page.get_by_role("navigation", name="Curriculum areas")
            preview = page.locator("#rank-preview")
            self.assertEqual((await page.request.get(self.base + "/course/ranked/guide")).status, 401)

            async def capture(name):
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    self.assertTrue(await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"))
                    if await stages.is_visible():
                        self.assertTrue(await stages.locator("button").evaluate_all("""buttons =>
                            buttons.every(button => {
                              const title = button.querySelector(".stage-name").getBoundingClientRect();
                              const count = button.querySelector(".stage-count").getBoundingClientRect();
                              return title.right <= count.left && count.right <= button.getBoundingClientRect().right;
                            })"""))
                    await page.mouse.move(width - 4, height - 4)
                    if output:
                        await page.screenshot(path=Path(output) / f"{name}-{width}.png")
                        if name in ("overview-existing", "path-existing"):
                            await page.screenshot(path=Path(output) / f"{name}-full-{width}.png", full_page=True)

            async def sign_in(username, password):
                await page.goto(self.base)
                await page.get_by_label("Username").fill(username)
                await page.get_by_label("Password", exact=True).fill(password)
                await page.get_by_role("button", name="Sign in").click()
                await expect(page.locator("#overview-guide")).to_be_visible()

            await sign_in("learner", self.password)
            await expect(page.locator("#rank-name")).to_have_text("Initiate I")
            await expect(page.locator("#global-count")).to_contain_text("0 of 385")
            thresholds = await page.locator("#rank-ladder li").evaluate_all(
                "rows => rows.map(row => Number(row.dataset.minimum))")
            self.assertEqual(tuple(thresholds), THRESHOLDS[::5])
            await expect(page.locator("#rank-ladder .rank-tier")).to_have_count(8)
            await page.set_viewport_size({"width": 1920, "height": 1080})
            medals = page.locator("#rank-ladder button")
            await expect(medals).to_have_count(8)
            for index, medal in enumerate(await medals.all()):
                await medal.hover()
                await expect(preview).to_be_visible()
                visual = preview.locator("rank-medal-visual")
                await expect(visual.locator(".rank-atmosphere")).to_have_count(int(index >= 4))
                self.assertEqual(await visual.locator("img").evaluate("image => image.naturalWidth"), 768)
                account_box = await page.locator("#rank-medal").bounding_box()
                popup_box = await preview.bounding_box()
                anchor = await medal.bounding_box()
                self.assertLess(popup_box["width"], account_box["width"])
                self.assertLessEqual(popup_box["y"] + popup_box["height"], anchor["y"])
                self.assertLess(abs(popup_box["x"] + popup_box["width"] / 2 -
                                    anchor["x"] - anchor["width"] / 2), 12)
                await expect(medal.locator("..").locator("strong")).to_have_text(
                    ["Initiate", "Operator", "Sentinel", "Daemon", "Warden", "Architect", "Sovereign", "ROOT"][index])
                if index == 7:
                    await expect(visual).to_have_attribute("data-effects", "charged")
                    await expect(visual.locator(".rank-electricity")).to_have_count(1)
                    if output:
                        await page.screenshot(path=Path(output) / "overview-root-preview.png")
            await page.keyboard.press("Escape")
            await expect(preview).to_be_hidden()
            await expect(preview.locator("canvas")).to_have_count(0)
            await expect(page.locator("#rank-mmr")).to_have_text("0 MMR")
            await expect(page.get_by_text("×2.2", exact=True)).to_be_visible()
            await expect(page.get_by_role("row").filter(has_text="Difficult Hardcore")).to_contain_text("−2,080")
            await capture("overview-new")
            await nav.get_by_role("button", name="Learning Path").click()
            await expect(stages.get_by_role("button", pressed=True)).to_contain_text("Shell and files")
            await expect(page.locator(".path-unit")).to_contain_text("Beginner")
            await expect(page.locator(".path-difficulties tbody tr")).to_have_count(5)
            await expect(page.locator(".path-unit").first).to_contain_text("Module Commands")
            await capture("path-new")
            await page.get_by_role("button", name="View activities").click()
            await page.get_by_role("button", name="Open activity · Recover the site identifier").click()
            await expect(page.get_by_role("button", name="Start attempt", exact=True)).to_be_visible()
            skull = page.get_by_role("button", name="Hardcore", exact=True)
            await expect(skull).to_have_attribute("aria-disabled", "true")
            await skull.hover()
            await expect(page.locator("#hardcore-tip")).to_contain_text("required exercise 21")
            await nav.get_by_role("button", name="Learning Path").click()
            await expect(page.locator(".path-activity[aria-current=true]")).to_contain_text("In Workspace")
            self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM ranked_attempt").fetchone(), (0,))

            await page.get_by_role("button", name="Sign out").click()
            await sign_in("admin", self.admin_password)
            await expect(page.locator("#rank-name")).to_have_text("ROOT I")
            await expect(page.locator("#rank-next-threshold")).to_have_text("2,000 MMR to ROOT II.")
            await expect(page.locator("#overview-peak")).to_have_text("95,000")
            await expect(page.locator("#global-count")).to_contain_text("45 of 385")
            await capture("overview-existing")
            await nav.get_by_role("button", name="Learning Path").click()
            snapshot = await (await page.request.get(self.base + "/course?view=summary")).json()
            selected = "Text processing and composition"
            await stages.get_by_role("button", name=re.compile(selected)).click()
            await expect(stages.get_by_role("button", pressed=True)).to_contain_text(selected)
            await expect(stages.get_by_role("button", pressed=True)).to_be_focused()
            tools = sorted({tool for unit in snapshot["units"] if unit["stage"] == selected for tool in unit["tools"]})
            self.assertEqual(sorted(await page.locator(".path-tools code").all_text_contents()), tools)
            await expect(page.locator(".path-unit").first).to_contain_text("Complete ")
            await capture("path-existing")
            await nav.get_by_role("button", name="Overview").click()
            await nav.get_by_role("button", name="Learning Path").click()
            self.assertEqual(self.admin_progress.db.execute("SELECT COUNT(*) FROM ranked_attempt").fetchone(), (0,))
            self.assertEqual(self.admin_progress.completed(), set(required[:45]))
            await stages.get_by_role("button", name=re.compile("Shell and files")).click()
            await page.get_by_role("button", name="View activities").click()
            await page.get_by_role("button", name=re.compile("^Revisit ·")).first.click()
            await expect(page.get_by_text("Connected to Bash", exact=True)).to_be_visible()
            await expect(page.locator("#exercise-title")).to_have_text("Recover the site identifier")
            await nav.get_by_role("button", name="Learning Path").click()
            await expect(page.locator(".path-activity[aria-current=true]")).to_contain_text("In Workspace")
            self.assertEqual(self.admin_progress.db.execute("SELECT COUNT(*) FROM ranked_attempt").fetchone(), (0,))
            self.assertEqual(browser_errors, [])

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_academic_progress_browser(self):
        import csv
        import io
        from time import time

        from playwright.async_api import async_playwright, expect

        now = int(time())
        ranked = RankedState(self.store.db)
        ranked.create_profile(now - 90 * 86400)
        required = list(self.progress.exercises)
        for key in required[:20]:
            self.progress.validate(key, True)
        with self.progress.db:
            self.progress.db.execute("UPDATE course_events SET recorded_at = datetime(?,'unixepoch')",
                                     (now - 60 * 86400,))
        observations = [(20, "verified", True), (21, "expired", True), (22, "abandoned", False),
                        (23, "verified", False), (24, "server fault", False)]
        for order, (index, reason, hardcore) in enumerate(observations):
            key = required[index]
            item = self.progress.exercises[key]
            start = now - (9 - order) * 86400
            skills = self.manifest["competencies"][key]["required"]
            ranked.start(item, start, hardcore, self.progress.unit_by_exercise[key]["title"], skills=skills)
            with self.progress.db:
                self.progress.db.execute(
                    "INSERT INTO progress_attempt_observation (exercise, initial_hints, hints, failed) VALUES (?, 0, ?, ?)",
                    (key, int(index == 23), int(index in (21, 23))),
                )
                if index in (21, 23):
                    self.progress.record_validation(key, False)
                if index == 23:
                    self.progress.event(key, "hint", 1)
            at = ranked.attempt(key)["deadline"] if reason == "expired" else start + 28 + order
            settled = ranked.settle(key, at, reason, captured_at=at if reason == "verified" else None,
                                    incident="Test service incident" if reason == "server fault" else None,
                                    complete=lambda: self.progress.record_validation(key, True))
            if reason == "expired" and hardcore:
                self.assertFalse(settled)
                quote = ranked.shield_choice()
                ranked.choose_shield(quote["attempt_id"], "defeat", quote["mmr"], at)
            else:
                self.assertTrue(settled)
            if reason == "verified":
                with self.progress.db:
                    self.progress.db.execute(
                        "UPDATE course_events SET recorded_at = datetime(?,'unixepoch') WHERE exercise = ?",
                        (at, key),
                    )
            if reason == "expired":
                with self.progress.db:
                    self.progress.db.execute("INSERT INTO evaluated_completion VALUES (?, ?)", (key, at + 500))
                    self.progress.record_validation(key, True)
                    self.progress.db.execute(
                        "UPDATE course_events SET recorded_at = datetime(?,'unixepoch') WHERE exercise = ?",
                        (at + 500, key),
                    )
        review = next(item for item in self.progress.reviews.values() if item["parent"] in required[:20])
        self.progress.validate(review["id"], True)
        with self.progress.db:
            self.progress.db.execute("UPDATE ranked_account SET last_activity = ?", (now,))
        output = os.environ.get("ACADEMY_PHASE4_VISUAL_DIR")
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path="/usr/bin/chromium")
            self.addAsyncCleanup(browser.close)
            page = await browser.new_page(ignore_https_errors=True, accept_downloads=True, reduced_motion="reduce")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            api = self.base + "/course/progress/academic"
            self.assertEqual((await page.request.get(api + "/csv")).status, 401)

            async def login(username, password):
                await page.goto(self.base)
                await page.get_by_label("Username", exact=True).fill(username)
                await page.get_by_label("Password", exact=True).fill(password)
                await page.get_by_role("button", name="Sign in", exact=True).click()
                await page.get_by_role("button", name="Progress", exact=True).click()

            async def capture(name):
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    self.assertTrue(await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"))
                    await expect(page.locator("#progress-rank img")).to_be_visible()
                    tab_rows = await page.locator("#academic-tabs button").evaluate_all(
                        "buttons => buttons.map(button => Math.round(button.getBoundingClientRect().top))"
                    )
                    self.assertEqual(len(set(tab_rows)), 1)
                    if output:
                        await page.screenshot(path=Path(output) / f"progress-{name}-{width}.png", full_page=True)

            await login("learner", self.password)
            await expect(page.get_by_role("heading", name="Learning at a glance")).to_be_visible()
            await expect(page.get_by_role("heading", name="MMR evolution")).to_be_visible()
            self.assertEqual(await page.get_by_role("tab", name="Overview", exact=True).count(), 1)
            self.assertEqual(await page.get_by_role("tablist", name="Progress sections").get_by_role("tab").count(), 6)
            await capture("overview")

            await page.get_by_role("tab", name="Exercise History").click()
            table = page.get_by_role("region", name="Exercise History")
            await expect(table.get_by_role("columnheader")).to_have_count(6)
            self.assertEqual(await table.get_by_role("columnheader").all_text_contents(),
                             ["Date", "Exercise / Topic", "Time limit", "Result", "Hints", "MMR"])
            await page.get_by_role("button", name="Next", exact=True).click()
            await expect(page.get_by_text("Page 2", exact=True)).to_be_visible()
            await page.get_by_label("Result", exact=True).select_option("Abandoned")
            await expect(table.get_by_role("row")).to_have_count(2)
            abandoned = table.locator('.badge[data-tone="error"]')
            await expect(abandoned).to_have_text(re.compile(r"^Abandoned [\d,]+ \(−[\d,]+\)$"))
            expected_title = self.progress.exercises[required[22]]["title"]
            await table.get_by_role("button", name=expected_title, exact=True).click()
            await expect(page.get_by_role("button", name="Close details")).to_be_visible()
            await expect(page.get_by_text("Designated limit", exact=True)).to_be_visible()
            if output:
                await page.screenshot(path=Path(output) / "progress-history-detail.png", full_page=True)
            await page.get_by_role("button", name="Close details").click()
            await page.get_by_label("Result", exact=True).select_option("")
            await expect(table.locator(".history-hardcore").first).to_have_text("Hardcore")
            await page.get_by_label("Search exercise or topic", exact=True).fill("no such title")
            await expect(page.get_by_text("No exercise records match these filters.")).to_be_visible()
            await page.get_by_label("Search exercise or topic", exact=True).fill("")
            await expect(table.get_by_role("row").first).to_be_visible()
            await capture("history")

            await page.get_by_role("tab", name="Time Analysis").click()
            await expect(page.get_by_role("heading", name="Time by assessment difficulty")).to_be_visible()
            await capture("time")

            await page.get_by_role("tab", name="Technical Mastery").click()
            await page.get_by_label("Group by").select_option("competency")
            await expect(page.get_by_role("region", name="Curriculum and assessment evidence")).to_be_visible()
            await page.get_by_role("region", name="Curriculum and assessment evidence").get_by_role("button").first.click()
            await expect(page.get_by_role("region", name="Evidence by exercise")).to_be_visible()
            await page.get_by_label("Group by").select_option("area")
            await expect(page.get_by_role("button", name="Shell and files", exact=True)).to_be_visible()
            await capture("mastery")

            await page.get_by_role("tab", name="Review", exact=True).click()
            await expect(page.get_by_role("heading", name="Suggested reinforcement")).to_be_visible()
            await expect(page.get_by_text(re.compile(r"Timed out$")).first).to_be_visible()
            await capture("review")

            await page.get_by_role("tab", name="Learning Report").click()
            await page.get_by_label("Report period").select_option("30")
            await expect(page.get_by_role("link", name="Download CSV")).to_have_attribute("href", re.compile(r"days=30"))
            await capture("report")
            async with page.expect_download() as downloaded:
                await page.get_by_role("link", name="Download CSV").click()
            download = await downloaded.value
            csv_path = Path(await download.path())
            rows = list(csv.DictReader(io.StringIO(csv_path.read_text())))
            self.assertEqual(sum(row["Record type"] == "Timed attempt" for row in rows), 5)
            self.assertTrue(any(row["Result"] == "Completed after timeout" for row in rows))
            self.assertEqual(sum(row["Result"] == "Required verified" for row in rows), 3)
            self.assertTrue(any(row["Record type"] == "Academic activity totals" for row in rows))
            self.assertIn(ranked.account()["mmr"], [row["MMR"] for row in rows if row["Record type"] == "Rating ledger"])
            await page.evaluate("window.print = () => document.body.dataset.printInvoked = 'true'")
            await page.get_by_role("button", name="Print / Save PDF").click()
            await expect(page.locator("body")).to_have_attribute("data-print-invoked", "true")
            if output:
                await download.save_as(Path(output).parent / "learning-report-example.csv")
                await page.pdf(path=Path(output).parent / "learning-report-example.pdf", prefer_css_page_size=True,
                               print_background=True)
            await page.get_by_role("button", name="Sign out").click()
            await login("admin", self.admin_password)
            await expect(page.get_by_text("No rating transactions in this period.")).to_be_visible()
            response = await page.request.get(api + "/csv?username=learner")
            self.assertEqual(response.status, 200)
            self.assertEqual(len(list(csv.DictReader(io.StringIO(await response.text())))), 0)
            self.assertEqual(errors, [])

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_ranked_medal_workspace_motion(self):
        from playwright.async_api import async_playwright, expect
        from time import time

        now = int(time())
        RankedState(self.store.db).create_profile(now)
        with self.store.db:
            self.store.db.execute(
                "UPDATE ranked_account SET mmr = '100000', peak = '100000', last_activity = ?",
                (now,),
            )
        output = os.environ.get("ACADEMY_VISUAL_DIR")
        canvas_only = os.environ.get("ACADEMY_MEDAL_NO_WEBGL")
        renderer = "canvas2d" if canvas_only else "webgl2"
        args = ["--disable-webgl"] if canvas_only else ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        async with async_playwright() as runtime:
            browser = await runtime.chromium.launch(executable_path="/usr/bin/chromium",
                args=args)
            try:
                page = await browser.new_page(ignore_https_errors=True, viewport={"width": 1366, "height": 768})
                await page.add_init_script("""
                    const getContext = HTMLCanvasElement.prototype.getContext;
                    HTMLCanvasElement.prototype.getContext = function (kind, options) {
                      return getContext.call(this, kind, kind === "webgl2"
                        ? {...options, failIfMajorPerformanceCaveat: false} : options);
                    };
                """)
                self.assertEqual((await page.request.get(self.base + "/tests/rank-medal-gallery.html")).status, 404)
                await page.goto(self.base)
                await page.locator('[name="username"]').fill("learner")
                await page.locator('[name="password"]').fill(self.password)
                await page.get_by_role("button", name="Sign in").click()
                overview = page.locator(".overview-hero .rank-display")
                await expect(overview.locator("rank-medal-visual")).to_have_attribute("data-renderer", renderer)
                await expect(overview.locator("#rank-name")).to_have_text("ROOT V")
                await expect(overview.locator("#rank-mmr")).to_have_text("100,000 MMR")
                overview_geometry = {}
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    await expect(overview.locator(".rank-electricity")).to_be_visible()
                    overview_geometry[width] = await overview.locator("rank-medal-visual").bounding_box()
                    self.assertGreaterEqual(overview_geometry[width]["width"], 270)
                    await expect(page.locator("#practice-time")).to_be_visible()
                    await expect(page.locator("#overview-continue")).to_be_in_viewport()
                    if output:
                        await page.screenshot(path=Path(output) / f"root-{renderer}-overview-{width}.png")
                await page.get_by_role("button", name="Workspace").click()
                await expect(page.locator(".brand-mark")).to_have_attribute("src", "/assets/tux.png")
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.type("printf 'MEDAL_%s\\n' READY")
                await page.keyboard.press("Enter")
                await expect(page.locator(".xterm-rows")).to_contain_text("MEDAL_READY")
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    await expect(page.locator("#terminal-panel")).to_be_in_viewport()
                    self.assertTrue(await page.locator("#terminal-panel").evaluate(
                        "(panel) => panel.getBoundingClientRect().bottom <= innerHeight + 1"
                        " && document.scrollingElement.scrollHeight <= innerHeight + 1"))
                    if output:
                        await page.screenshot(path=Path(output) / f"root-workspace-{width}.png")
                await page.get_by_role("button", name="Progress").click()
                progress_medal = page.locator("#progress-rank rank-medal-visual")
                await expect(progress_medal).to_have_attribute("data-renderer", renderer)
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    self.assertEqual(await progress_medal.bounding_box(), overview_geometry[width])
                    await expect(progress_medal.locator(".rank-electricity")).to_be_visible()
                    if output:
                        await page.screenshot(path=Path(output) / f"root-{renderer}-progress-{width}.png")
            finally:
                await browser.close()

    async def test_ranked_recovers_validator_transport_loss(self):
        await self.login()
        async def submit(path, expected, data=None):
            async with self.client.post(self.base + path, ssl=self.client_tls,
                                        headers=self.origin, data=data) as response:
                self.assertEqual(response.status, expected)

        async with self.client.post(self.base + "/course/ranked/site-record/start", headers=self.origin,
                                    ssl=self.client_tls) as response:
            self.assertEqual(response.status, 200)
            output = Path((await response.json())["lesson"]["exercise"]["path"])
        exercise = self.progress.exercises["site-record"]
        output.write_text(exercise["expected"])
        await submit("/course/site-record/validate", 503)
        output.unlink()
        async with asyncio.timeout(13):
            while "site-record" not in self.progress.completed():
                await asyncio.sleep(.15)
        self.assertEqual(self.progress.db.execute("SELECT result, effective FROM ranked_result").fetchone(), ("Win", "200"))
        history = (await self.workspace_api("/progress/academic?section=history"))["rows"]
        self.assertEqual([(row["successful"], row["failed"]) for row in history], [(1, 0)])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM progress_verified_curriculum").fetchone(), (0,))

    async def test_course_progress_reset_and_mastery(self):
        async def call(part="", method="GET", origin=None, data=None):
            async with self.client.request(method, self.base + "/course" + part,
                                           ssl=self.client_tls, headers=origin or self.origin, data=data) as reply:
                if reply.status == 200:
                    return await reply.json()
                return reply.status

        self.assertEqual(await call(), 401)
        await self.login()
        summary = await call()
        compact = await call("?view=summary")
        self.assertEqual(compact["completed"], summary["completed"])
        compact_first = compact["units"][0]["exercises"][0]
        self.assertNotIn("examples", compact["units"][0])
        self.assertNotIn("task", compact_first)
        self.assertNotIn("reference", compact_first)
        full_first = summary["units"][0]["exercises"][0]
        self.assertEqual(compact["next_task"], full_first["task"])
        lesson = await call(f"/{full_first['id']}/lesson")
        self.assertEqual(lesson["exercise"], full_first)
        self.assertEqual(lesson["unit"]["examples"], summary["units"][0]["examples"])
        self.assertEqual(await call("/unknown-activity/lesson"), 404)
        self.assertEqual(summary["completed"], 0)
        self.assertEqual(summary["rank"]["subdivision"], "I")
        self.assertEqual(summary["rank"]["name"], "Initiate")
        self.assertEqual(await call("/literal-path-review/prepare-review", "POST"), 403)
        first_unit, locked, *later = summary["units"]
        self.assertTrue(all(unit["locked"] for unit in later))
        self.assertEqual(summary["rank"]["total"], 47)
        self.assertTrue(locked["locked"])
        commands = {command["id"]: command for command in summary["commands"]}
        self.assertIn("site-record", commands["ls"]["available"])
        self.assertIn("syntax", commands["ls"]["reference"])
        self.assertGreaterEqual(commands["grep"]["exercises"], 18)
        self.assertEqual(commands["grep"]["available"], [])
        self.assertNotIn("reference", commands["grep"])
        self.assertNotIn("theory", locked)
        self.assertNotIn("exercises", locked)
        self.assertEqual((locked["exercise_count"], locked["mastery_count"]), (3, 1))
        self.assertEqual(first_unit["completed_count"], 0)
        self.assertEqual(sum(unit["exercise_count"] + unit["mastery_count"] for unit in summary["units"]),
                         summary["total"])
        self.assertEqual(await call("/unit/shell-streams/prepare", "POST"), 403)
        self.assertEqual(await call("/unit/shell-streams/visualize", "POST"), 403)
        self.assertEqual(await call("/stream-count/pipeline/observed", "POST"), 403)
        self.assertEqual(await call("/site-record/pipeline/observed", "POST"), 404)
        self.assertEqual(await call("/stream-count/pipeline/unknown", "POST"), 404)
        self.assertEqual(await call("/log-sample/hint", "POST"), 403)
        mastery = first_unit["exercises"][-1]
        self.assertTrue(mastery["locked"])
        self.assertNotIn("task", mastery)
        self.assertEqual(await call(f"/{mastery['id']}/lesson"), 403)
        self.assertEqual(await call(f"/{mastery['id']}/validate", "POST"), 403)
        first = first_unit["exercises"][0]["id"]
        self.assertEqual(await call(f"/{first}/solution"), 403)
        self.assertEqual(await call(f"/{first}/hint", "POST", {"Origin": "https://other.invalid"}), 403)
        self.assertEqual((await call(f"/{first}/hint"))["hints"], [])
        self.assertEqual(len((await call(f"/{first}/hint", "POST"))["hints"]), 1)
        self.assertEqual(len((await call(f"/{first}/hint", "POST"))["hints"]), 2)
        self.assertFalse((await call(f"/{first}/validate", "POST"))["success"])

        for exercise in self.progress.exercises.values():
            key = exercise["id"]
            artifact = self.lab / key / "work" / exercise["artifact"]
            reference = exercise["solution"].replace(str(LAB_PATH), str(self.lab))
            subprocess.run(["/bin/bash", "-c", reference], check=True)
            assessment = exercise.get("assessment")
            data = None
            if assessment:
                args = exercise["solution"].split(" && grep ", 1)[1].split(" ../input/", 1)[0]
                data = {"arguments": args}
            self.assertTrue((await call(f"/{key}/validate", "POST", data=data))["success"], key)
            self.assertEqual(await call(f"/{key}/solution"), 403)
            if key == "grep-literal-endpoint":
                self.assertTrue((await call(f"/{key}/validate", "POST",
                                            data={"arguments": "--fixed-strings 'api.prod'"}))["success"])
                self.assertFalse((await call(f"/{key}/validate", "POST",
                                             data={"arguments": "-f misleading.txt 'api.prod'"}))["success"])
            if key == "deployment-handover":
                second = (await call())["units"][1]
                self.assertFalse(second["locked"])
                self.assertIn("theory", second)
                self.assertEqual(await call("/unit/shell-streams/prepare", "POST"), {"success": True})
                pipeline = await call("/unit/shell-streams/visualize", "POST")
                self.assertEqual(pipeline["stages"][0]["removed"], 3)
                self.assertEqual(pipeline["stages"][1]["stdout"], "3\n")
                self.assertTrue(all(stage["exit_code"] == 0 for stage in pipeline["stages"]))
                guided = await call("/stream-count/pipeline/observed", "POST")
                self.assertEqual(guided["default_status"], 0)
                self.assertEqual(guided["pipefail_status"], 1)
                self.assertEqual(guided["stages"][0]["discarded"], 4)
                self.assertEqual(guided["stages"][-1]["stdout"]["sample"], "0\n")
                self.assertFalse("stream-count" in self.progress.completed())
                self.assertEqual(await call("/release-stream-review/validate", "POST"), 403)
                self.assertEqual(await call("/unit/log-filtering/prepare", "POST"), 403)
            if key == "release-stream-review":
                self.assertFalse((await call())["units"][2]["locked"])
                self.assertEqual(await call("/unit/log-filtering/prepare", "POST"), {"success": True})
                self.assertEqual(await call("/gateway-incident-count/validate", "POST"), 403)
            next_unit = {
                "gateway-incident-count": "find",
                "find-active-services": "xargs",
                "batch-receipts": "text-fields",
                "field-normalize": "text-counts",
                "count-404-sources": "grep-investigation",
            }.get(key)
            if next_unit:
                self.assertEqual(await call(f"/unit/{next_unit}/prepare", "POST"), {"success": True})

        first_artifact = self.lab / first / "work/site.txt"
        outside = self.lab / "outside.txt"
        outside.write_text(self.progress.exercises[first]["expected"])
        first_artifact.unlink()
        first_artifact.symlink_to(outside)
        self.assertFalse((await call(f"/{first}/validate", "POST"))["success"])
        self.assertTrue((await call(f"/{first}/reset", "POST"))["success"])
        self.assertTrue(outside.exists())
        self.assertFalse(first_artifact.is_symlink())
        subprocess.run(["/bin/bash", "-c", 'cat "$1" > "$2"', "bash",
                        self.lab / first / "input/.site-record", first_artifact], check=True)
        self.assertTrue((await call(f"/{first}/validate", "POST"))["success"])
        self.assertEqual((await call())["completed"], len(self.progress.exercises))
        for review in self.progress.reviews.values():
            if review.get("assessment"):
                continue
            key = review["id"]
            self.assertEqual(await call(f"/{key}/prepare-review", "POST"), {"success": True})
            subprocess.run(["/bin/bash", "-c", review["solution"].replace(str(LAB_PATH), str(self.lab))], check=True)
            self.assertTrue((await call(f"/{key}/validate", "POST"))["success"], key)
        key = "literal-path-review"
        self.assertEqual(await call(f"/{key}/prepare-review", "POST"), {"success": True})
        self.assertEqual(await call(f"/{key}/solution"), 403)
        review = self.progress.reviews[key]
        reference = review["solution"].replace(str(LAB_PATH), str(self.lab))
        subprocess.run(["/bin/bash", "-c", reference], check=True)
        self.assertFalse((await call(f"/{key}/validate", "POST", data={
            "arguments": "-F /etc/passwd",
        }))["success"])
        for arguments in ("-F '/srv/app.v2/config.ini'", "--fixed-strings -e '/srv/app.v2/config.ini'"):
            self.assertTrue((await call(f"/{key}/validate", "POST", data={"arguments": arguments}))["success"])
        self.assertEqual(await call(f"/{key}/solution"), 403)
        summary = await call()
        self.assertEqual(summary["completed"], len(self.progress.exercises))
        self.assertEqual(summary["rank"]["subdivision"], "V")
        self.assertEqual(summary["rank"]["name"], "ROOT")
        report = await call("/progress")
        self.assertEqual(report["topics"]["grep"]["completed"], report["topics"]["grep"]["total"])
        self.assertEqual(report["topics"]["grep"]["mastery"], 5)
        review_row = next(item for item in report["activities"] if item["title"] == review["title"])
        self.assertEqual(review_row["attempts"], 3)
        self.assertTrue(review_row["completed"])
        self.assertTrue(report["recommendations"])


    def test_release_import_preserves_progress_once(self):
        with sqlite3.connect(":memory:") as db:
            original = Progress(db, read_manifest(Path("course/v1/manifest.json")))
            original.record("site-record", "hint", 1)
            original.validate("site-record", True)
            previous = Progress(db, read_manifest(Path("course/v2/manifest.json")))
            self.assertEqual(previous.completed(), {"site-record"})
            Progress(db, read_manifest(Path("course/v3/manifest.json")))
            current = Progress(db, self.manifest)
            self.assertEqual(current.completed(), {"site-record"})
            overview = current.overview()
            self.assertEqual(overview["rank"]["total"], 12)
            self.assertEqual(overview["rank_preview"]["total"], 47)
            current.validate("find-configs", True)
            self.assertEqual(current.overview()["rank"]["completed"], 1)
            self.assertEqual(current.overview()["rank_preview"]["completed"], 2)
            current.change_enrollment(current.release)
            self.assertEqual(current.overview()["rank"]["completed"], 2)
            self.assertEqual(current.overview()["rank_history"][0]["total"], 12)

            Progress(db, self.manifest)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM course_events WHERE release = ?", (current.release,),
            ).fetchone()[0], 3)
            self.assertEqual(original.completed(), {"site-record"})

    async def test_ranked_release_switch_requires_auth_origin_and_valid_target(self):
        async def switch(release, headers):
            async with self.client.post(self.base + "/course/enrollment", ssl=self.client_tls,
                                        headers=headers, data={"release": release}) as response:
                if response.status == 200:
                    return await response.json()
                return response.status

        self.assertEqual(await switch("foundation-v4", self.origin), 401)
        await self.login()
        with self.store.db:
            self.store.db.execute("UPDATE course_enrollment SET release = 'foundation-v2'")
        self.progress.validate("site-record", True)
        self.assertEqual(await switch("foundation-v4", {"Origin": "https://other.invalid"}), 403)
        self.assertEqual(await switch("foundation-v1", self.origin), 400)
        result = await switch("foundation-v4", self.origin)
        self.assertEqual(result["rank"]["total"], 47)
        self.assertEqual(result["rank_history"][0]["total"], 12)
        self.assertEqual(result["rank_history"][0]["completed"], 1)
        self.assertEqual(result["completed"], 1)

    @unittest.skipUnless(os.environ.get("ACADEMY_BROWSER_TEST"), "set ACADEMY_BROWSER_TEST=1")
    async def test_in_browser(self):
        from playwright.async_api import async_playwright, expect

        public_key = subprocess.check_output(
            ["openssl", "x509", "-in", str(self.certificate), "-pubkey", "-noout"]
        )
        spki = subprocess.check_output(
            ["openssl", "pkey", "-pubin", "-outform", "DER"], input=public_key
        )
        pin = base64.b64encode(hashlib.sha256(spki).digest()).decode()
        async with async_playwright() as runtime:
            browser = None
            native_zoom = None
            if os.environ.get("ACADEMY_NATIVE_ZOOM"):
                extension = self.work_root / "zoom-extension"
                extension.mkdir()
                (extension / "manifest.json").write_text(json.dumps({
                    "name": "Academy visual verification", "manifest_version": 3,
                    "version": "1.0", "permissions": ["tabs"],
                    "background": {"service_worker": "worker.js"},
                }))
                (extension / "worker.js").write_text("chrome.runtime.onInstalled.addListener(() => {});")
                context = await runtime.chromium.launch_persistent_context(
                    str(self.work_root / "chromium-profile"), channel="chromium",
                    viewport={"width": 1366, "height": 768},
                    permissions=["clipboard-read", "clipboard-write"],
                    args=[f"--ignore-certificate-errors-spki-list={pin}",
                          f"--disable-extensions-except={extension}", f"--load-extension={extension}"],
                )
                page = context.pages[0]
                native_zoom = next(iter(context.service_workers), None) or await context.wait_for_event(
                    "serviceworker", timeout=6000,
                )
            else:
                browser = await runtime.chromium.launch(args=[f"--ignore-certificate-errors-spki-list={pin}"])
                page = await browser.new_page(viewport={"width": 1366, "height": 768},
                                              permissions=["clipboard-read", "clipboard-write"])
                context = page.context
            try:
                errors = []
                visual_dir = os.environ.get("ACADEMY_VISUAL_DIR")
                if visual_dir:
                    Path(visual_dir).mkdir(parents=True, exist_ok=True)

                async def capture(name):
                    if visual_dir:
                        await page.evaluate("document.fonts.ready")
                        await page.screenshot(path=str(Path(visual_dir) / f"{name}.png"))

                async def set_browser_zoom(factor):
                    applied = await native_zoom.evaluate("""async ([origin, factor]) => {
                        const tabs = await chrome.tabs.query({});
                        const target = tabs.find(tab => tab.url?.startsWith(origin));
                        await chrome.tabs.setZoom(target.id, factor);
                        return chrome.tabs.getZoom(target.id);
                    }""", [self.base, factor])
                    self.assertAlmostEqual(applied, factor, places=2)
                    await page.wait_for_function("factor => Math.abs(devicePixelRatio - factor) < 0.02",
                                                 arg=factor)

                def navigation(name):
                    return page.get_by_role("navigation", name="Academy sections").get_by_role(
                        "button", name=name, exact=True,
                    )

                async def workspace_fits():
                    fit = await page.evaluate("""() => {
                        const box = document.querySelector('#terminal-panel').getBoundingClientRect();
                        return box.top >= 0 && box.bottom <= innerHeight + 1 &&
                          box.right <= innerWidth + 1 && document.scrollingElement.scrollHeight <= innerHeight + 1 &&
                          document.scrollingElement.scrollWidth <= innerWidth + 1;
                    }""")
                    self.assertTrue(fit, await page.locator("#terminal-panel").bounding_box())
                    await page.wait_for_function("""() => {
                        const screen = document.querySelector('.xterm-screen').getBoundingClientRect();
                        const viewport = document.querySelector('.xterm-viewport');
                        return screen.width > 0 && screen.width <= viewport.clientWidth + 1 &&
                            screen.height <= viewport.clientHeight + 1;
                    }""")

                async def bash(line):
                    await page.locator(".xterm-helper-textarea").focus()
                    await page.keyboard.type(line)
                    await page.keyboard.press("Enter")
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(self.base)
                await capture("login-1366x768")
                await page.set_viewport_size({"width": 1920, "height": 1080})
                await capture("login-1920x1080")
                await page.set_viewport_size({"width": 1366, "height": 768})
                username_field = page.get_by_label("Username")
                password_field = page.get_by_label("Password", exact=True)
                await expect(username_field).to_be_focused()
                if native_zoom:
                    await set_browser_zoom(2)
                    self.assertTrue(await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"))
                    sign_in = page.get_by_role("button", name="Sign in")
                    await sign_in.evaluate("button => button.scrollIntoView({block: 'center'})")
                    await expect(sign_in).to_be_in_viewport(ratio=1)
                    await set_browser_zoom(1)
                await page.get_by_text("Password help", exact=True).click()
                await expect(page.get_by_text("Use your Academy username and password.", exact=False)).to_be_visible()
                await page.get_by_text("Password help", exact=True).click()
                await username_field.fill("learner")
                await page.keyboard.press("Tab")
                await expect(password_field).to_be_focused()
                await password_field.fill("incorrect-test-input")
                await page.get_by_role("button", name="Show password").click()
                await expect(password_field).to_have_attribute("type", "text")
                await page.get_by_role("button", name="Hide password").click()
                await expect(password_field).to_have_attribute("type", "password")
                await password_field.press("Enter")
                await expect(page.get_by_role("alert")).to_have_text("Incorrect username or password. Try again.")
                await password_field.fill("")
                await capture("login-error-1366x768")
                await asyncio.sleep(1.02)
                await password_field.fill(self.password)
                await page.get_by_role("button", name="Sign in").click()
                await expect(page.get_by_role("heading", name="Overview")).to_be_visible()
                await expect(page.get_by_text("Initiate I", exact=True)).to_be_visible()
                threshold = (len(self.progress.exercises) + 39) // 40
                await expect(page.get_by_text(f"Next: Initiate II after {threshold} more ranked activities.")).to_be_visible()
                medal = page.get_by_role("img", name="Initiate medal")
                await expect(medal).to_have_attribute("src", "/assets/medal-academy-herald.webp")
                await medal.evaluate("image => image.decode()")
                self.assertEqual(await medal.evaluate("image => image.naturalWidth"), 768)
                files = sorted({rank(count, 200)["medal"] for count in range(201)})
                sizes = await page.evaluate("""async files => Promise.all(files.map(async file => {
                    const image = new Image();
                    image.src = "/assets/" + file;
                    await image.decode();
                    return [image.naturalWidth, image.naturalHeight];
                }))""", files)
                self.assertEqual(sizes, [[768, 768]] * 8)
                self.assertTrue(await page.evaluate("""() => document.fonts.check('14px Inter') &&
                    document.fonts.check('14px "JetBrains Mono"') && document.fonts.check('14px "Academy Icons"')"""))
                if os.environ.get("ACADEMY_MEDAL_SCREENSHOT"):
                    await page.locator(".overview-hero").screenshot(path=os.environ["ACADEMY_MEDAL_SCREENSHOT"])
                for width, height in ((1366, 768), (1920, 1080)):
                    await page.set_viewport_size({"width": width, "height": height})
                    for module, name in (("Overview", "overview"), ("Learning Path", "learning-path"),
                                         ("Workspace", "workspace"), ("Progress", "progress"), ("Settings", "settings")):
                        await navigation(module).click()
                        if module == "Workspace":
                            await expect(page.locator("#status")).to_have_text("Connected to Bash")
                            brand_mark = page.locator(".brand-mark")
                            await expect(brand_mark).to_be_visible()
                            await expect(brand_mark).to_have_attribute("src", "/assets/tux.png")
                            await workspace_fits()
                        elif module == "Progress":
                            await expect(page.get_by_role("heading", name="Progress by unit")).to_be_visible()
                            unit_table = page.get_by_role("region", name="Activity coverage by unit")
                            await expect(unit_table).to_be_hidden()
                            for section in ("Frequent errors", "Suggested reviews", "Attempts and hints", "Recent activity"):
                                await expect(page.get_by_role("heading", name=section)).to_be_in_viewport()
                            await page.get_by_text("View all units", exact=True).click()
                            await expect(unit_table).to_be_visible()
                            coverage = page.locator("#progress-topics")
                            disclosure = coverage.locator("summary")
                            table = coverage.get_by_role("region", name="Activity coverage by tool and concept")
                            await expect(table).to_be_hidden()
                            await disclosure.focus()
                            await expect(disclosure).to_be_focused()
                            await page.keyboard.press("Space")
                            await expect(table).to_be_visible()
                            await expect(unit_table).to_be_hidden()
                            self.assertTrue(await table.evaluate(
                                "table => table.scrollWidth <= table.clientWidth + 1 && table.scrollHeight > table.clientHeight"
                            ))
                            await expect(table.get_by_text(re.compile(r"^\d+ of \d+ completed$")).first).to_be_visible()
                            await expect(table.get_by_text(re.compile(r"^\d+ without hints$")).first).to_be_visible()
                            await page.keyboard.press("Tab")
                            await expect(table).to_be_focused()
                            await capture(f"progress-coverage-{width}x{height}")
                            await page.keyboard.press("End")
                            await page.wait_for_function(
                                "() => document.querySelector('#progress-topics .table-wrap').scrollTop > 0"
                            )
                            await disclosure.press("Enter")
                            await expect(table).to_be_hidden()
                            if width == 1366:
                                await page.get_by_role("link", name="Recent activity").click()
                                await expect(page.get_by_role("heading", name="Recent activity")).to_be_in_viewport()
                                await page.evaluate("scrollTo(0, 0)")
                        elif module == "Learning Path":
                            await page.get_by_role("button", name=re.compile("Composition and text")).click()
                        elif module == "Overview":
                            await expect(page.get_by_text("Time you’ve spent learning in Academy", exact=True)).to_be_in_viewport()
                            await expect(page.locator(".brand-mark")).to_be_visible()
                            await expect(page.locator("#practice-time")).to_have_text("Under 1 min")
                            await expect(page.get_by_text("All sessions in this browser")).to_have_count(0)
                        await capture(f"{name}-{width}x{height}")
                await page.set_viewport_size({"width": 1366, "height": 768})

                await navigation("Learning Path").click()
                await expect(page.locator("#path-units").get_by_text("4 exercises + 1 mastery challenge", exact=True)).to_be_visible()
                await page.get_by_role("button", name=re.compile("Shell and files")).click()
                opening = self.manifest["units"][0]["exercises"]
                expected = ("2 exercises · 0 of 2 complete" if len(opening) == 2
                            else "3 exercises + 1 mastery challenge · 0 of 4 complete")
                await expect(page.get_by_text(expected, exact=True)).to_be_visible()
                await page.get_by_role("button", name="View activities").click()
                await expect(page.get_by_role("button", name="Open activity · Recover the site identifier")).to_be_visible()
                await page.get_by_role("button", name="Overview", exact=True).click()
                await page.get_by_role("button", name="Continue learning").click()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                theory_tab = page.get_by_role("tab", name="Theory")
                examples_tab = page.get_by_role("tab", name="Examples")
                await expect(theory_tab).to_be_in_viewport()
                await expect(examples_tab).to_be_in_viewport()
                await workspace_fits()
                split = page.get_by_role("separator", name="Exercise and reference")
                initial_width = (await page.locator("#terminal-panel").bounding_box())["width"]
                await split.press("ArrowRight")
                await expect(split).to_have_attribute("aria-valuenow", "38")
                self.assertLess((await page.locator("#terminal-panel").bounding_box())["width"], initial_width)
                handle = await split.bounding_box()
                await page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + 40)
                await page.mouse.down()
                await page.mouse.move(handle["x"] - 70, handle["y"] + 40, steps=5)
                await page.mouse.up()
                self.assertLess(int(await split.get_attribute("aria-valuenow")), 38)
                geometry = await page.locator("#terminal-dimensions").text_content()
                cols, rows = geometry.split(" × ")
                await bash("stty size")
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(rf"^{rows} {cols}$"),
                )).to_be_visible()
                await split.press("Enter")
                await expect(split).to_have_attribute("aria-valuenow", "35")
                await page.get_by_role("button", name="Full screen", exact=True).click()
                await expect(page.get_by_role("button", name="Exit full screen")).to_be_visible()
                await workspace_fits()
                await capture("workspace-maximized")
                await page.get_by_role("button", name="Exit full screen").click()
                await expect(split).to_be_visible()
                await bash("academy_ui_session=unchanged")
                await navigation("Settings").click()
                side = page.get_by_label("Workspace terminal position")
                await expect(side).to_have_value("right")
                await side.select_option("left")
                await navigation("Workspace").click()
                terminal_box = page.locator("#terminal-panel")
                await workspace_fits()
                self.assertLess((await terminal_box.bounding_box())["x"], (await split.bounding_box())["x"])
                await split.press("ArrowLeft")
                await expect(split).to_have_attribute("aria-valuenow", "38")
                self.assertLess((await terminal_box.bounding_box())["width"], initial_width)
                reversed_cols, reversed_rows = (await page.locator("#terminal-dimensions").text_content()).split(" × ")
                await bash("stty size")
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(rf"^{reversed_rows} {reversed_cols}$"),
                ).last).to_be_visible()
                await split.press("Enter")
                await capture("workspace-terminal-left")
                await navigation("Settings").click()
                await expect(side).to_have_value("left")
                await side.select_option("right")
                await navigation("Workspace").click()
                await workspace_fits()
                self.assertGreater((await terminal_box.bounding_box())["x"], (await split.bounding_box())["x"])
                terminal_before = await page.locator("#terminal-panel").bounding_box()
                await theory_tab.click()
                await expect(page.get_by_role("heading", name="Formal syntax")).to_be_in_viewport()
                await expect(page.locator("#exercise")).to_be_hidden()
                self.assertEqual(await page.locator("#terminal-panel").bounding_box(), terminal_before)
                await capture("workspace-study-1366x768")
                await page.set_viewport_size({"width": 1920, "height": 1080})
                await workspace_fits()
                await capture("workspace-study-1920x1080")
                await page.set_viewport_size({"width": 1366, "height": 768})
                await theory_tab.press("ArrowRight")
                await expect(examples_tab).to_have_attribute("aria-selected", "true")
                await expect(page.get_by_role("button", name="Insert example in Bash")).to_have_count(0)
                await expect(page.locator("#examples article")).to_have_count(3)
                command = await page.locator("#examples pre").first.text_content()
                self.assertEqual(command, "ls -la /etc")
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.insert_text(command)
                await expect(page.locator(".xterm-rows")).to_contain_text(command)
                await page.keyboard.press("Control+C")
                await page.get_by_role("tab", name="Hints").click()
                await page.get_by_role("button", name="Next hint").click()
                await expect(page.get_by_text("Look for names the shell", exact=False)).to_be_visible()
                await capture("workspace-hints")
                await bash('printf "session=%s\\n" "$academy_ui_session"')
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(r"^session=unchanged$"),
                )).to_be_visible()
                await theory_tab.click()
                await expect(page.locator("#exercise")).to_be_hidden()
                await expect(page.get_by_role("heading", name="ls", exact=True)).to_be_visible()
                await expect(page.get_by_text("ls [OPTION...] [FILE...]", exact=True)).to_be_visible()
                await page.get_by_role("tab", name="Exercise").click()
                await page.get_by_role("button", name="Validate", exact=True).click()
                await expect(page.get_by_text("The expected output file is missing.", exact=True)).to_be_visible()
                await expect(page.locator("#workspace-controls select")).to_have_count(0)
                await expect(page.get_by_role("button", name="Next exercise", exact=True)).to_be_disabled()
                await expect(page.get_by_role("heading", name="Context", exact=True)).to_be_visible()
                await expect(page.get_by_role("heading", name="Objective", exact=True)).to_be_visible()
                await expect(page.get_by_role("heading", name="Known Attributes", exact=True)).to_be_visible()
                await expect(page.get_by_role("heading", name="Requirements", exact=True)).to_be_visible()
                await expect(page.get_by_role("heading", name="Expected Output", exact=True)).to_be_visible()
                await expect(page.get_by_role("heading", name="Validation", exact=True)).to_be_visible()
                await expect(page.locator("#exercise-sources")).to_have_count(0)
                site = self.progress.activities["site-record"]
                await expect(page.locator("#exercise-known")).to_contain_text("hidden regular file")
                if site.get("lessons"):
                    await theory_tab.click()
                    await expect(page.locator("#theory")).to_contain_text(site["lessons"][0]["title"])
                    await page.get_by_role("tab", name="Exercise").click()
                await expect(page.locator("#exercise-task")).to_have_text("Recover the site identity record.")
                await expect(page.locator("#exercise-path")).to_have_text(str(site["native_work"] / "site.txt"))
                await expect(page.get_by_role("button", name="Hide lesson")).to_be_visible()
                dimensions = page.locator("#terminal-dimensions")
                original_size = await dimensions.text_content()
                await page.get_by_role("button", name="Hide lesson").click()
                await expect(theory_tab).to_be_hidden()
                self.assertGreater((await page.locator("#terminal-panel").bounding_box())["width"], initial_width)
                await workspace_fits()
                await expect(dimensions).not_to_have_text(original_size)
                await capture("workspace-terminal-expanded")
                await page.get_by_role("button", name="Show lesson").click()
                await expect(theory_tab).to_be_visible()
                await expect(dimensions).to_have_text(original_size)
                viewport = await page.evaluate("() => [innerWidth, innerHeight, devicePixelRatio]")
                zoom_menu = page.locator("#terminal-zoom summary")
                await zoom_menu.press("Enter")
                await expect(page.get_by_role("group", name="Terminal zoom")).to_be_visible()
                await page.get_by_role("button", name="Zoom in", exact=True).click()
                await expect(page.locator("#zoom-value")).to_have_text("16 px")
                await expect(page.locator("#terminal-dimensions")).not_to_have_text(original_size)
                self.assertEqual(await page.evaluate("() => [innerWidth, innerHeight, devicePixelRatio]"), viewport)
                await capture("workspace-terminal-zoom-menu")
                await page.get_by_role("button", name="Zoom out", exact=True).click()
                await expect(page.locator("#zoom-value")).to_have_text("15 px")
                await page.get_by_role("button", name="Zoom out", exact=True).click()
                await expect(page.locator("#zoom-value")).to_have_text("14 px")
                await page.get_by_role("button", name="Reset zoom", exact=True).click()
                await expect(page.locator("#zoom-value")).to_have_text("15 px")
                await page.keyboard.press("Escape")
                await expect(zoom_menu).to_be_focused()
                await expect(page.get_by_role("group", name="Terminal zoom")).to_be_hidden()
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.press("Control+=")
                await expect(page.locator("#terminal-dimensions")).not_to_have_text(original_size)
                self.assertEqual(await page.evaluate("() => [innerWidth, innerHeight, devicePixelRatio]"), viewport)
                self.assertEqual(await page.evaluate("localStorage.getItem('academy.terminal.fontSize')"), "16")
                zoom_cols, zoom_rows = (await page.locator("#terminal-dimensions").text_content()).split(" × ")
                await bash("stty size")
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(rf"^{zoom_rows} {zoom_cols}$"),
                )).to_be_visible()
                await page.keyboard.press("Control+Minus")
                await expect(page.locator("#terminal-dimensions")).to_have_text(original_size)
                await page.keyboard.press("Control+Shift+Equal")
                await expect(page.locator("#terminal-dimensions")).not_to_have_text(original_size)
                await page.keyboard.press("Control+Digit0")
                await expect(page.locator("#terminal-dimensions")).to_have_text(original_size)
                if os.environ.get("ACADEMY_WORKSPACE_SCREENSHOT"):
                    await page.locator("[data-panel=workspace]").screenshot(path=os.environ["ACADEMY_WORKSPACE_SCREENSHOT"])
                await expect(page.get_by_role("button", name="Next exercise", exact=True)).to_be_disabled()
                await expect(page.get_by_role("button", name="Insert work-folder command")).to_have_count(0)
                textarea = page.locator(".xterm-helper-textarea")
                await textarea.focus()
                await page.keyboard.type("printf '%s\\n' academy-browser > browser.txt")
                await page.keyboard.press("Enter")
                await page.keyboard.type("cat browser.txt")
                await page.keyboard.press("Enter")
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(r"^academy-browser$"),
                )).to_be_visible()
                # Select a real xterm row with the pointer, then copy without changing Bash input.
                output_row = page.locator(".xterm-rows > div").filter(has_text=re.compile(r"^academy-browser$"))
                box = await output_row.bounding_box()
                columns = int((await page.locator("#terminal-dimensions").text_content()).split(" × ")[0])
                cell = box["width"] / columns
                middle = box["y"] + box["height"] / 2
                await page.mouse.move(box["x"] + 1, middle)
                await page.mouse.down()
                await page.mouse.move(box["x"] + 16 * cell, middle, steps=10)
                await page.mouse.up()
                await page.keyboard.press("Control+Shift+C")
                await asyncio.sleep(0.1)
                self.assertEqual((await page.evaluate("navigator.clipboard.readText()")).strip(), "academy-browser")
                # Copy a terminal line using only the keyboard and paste into Bash.
                await page.keyboard.press("Control+Shift+ArrowUp")
                await page.keyboard.press("Control+Shift+ArrowUp")
                await page.keyboard.press("Control+Shift+ArrowDown")
                await page.evaluate("navigator.clipboard.writeText('before-copy')")
                await page.keyboard.press("Control+C")
                await page.wait_for_function("async () => (await navigator.clipboard.readText()) === 'academy-browser'")
                await page.keyboard.press("Escape")
                await page.evaluate("text => navigator.clipboard.writeText(text)",
                                    "printf '%s%s\\n' 'academy-' 'paste'")
                await page.keyboard.press("Control+V")
                await expect(page.locator(".xterm-rows")).to_contain_text("'academy-' 'paste'")
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(r"^academy-paste$"),
                )).to_have_count(0)
                await page.keyboard.press("Enter")
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(r"^academy-paste$"),
                )).to_be_visible()
                await page.keyboard.type("printf 'sleeping\\n'; sleep 30")
                await page.keyboard.press("Enter")
                await expect(page.locator(".xterm-rows > div").filter(has_text=re.compile(r"^sleeping$"))).to_be_visible()
                await page.keyboard.press("Control+C")
                await expect(page.locator(".xterm-rows")).to_contain_text("^C")
                source = site["native_input"] / ".site-record"
                target = site["native_work"] / "site.txt"
                await page.keyboard.type(f"cp '{source}' '{target}'")
                await page.keyboard.press("Enter")
                async with asyncio.timeout(5):
                    while not target.is_file():
                        await asyncio.sleep(0.05)
                await page.get_by_role("button", name="Validate", exact=True).click()
                await expect(page.get_by_text("Output verified.", exact=True)).to_be_visible()
                await expect(page.get_by_role("button", name="Reference solution")).to_have_count(0)
                self.assertEqual(await page.evaluate("async () => (await fetch('/course/site-record/solution')).status"), 403)
                self.assertFalse(target.exists())
                await page.locator(".xterm-helper-textarea").focus()
                await page.keyboard.type(f"printf draft > '{target}'")
                await page.keyboard.press("Enter")
                async with asyncio.timeout(5):
                    while not target.is_file():
                        await asyncio.sleep(0.05)
                await page.get_by_role("button", name="Reset output", exact=True).click()
                dialog = page.get_by_role("dialog", name="Reset this output?")
                await expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
                await capture("workspace-reset-dialog")
                await dialog.press("Escape")
                await expect(dialog).to_be_hidden()
                self.assertTrue(target.exists())
                await page.get_by_role("button", name="Reset output", exact=True).click()
                await dialog.get_by_role("button", name="Reset output").click()
                await expect(page.locator("#exercise-output")).to_contain_text("Saved progress is unchanged")
                self.assertFalse(target.exists())
                await page.get_by_role("button", name="Next exercise", exact=True).click()
                await expect(page.get_by_role("heading", name="Preserve a handover note")).to_be_visible()
                await expect(page.locator("#exercise-sources")).to_have_count(0)
                await expect(page.locator("#exercise-task")).not_to_contain_text("Duty notes.txt")
                await expect(page.get_by_role("button", name="Next exercise", exact=True)).to_be_disabled()
                await page.get_by_role("button", name="Previous exercise", exact=True).click()
                await expect(page.get_by_role("heading", name="Recover the site identifier")).to_be_visible()
                await bash("exit")
                await expect(page.locator("#status")).to_have_text("Disconnected")
                await page.get_by_role("button", name="Reconnect").click()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                await bash("cat browser.txt")
                await expect(page.locator(".xterm-rows > div").filter(
                    has_text=re.compile(r"^academy-browser$"),
                )).to_be_visible()
                await page.get_by_role("button", name="Learning Path", exact=True).click()
                await expect(page.get_by_text(
                    f"1 of {len(self.progress.exercises)} required activities complete across {len(self.progress.units)} units.",
                    exact=False,
                )).to_be_visible()
                await page.get_by_role("button", name="Workspace", exact=True).click()
                await page.get_by_role("button", name="Next exercise", exact=True).click()
                await expect(page.get_by_role("heading", name="Preserve a handover note")).to_be_visible()
                await page.get_by_role("button", name="Progress", exact=True).click()
                await expect(page.get_by_role("heading", name="Recent activity")).to_be_visible()
                coverage = page.locator("#progress-topics")
                await coverage.get_by_text("View breakdown by topic").click()
                await expect(coverage.get_by_role("columnheader", name="Course activities")).to_be_visible()
                await expect(coverage.get_by_text(re.compile(r"^\d+ mastery challenges?$")).first).to_be_visible()
                ls_coverage = coverage.get_by_role("row").filter(
                    has=page.get_by_role("cell", name="ls", exact=True)
                )
                await expect(ls_coverage).to_contain_text(re.compile(r"1 of \d+ completed"))
                await expect(page.get_by_role("cell", name="Validated", exact=True)).to_be_visible()
                await page.get_by_role("button", name="Settings", exact=True).click()
                slider = page.get_by_role("slider", name="Font size")
                await expect(slider).to_have_value("15")
                await slider.press("ArrowRight")
                await expect(slider).to_have_value("16")
                await page.reload()
                await expect(slider).to_be_visible()
                await expect(slider).to_have_value("16")
                with self.store.db:
                    self.store.db.execute("UPDATE course_enrollment SET release = 'foundation-v2'")
                self.progress.change_enrollment(self.progress.release)
                await page.reload()
                await expect(page.get_by_role("heading", name="Archived academic standings")).to_be_visible()
                await expect(page.locator("#rank-history")).to_contain_text("foundation-v2")
                await expect(page.get_by_role("button", name="Switch ranked release")).to_have_count(0)
                for exercise in self.progress.exercises.values():
                    if exercise["id"] == "stream-separation":
                        break
                    self.progress.validate(exercise["id"], True)
                await navigation("Workspace").click()
                await page.reload()
                await expect(page.get_by_role("heading", name="Separate diagnostics from normal output")).to_be_visible()
                details = "Activity 3 of 4 · Bash redirection · Elementary"
                await expect(page.locator("#workspace-lesson")).to_have_text("Streams, redirection and pipelines")
                await expect(page.locator("#command-count")).to_have_text(details)
                await capture("workspace-aligned-activity")
                await navigation("Learning Path").click()
                streams = page.locator("#path-units .path-unit").filter(
                    has=page.get_by_role("heading", name="Streams, redirection and pipelines", exact=True),
                )
                active_activity = streams.locator('.path-activity[aria-current="true"]')
                await expect(active_activity.get_by_text("Separate diagnostics from normal output", exact=True)).to_be_visible()
                await expect(active_activity.locator(".activity-details")).to_have_text(details)
                await expect(streams.get_by_text("3 exercises + 1 mastery challenge · 2 of 4 complete")).to_be_visible()
                await expect(streams.get_by_role("button", name="Locked · Mastery Challenge · release warning review")).to_be_disabled()
                await expect(streams.get_by_text("Activity 4 of 4 · Mastery challenge", exact=True)).to_be_visible()
                await capture("learning-path-aligned-activity")
                # Exercise longer published content using real completion state in the isolated database.
                for unit in self.progress.units:
                    for exercise in unit["exercises"]:
                        if exercise["id"] != "grep-incident-handover":
                            self.progress.validate(exercise["id"], True)
                await navigation("Workspace").click()
                await page.reload()
                await navigation("Learning Path").click()
                await page.get_by_role("button", name=re.compile("Composition and text")).click()
                view_streams = streams.get_by_role("button", name="View activities")
                if await view_streams.count():
                    await view_streams.click()
                await expect(streams.get_by_text("Guided pipeline", exact=True)).to_be_visible()
                await streams.get_by_role("button", name="Revisit · Count warning records").click()
                pipeline = page.get_by_role("tab", name="Pipeline")
                await expect(pipeline).to_be_visible()
                await page.get_by_role("tab", name="Hints").press("ArrowRight")
                await expect(pipeline).to_have_attribute("aria-selected", "true")
                panel = page.get_by_role("tabpanel", name="Pipeline")
                corrected_run = panel.get_by_role("button", name="Inspect corrected run")
                await expect(corrected_run).to_be_disabled()
                await panel.get_by_role("button", name="Inspect observed run").click()
                await expect(panel.get_by_text("Default status 0 · With pipefail 1", exact=True)).to_be_visible()
                await expect(panel.get_by_text("4 → 0 lines · exit 1 · 4 discarded", exact=True)).to_be_visible()
                await corrected_run.click()
                await expect(panel.get_by_text("Default status 0 · With pipefail 0", exact=True)).to_be_visible()
                await panel.get_by_text("Compare results and read diagnosis", exact=True).click()
                await expect(panel.get_by_text("The filter expects a different severity spelling.", exact=False)).to_be_visible()
                await workspace_fits()
                await panel.get_by_text("Compare results and read diagnosis", exact=True).click()
                await panel.locator(".pipeline-flow").scroll_into_view_if_needed()
                await capture("workspace-guided-pipeline")
                await page.set_viewport_size({"width": 1920, "height": 1080})
                await workspace_fits()
                await capture("workspace-guided-pipeline-1920x1080")
                await page.set_viewport_size({"width": 1366, "height": 768})
                await navigation("Learning Path").click()
                investigation = page.locator("#path-units .path-unit").filter(
                    has=page.get_by_role("heading", name="grep · investigation and precise matching"),
                )
                view_investigation = investigation.get_by_role("button", name="View activities")
                if await view_investigation.count():
                    await view_investigation.click()
                await investigation.get_by_role("button", name=re.compile("Open activity.*cache incident")).click()
                await page.get_by_role("tab", name="Exercise").click()
                await expect(page.get_by_role("heading", name="Mastery Challenge · cache incident evidence")).to_be_visible()
                await expect(page.locator("#status")).to_have_text("Connected to Bash")
                await page.set_viewport_size({"width": 1366, "height": 690})
                await workspace_fits()
                await expect(page.get_by_role("button", name="Validate")).to_be_in_viewport()
                await capture("workspace-long-1366x690")
                await page.set_viewport_size({"width": 1536, "height": 864})
                await workspace_fits()
                await page.set_viewport_size({"width": 1920, "height": 1080})
                await workspace_fits()
                await capture("workspace-long-1920x1080")
                await page.set_viewport_size({"width": 1366, "height": 768})
                await navigation("Progress").click()
                for label in ("Validation attempts and hint use", "Recent validation, hint and reset events"):
                    table = page.get_by_role("region", name=label)
                    await expect(table).to_be_visible()
                    self.assertTrue(await table.evaluate("table => table.scrollHeight > table.clientHeight"))
                await expect(page.get_by_role("heading", name="Recent activity")).to_be_in_viewport()
                await capture("progress-long-history")
                await navigation("Workspace").click()
                cdp = await page.context.new_cdp_session(page)
                for scale in (1.25, 1.5, 2):
                    if native_zoom:
                        await set_browser_zoom(scale)
                    else:
                        await cdp.send("Emulation.setDeviceMetricsOverride", {
                            "width": round(1366 / scale), "height": round(768 / scale),
                            "deviceScaleFactor": scale, "mobile": False,
                        })
                    await workspace_fits()
                    self.assertAlmostEqual(await page.evaluate("innerWidth"), round(1366 / scale), delta=2)
                    await expect(page.get_by_role("tab", name="Theory")).to_be_in_viewport()
                    skills = page.get_by_role("tab", name="Essential Linux Skills")
                    await expect(skills).to_be_in_viewport(ratio=1)
                    await skills.click()
                    await expect(page.get_by_role("heading", name="Essential Linux Skills")).to_be_in_viewport()
                    await page.get_by_role("tab", name="Exercise", exact=True).click()
                    await expect(page.get_by_role("button", name="Validate")).to_be_in_viewport()
                    await expect(page.get_by_role("button", name="Reset output")).to_be_in_viewport()
                    instructions = page.get_by_role("region", name="Exercise instructions")
                    self.assertGreaterEqual((await instructions.bounding_box())["height"], 38)
                    if visual_dir:
                        image = await cdp.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
                        (Path(visual_dir) / f"workspace-zoom-{round(scale * 100)}.png").write_bytes(
                            base64.b64decode(image["data"])
                        )
                await navigation("Progress").click()
                await page.locator("#progress-topics summary").click()
                table = page.get_by_role("region", name="Activity coverage by tool and concept")
                await expect(table).to_be_visible()
                self.assertTrue(await table.evaluate("table => table.scrollWidth <= table.clientWidth + 1"))
                await table.scroll_into_view_if_needed()
                await expect(table).to_be_in_viewport()
                if visual_dir:
                    image = await cdp.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
                    (Path(visual_dir) / "progress-coverage-zoom-200.png").write_bytes(base64.b64decode(image["data"]))
                if native_zoom:
                    await set_browser_zoom(1)
                else:
                    await cdp.send("Emulation.clearDeviceMetricsOverride")
                await page.clock.install()
                await page.goto(self.base)
                await expect(page.get_by_role("heading", name="Overview")).to_be_visible()
                # Seed a previously recorded total and a short interval covered by another tab.
                await page.evaluate("""() => localStorage.setItem('academy.practiceTime', JSON.stringify({
                    total: 3590000, through: performance.timeOrigin + performance.now() + 15000,
                }))""")
                await page.clock.run_for(20000)
                time_value = page.locator("#practice-time")
                await expect(time_value).to_have_text("59 min")
                await page.clock.run_for(10000)
                await expect(time_value).to_have_text("1 h 0 min")
                await capture("overview-practice-time")
                await page.evaluate("""() => {
                    Object.defineProperty(document, 'visibilityState', {value: 'hidden'});
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
                await page.clock.fast_forward(120000)
                await expect(time_value).to_have_text("1 h 2 min")
                saved_at_exit = await page.evaluate("""async () => {
                    const key = 'academy.practiceTime';
                    window.dispatchEvent(new PageTransitionEvent('pagehide'));
                    return navigator.locks.request(key, () => localStorage.getItem(key));
                }""")
                await page.clock.fast_forward(120000)
                self.assertEqual(await page.evaluate("localStorage.getItem('academy.practiceTime')"), saved_at_exit)
                await page.reload()
                await expect(time_value).to_have_text("1 h 2 min")
                await page.get_by_role("button", name="Sign out").click()
                await expect(username_field).to_be_visible()
                await username_field.fill("learner")
                await password_field.fill(self.password)
                await page.get_by_role("button", name="Sign in").click()
                await expect(time_value).to_have_text("1 h 2 min")
                self.assertEqual(errors, [])
            finally:
                if browser is None:
                    await context.close()
                else:
                    await browser.close()


class RankingTest(unittest.TestCase):
    def test_published_example(self):
        expected = {
            0: ("Initiate", "I"), 25: ("Operator", "I"), 50: ("Sentinel", "I"),
            75: ("Daemon", "I"), 100: ("Warden", "I"), 105: ("Warden", "II"),
            125: ("Architect", "I"), 150: ("Sovereign", "I"), 175: ("ROOT", "I"),
            195: ("ROOT", "V"), 200: ("ROOT", "V"),
        }
        for count, value in expected.items():
            result = rank(count, 200)
            self.assertEqual((result["name"], result["subdivision"]), value)
        self.assertEqual(rank(199, 200)["percent"], 99)
        self.assertEqual(rank(200, 200)["percent"], 100)
        self.assertEqual(rank(0, 12)["next"], {"name": "Initiate", "subdivision": "IV", "remaining": 1})
        self.assertIsNone(rank(200, 200)["next"])


    def test_medals_follow_rank_in_all_star_subdivisions(self):
        base = ["herald.webp", "guardian.webp", "crusader.webp", "archon.webp",
                "legend.webp", "ancient.webp", "divine.webp", "immortal.webp"]
        for division in range(40):
            result = rank(division * 5, 200)
            expected = base[division // 5]
            self.assertEqual(result["medal"], "medal-academy-" + expected)
            self.assertEqual(result["stars"], division % 5 + 1)
        self.assertEqual(rank(200, 200)["medal"], "medal-academy-immortal.webp")
