"""Shared helpers for routes: CSRF, flash messages, the logged-in admin, rendering."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

from ..service import Actor


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        request.session["csrf"] = token
    return token


def check_csrf(request: Request, token: str | None) -> None:
    expected = request.session.get("csrf")
    if not expected or not token or not secrets.compare_digest(expected, token):
        raise HTTPException(status_code=400, detail="Form expired, please reload the page and try again.")


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append({"kind": kind, "message": message})


def pop_flashes(request: Request) -> list[dict]:
    return request.session.pop("flash", [])


def current_admin(request: Request) -> dict | None:
    aid = request.session.get("admin_id")
    if not aid:
        return None
    admin = request.app.state.service.get_admin(aid)
    if not admin or admin["session_version"] != request.session.get("admin_sv"):
        request.session.pop("admin_id", None)
        request.session.pop("admin_sv", None)
        return None
    return admin


class NeedsLogin(Exception):
    pass


def require_admin(request: Request) -> dict:
    admin = current_admin(request)
    if not admin:
        raise NeedsLogin()
    return admin


def admin_actor(admin: dict) -> Actor:
    return Actor("admin", admin["id"], admin["username"])


def render(request: Request, template: str, status_code: int = 200, **ctx: Any):
    templates = request.app.state.templates
    base = {
        "request": request,
        "csrf": csrf_token(request),
        "flashes": pop_flashes(request),
        "now": request.app.state.service.now(),
        "admin": current_admin(request),
        "settings": request.app.state.settings,
    }
    base.update(ctx)
    return templates.TemplateResponse(request, template, base, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)
