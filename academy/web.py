import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import os
import ssl
import struct
import time
from pathlib import Path
from typing import Callable

from aiohttp import WSMsgType, web

from .auth import APPEARANCES, Sessions, account_username, display_name, new_password, password_verifier
from .catalog import register_catalog
from .migrations import migrate
from .broker import FRAME_LIMIT
from .config import concrete_address, direct_http_origin, listener_endpoint, public_host
from .course import COURSE_PATH, VALIDATOR_SOCKET, Progress
from .course_web import add_course_routes, prepare_account_evidence
from .distribution import CourseRuntime, InstalledCatalog, packaged_installation, portable_course
from .ranked_state import RankedState, initialize, transaction

COOKIE = "__Host-academy"
HTTP_COOKIE = "academy-http"
STATIC = Path(__file__).parent / "static"
CLIENT_ADDRESS = web.RequestKey("client_address", str) if hasattr(web, "RequestKey") else "client_address"


@dataclass(frozen=True)
class CourseAccount:
    progress: Callable[[], Progress]
    ranked: RankedState | None

    def ensure_profile(self, now):
        if self.ranked is not None and not self.ranked.has_profile():
            self.ranked.create_profile(now, self.progress())


def create_app(origin, store, broker_path, trusted_proxy=None, course=None, runtime=None, *,
               ranked=None, accounts=None, operation=None, prepare_login=None, proxy_client_ip=False):
    operation = operation if operation is not None else asyncio.Lock()
    if course is not None and accounts is None:
        progress, _ = course
        accounts = {"learner": CourseAccount(runtime.refresh if runtime else lambda: progress, ranked)}
    direct_http = origin is None
    if direct_http and trusted_proxy is not None:
        raise ValueError("Direct HTTP cannot use a reverse proxy.")
    host = None if direct_http else public_host(origin)
    cookie = HTTP_COOKIE if direct_http else COOKIE
    trusted_address = concrete_address(trusted_proxy) if trusted_proxy is not None else None
    attached = asyncio.Lock()
    login_lock = asyncio.Lock()
    login_after = OrderedDict()

    @web.middleware
    async def guard(request, handler):
        hosts = request.headers.getall("Host", [])
        if len(hosts) != 1:
            raise web.HTTPForbidden()
        transport = request.transport
        peer = transport.get_extra_info("peername") if transport else None
        client = str(concrete_address(peer[0])) if peer else None
        expected_origin = origin
        if direct_http:
            destination = transport.get_extra_info("sockname") if transport else None
            expected_origin = direct_http_origin(hosts[0], destination)
            if expected_origin is None or request.secure:
                raise web.HTTPForbidden()
        elif hosts[0] != host:
            raise web.HTTPForbidden()
        elif trusted_address is None:
            if not request.secure:
                raise web.HTTPForbidden()
        else:
            if client != str(trusted_address):
                raise web.HTTPForbidden()
            if request.headers.getall("X-Forwarded-Proto", []) != ["https"]:
                raise web.HTTPForbidden()
            request = request.clone(scheme="https")
            if proxy_client_ip:
                values = request.headers.getall("X-Real-IP", [])
                try:
                    client = str(concrete_address(values[0])) if len(values) == 1 else None
                except ValueError:
                    client = None
                if client is None:
                    raise web.HTTPForbidden()
        request[CLIENT_ADDRESS] = client
        if request.method not in ("GET", "HEAD", "OPTIONS") or request.path == "/terminal":
            if request.headers.getall("Origin", []) != [expected_origin]:
                raise web.HTTPForbidden()
        return await handler(request)

    async def secure_headers(request, response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if not direct_http:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; font-src 'self'; img-src 'self' data:; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'"
        )

    async def index(request):
        if store.valid(request.cookies.get(cookie)):
            page = "terminal.html"
        else:
            page = "setup.html" if store.setup_pending() else "login.html"
        return web.FileResponse(STATIC / page)

    def throttle(request):
        now = time.monotonic()
        while login_after and next(iter(login_after.values())) <= now:
            login_after.popitem(last=False)
        client = request[CLIENT_ADDRESS]
        if login_lock.locked() or client in login_after or len(login_after) >= 256:
            raise web.HTTPTooManyRequests(text="Wait briefly before trying again.")
        login_after[client] = now + 1

    async def account_data(request, allowed):
        try:
            data = await request.json()
        except (ValueError, UnicodeError):
            raise web.HTTPBadRequest(text="Invalid account request.") from None
        if not isinstance(data, dict) or not data or data.keys() - allowed:
            raise web.HTTPBadRequest(text="Invalid account request.")
        return data

    async def setup(request):
        if not store.setup_pending():
            raise web.HTTPConflict(text="Academy setup has already been completed.")
        data = await account_data(request, {"key", "username", "display_name", "password", "confirm_password"})
        if not store.setup_key_matches(data.get("key")):
            raise web.HTTPForbidden(text="Open the private setup link provided by the installation owner.")
        try:
            username = account_username(data.get("username"))
            name = display_name(data.get("display_name"))
            password = new_password(data.get("password"), data.get("confirm_password"))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        throttle(request)
        async with login_lock:
            verifier = await asyncio.to_thread(password_verifier, password)
            account = (accounts or {}).get("learner")
            initialize_profile = account.ranked.insert_profile if account and account.ranked else None
            if not store.initialize_owner(username, name, verifier, int(time.time()), initialize_profile):
                raise web.HTTPConflict(text="Academy setup has already been completed.")
        # Use the standard sign-in path to prepare evidence and attach the learner environment.
        return web.json_response({"username": username}, status=201)

    def require_user(request):
        username = store.username(request.cookies.get(cookie))
        if username is None:
            raise web.HTTPUnauthorized()
        return username

    async def account_view(request):
        return web.json_response(store.account(require_user(request)))

    async def update_account(request):
        username = require_user(request)
        data = await account_data(request, {"display_name", "appearance"})
        try:
            name = display_name(data["display_name"]) if "display_name" in data else None
            appearance = data.get("appearance")
            if "appearance" in data and (not isinstance(appearance, str) or appearance not in APPEARANCES):
                raise ValueError("Choose an available appearance.")
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        if require_user(request) != username:
            raise web.HTTPUnauthorized()
        return web.json_response(store.preferences(username, name, appearance))

    async def change_password(request):
        username = require_user(request)
        data = await account_data(request, {"current_password", "password", "confirm_password"})
        current = data.get("current_password")
        try:
            if not isinstance(current, str) or not 1 <= len(current) <= 128:
                raise ValueError("Enter your current password.")
            current.encode("utf-8")
            password = new_password(data.get("password"), data.get("confirm_password"))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        throttle(request)
        async with login_lock:
            if not await asyncio.to_thread(store.matches, current, store.password_record(username)):
                raise web.HTTPForbidden(text="The current password is incorrect.")
            verifier = await asyncio.to_thread(password_verifier, password)
            if require_user(request) != username:
                raise web.HTTPUnauthorized()
            token = request.cookies.get(cookie)
            store.change_password(username, verifier, keep=store.token_digest(token))
        return web.json_response({"changed": True})

    async def login(request):
        form = await request.post()
        password = form.get("password")
        # Keep password-only clients compatible with the existing learner login.
        username = form.get("username", "learner")
        if (not isinstance(username, str) or not 1 <= len(username) <= 32
                or not isinstance(password, str) or not 1 <= len(password) <= 128):
            raise web.HTTPBadRequest(text="Enter a username and password.")
        throttle(request)
        async with login_lock:
            if not await asyncio.to_thread(store.matches, password, store.password_record(username)):
                raise web.HTTPUnauthorized(text="Invalid username or password.")
            profile = store.profile(username)
            if operation.locked():
                raise web.HTTPConflict(text="Wait for the current exercise operation to finish.")
            # Release the previous terminal before preparing the next sign-in.
            store.clear()
            async with attached:
                if prepare_login is not None:
                    async with operation:
                        await prepare_login(accounts[profile])
                if accounts:
                    account = accounts[profile]
                    now = int(time.time())
                    account.ensure_profile(now)
                    if account.ranked is not None:
                        account.ranked.apply_decay(now, authenticated_activity=True)
                token = store.issue(username)
                if accounts and account.ranked is not None:
                    try:
                        with transaction(account.ranked.db):
                            account.ranked.rewards.login(now)
                    except Exception:
                        store.revoke(token)
                        raise
            response = web.HTTPSeeOther("/")
            response.set_cookie(
                cookie, token, secure=not direct_http, httponly=True, samesite="Strict", path="/",
                max_age=store.lifetime if form.get("remember") == "on" or "username" not in form else None,
            )
            raise response

    async def logout(request):
        store.revoke(request.cookies.get(cookie))
        response = web.HTTPSeeOther("/")
        response.set_cookie(cookie, "", secure=not direct_http, httponly=True, samesite="Strict", max_age=0)
        raise response

    async def terminal(request):
        token = request.cookies.get(cookie)
        if not store.valid(token):
            raise web.HTTPUnauthorized()
        if attached.locked():
            raise web.HTTPConflict(text="A terminal is already open.")
        ws = web.WebSocketResponse(
            heartbeat=20, max_msg_size=FRAME_LIMIT + 1, compress=False, writer_limit=32768,
        )
        if not ws.can_prepare(request).ok:
            raise web.HTTPBadRequest()

        async with attached:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_unix_connection(broker_path), timeout=3,
                )
            except (OSError, TimeoutError):
                raise web.HTTPServiceUnavailable(text="Terminal service unavailable.") from None
            try:
                await ws.prepare(request)

                async def receive():
                    async for message in ws:
                        if message.type != WSMsgType.BINARY or not store.valid(token):
                            return
                        frame = message.data
                        if not 1 <= len(frame) <= FRAME_LIMIT:
                            return
                        writer.write(struct.pack("!H", len(frame)) + frame)
                        await asyncio.wait_for(writer.drain(), timeout=5)

                async def send():
                    while data := await reader.read(16384):
                        await asyncio.wait_for(ws.send_bytes(data), timeout=10)

                async def authorize():
                    while store.valid(token):
                        await asyncio.sleep(1)

                tasks = [asyncio.create_task(fn()) for fn in (receive, send, authorize)]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                writer.close()
                await ws.close()
            return ws

    async def cleanup(app):
        store.db.close()

    app = web.Application(middlewares=[guard], client_max_size=2048)
    app.on_response_prepare.append(secure_headers)
    app.on_cleanup.append(cleanup)
    if prepare_login is not None:
        async def restore_evidence(app):
            saved = store.db.execute(
                "SELECT username FROM sessions WHERE expires > ? LIMIT 1", (int(time.time()),),
            ).fetchone()
            profile = store.profile(saved[0]) if saved else None
            if profile in accounts:
                async with operation:
                    await prepare_login(accounts[profile])

        app.on_startup.append(restore_evidence)
    app.add_routes([
        web.get("/", index), web.post("/login", login), web.post("/logout", logout),
        web.post("/setup", setup), web.get("/account", account_view),
        web.post("/account", update_account), web.post("/account/password", change_password),
        web.get("/terminal", terminal), web.static("/assets", STATIC / "assets"),
    ])
    if course is not None:
        _, socket_path = course
        add_course_routes(app, store, accounts, socket_path, cookie, operation, runtime.info if runtime else None)
    return app


