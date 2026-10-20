"""HTTP layer: agent ingest, the dashboard's read API, login, and the static frontend."""

from __future__ import annotations

import contextlib
import json
import secrets
import threading
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from . import __version__, auth, views
from .config import Settings
from .models import Batch, Sample
from .notify import Dispatcher, build
from .rules import Engine
from .store import Store

WEB = Path(__file__).parent / "web"
MAX_BODY = 2 * 1024 * 1024
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class Pulse:
    """Everything the server holds: store, alert engine, and the background loop."""

    def __init__(self, settings: Settings, store: Store | None = None, clock=time.time, log=print):
        self.settings = settings
        self.store = store or Store(settings.db)
        self.clock = clock
        self.log = log
        self.secret = settings.secret or self.store.get("secret")
        if not self.secret:
            self.secret = secrets.token_urlsafe(32)
            self.store.put("secret", self.secret)
        self.dispatcher = Dispatcher(build(settings.notify), self.store, settings, log=log)
        self.engine = Engine(self.store, settings, self.dispatcher, log=log)
        self.throttle = auth.Throttle()
        self._stop = threading.Event()
        self._cache: dict[str, tuple[float, dict]] = {}

    def now(self) -> int:
        return int(self.clock())

    def tick(self) -> None:
        self.engine.evaluate(self.now())
        self._cache.clear()

    def loop(self, every: float = 30) -> None:
        last_retention = 0.0
        while True:
            try:
                self.tick()
                if time.time() - last_retention > 3600:
                    self.store.retention(
                        self.now(), self.settings.raw_retention_h, self.settings.rollup_retention_d
                    )
                    last_retention = time.time()
            except Exception as e:  # keep the loop alive no matter what
                self.log(f"background loop: {e}")
            if self._stop.wait(every):
                return

    def cached(self, key: str, ttl: float, fn):
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        val = fn()
        self._cache[key] = (time.time(), val)
        return val


def create_app(
    settings: Settings, store: Store | None = None, *, background: bool = True, clock=time.time
) -> FastAPI:
    p = Pulse(settings, store, clock=clock)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        t = None
        if background:
            t = threading.Thread(target=p.loop, name="pulse-loop", daemon=True)
            t.start()
        yield
        p._stop.set()

    app = FastAPI(
        title="Pulse",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.pulse = p

    @app.middleware("http")
    async def headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = (
            CSP
            if not request.url.path.startswith("/api/docs")
            else (
                CSP.replace("script-src 'self'", "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net")
                .replace("style-src 'self'", "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net")
                .replace("img-src 'self' data:", "img-src 'self' data: https://fastapi.tiangolo.com")
            )
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def viewer(request: Request) -> None:
        if settings.public:
            return
        if not auth.check(p.secret, request.cookies.get(auth.COOKIE), p.clock()):
            raise HTTPException(401, "login required")

    def same_origin_post(request: Request) -> None:
        # A custom header can't be sent cross-site without a CORS preflight we never allow, so this
        # (plus SameSite=Strict on the cookie) shuts the door on CSRF for the few POST endpoints.
        if request.headers.get("x-pulse") != "1":
            raise HTTPException(403, "missing X-Pulse header")

    # ------------------------------------------------------------------------------------ agent side
    @app.post("/api/v1/ingest", tags=["agent"])
    async def ingest(request: Request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        host = p.store.host_by_token(token) if token else None
        if host is None:
            raise HTTPException(401, "unknown token")
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            raise HTTPException(413, "batch too large")
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "batch too large")
        try:
            data = json.loads(raw)
            samples = (
                Batch.model_validate(data).samples
                if isinstance(data, dict) and "samples" in data
                else [Sample.model_validate(data)]
            )
        except (ValueError, ValidationError) as e:
            raise HTTPException(422, f"invalid payload: {str(e)[:300]}") from None
        p.store.ingest(host["id"], samples, p.now())
        return {"accepted": len(samples)}

    # ------------------------------------------------------------------------------------ session
    @app.get("/api/v1/health", tags=["meta"])
    def health():
        return {"ok": True, "version": __version__, "hosts": len(p.store.hosts())}

    @app.get("/api/v1/session", tags=["session"])
    def session(request: Request):
        return {
            "title": settings.title,
            "public": settings.public,
            "password_set": bool(settings.password_hash),
            "authenticated": settings.public or auth.check(p.secret, request.cookies.get(auth.COOKIE)),
        }

    @app.post("/api/v1/login", tags=["session"], dependencies=[Depends(same_origin_post)])
    async def login(request: Request, response: Response):
        ip = request.client.host if request.client else "?"
        wait = p.throttle.wait_s(ip)
        if wait > 0:
            raise HTTPException(429, f"too many attempts, try again in {int(wait) + 1}s")
        try:
            password = (await request.json()).get("password", "")
        except ValueError:
            password = ""
        if not settings.password_hash or not auth.verify_password(str(password), settings.password_hash):
            p.throttle.fail(ip)
            raise HTTPException(401, "wrong password")
        p.throttle.ok(ip)
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        response.set_cookie(
            auth.COOKIE,
            auth.sign(p.secret),
            max_age=auth.SESSION_S,
            httponly=True,
            samesite="strict",
            secure=secure,
            path="/",
        )
        return {"ok": True}

    @app.post("/api/v1/logout", tags=["session"], dependencies=[Depends(same_origin_post)])
    def logout(response: Response):
        response.delete_cookie(auth.COOKIE, path="/")
        return {"ok": True}

    # ------------------------------------------------------------------------------------ dashboard
    @app.get("/api/v1/overview", tags=["dashboard"], dependencies=[Depends(viewer)])
    def overview():
        return p.cached("overview", 5, lambda: views.overview(p.store, p.engine, settings, p.now()))

    @app.get("/api/v1/hosts/{name}", tags=["dashboard"], dependencies=[Depends(viewer)])
    def host(name: str):
        d = views.host_detail(p.store, p.engine, settings, name, p.now())
        if d is None:
            raise HTTPException(404, "no such host")
        return d

    @app.get("/api/v1/hosts/{name}/series", tags=["dashboard"], dependencies=[Depends(viewer)])
    def host_series(name: str, range: str = Query("24h", pattern="^(1h|24h|7d|30d)$")):  # noqa: A002
        d = p.cached(f"series:{name}:{range}", 15, lambda: views.series(p.store, name, range, p.now()))
        if d is None:
            raise HTTPException(404, "no such host")
        return d

    @app.get("/api/v1/events", tags=["dashboard"], dependencies=[Depends(viewer)])
    def events(limit: int = Query(100, ge=1, le=500), host: str | None = None):
        hid = None
        if host:
            h = p.store.host(host)
            if h is None:
                raise HTTPException(404, "no such host")
            hid = h["id"]
        return {"events": p.store.events(limit=limit, host_id=hid)}

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
