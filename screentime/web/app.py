"""FastAPI application factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from ..backup import BackupScheduler
from ..clock import Clock, SystemClock, hhmm
from ..config import Settings
from ..db import Database
from ..router import make_router
from ..router.base import RouterClient
from ..router.sync import RouterSync
from ..service import ScreenTime
from ..tv import make_tv_client, store as tv_store
from ..tv.base import TvClient
from ..tv.worker import TvWorker
from . import admin, kids
from .deps import NeedsLogin, redirect, render

HERE = Path(__file__).parent
SESSION_MAX_AGE = 30 * 24 * 3600


def fmt_duration(seconds: int | None) -> str:
    seconds = max(0, int(seconds or 0))
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    if h:
        return f"{h}h {m:02d}m"
    return f"{m} min"


def create_app(settings: Settings, *, clock: Clock | None = None, router: RouterClient | None = None,
               tv_client: TvClient | None = None, start_sync: bool = True) -> FastAPI:
    clock = clock or SystemClock()
    db = Database(settings.db_path)
    service = ScreenTime(db, clock, settings.tz)
    router = router or make_router(settings)
    tv = TvWorker(service, db, clock, tv_client or make_tv_client(settings))
    sync = RouterSync(service, router, clock, db, interval=settings.reconcile_interval,
                      held_macs=tv.held_macs, on_clients=lambda clients: tv_store.record_seen_hosts(db, clients))
    tv.on_handled = sync.trigger

    def on_change() -> None:
        tv.trigger()  # the TV first: the router holds a locking TV back until it's switched off
        sync.trigger()

    service.on_change = on_change
    backups = BackupScheduler(db, settings.backup_dir, clock, settings.tz, settings.backup_keep)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_sync:
            tv.start()
            sync.start()
            backups.start()
        yield
        if start_sync:
            sync.stop()
            tv.stop()
            backups.stop()

    app = FastAPI(title="Screen time", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="screentime",
                       max_age=SESSION_MAX_AGE, same_site="strict", https_only=False)
    app.state.settings = settings
    app.state.service = service
    app.state.sync = sync
    app.state.tv = tv
    app.state.backups = backups
    app.state.router = router

    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters["hhmm"] = lambda ts: hhmm(ts, settings.tz) if ts else ""
    templates.env.filters["duration"] = fmt_duration
    templates.env.filters["minutes"] = lambda s: max(0, int(s or 0)) // 60
    app.state.templates = templates

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    app.include_router(kids.router)
    app.include_router(admin.router)

    @app.exception_handler(NeedsLogin)
    async def _needs_login(request: Request, exc: NeedsLogin):
        return redirect("/admin/login")

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        return render(request, "error.html", status_code=exc.status_code, message=exc.detail)

    @app.get("/healthz")
    def healthz():
        h = sync.health
        return {"ok": True, "router_ok": h.ok, "router_alert": h.alert}

    return app


def build() -> FastAPI:
    """Entry point for ``uvicorn screentime.web.app:build --factory``."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app(Settings.from_env())


__all__ = ["create_app", "build", "HTMLResponse"]