def run(factory):
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    mode = os.environ.get("ACADEMY_MODE", "proxy")
    if mode not in ("http", "proxy", "direct"):
        raise ValueError("ACADEMY_MODE must be http, proxy or direct.")
    origin = None if mode == "http" else os.environ["ACADEMY_ORIGIN"]
    bind, port = listener_endpoint(os.environ)
    if origin is not None:
        public_host(origin)
    if mode == "direct":
        proxy = None
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(credentials / "tls.crt", credentials / "tls.key")
    elif mode == "proxy":
        proxy = os.environ["ACADEMY_TRUSTED_PROXY"]
        tls = None
    else:
        proxy = None
        tls = None
    app = factory(origin, credentials, Path(os.environ["STATE_DIRECTORY"]), proxy)
    web.run_app(
        app, host=bind, port=port, ssl_context=tls,
        access_log=None, shutdown_timeout=5,
    )


def load_ranked(db):
    initialize(db)
    ranked = RankedState(db)
    ranked.restore_suspended_activity()
    return ranked


def installed_app(origin, credentials, state, proxy):
    database = state / "academy.sqlite"
    migrate(database)
    store = Sessions(database, credentials / "verifier")
    runtime = CourseRuntime(store.db, InstalledCatalog()) if packaged_installation() else None
    if runtime:
        course = runtime.progress
    else:
        manifest = portable_course(COURSE_PATH)
        if "career" not in manifest:
            register_catalog(store.db, manifest)
        course = Progress(store.db, manifest)
    async def select_evidence(account):
        await prepare_account_evidence(account, VALIDATOR_SOCKET)

    return create_app(origin, store, "/run/linux-academy-pty.sock", proxy,
                      (course, VALIDATOR_SOCKET), runtime=runtime, ranked=load_ranked(store.db),
                      prepare_login=select_evidence, proxy_client_ip=os.environ.get("ACADEMY_PROXY_CLIENT_IP") == "1")


def main():
    run(installed_app)


if __name__ == "__main__":
    main()
