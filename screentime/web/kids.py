"""The kids' screen: pick yourself, enter your PIN, start or stop."""

from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request

from ..clock import hhmm
from ..schedule import bedtime_ends_at
from ..service import RuleError
from .deps import check_csrf, flash, redirect, render

router = APIRouter()


def rule_message(e: RuleError, tz) -> str:
    i = e.info
    until = hhmm(i["until"], tz) if i.get("until") else ""
    return {
        "bad_pin": "Wrong PIN, try again.",
        "pin_locked": f"Too many wrong PINs. Try again at {until}.",
        "no_time": "No time left today.",
        "device_busy": f"{i.get('device', 'That device')} is in use — {i.get('kid', 'someone')} is watching "
                       f"until {until}.",
        "kid_busy": "You're already watching on another device.",
        "bedtime": "It's bedtime — no screen time now.",
        "device_unlocked": f"{i.get('device', 'That device')} is unlocked by a parent right now.",
        "not_found": "That doesn't exist any more.",
    }.get(e.code, str(e))


def _kid_or_404(request: Request, kid_id: int) -> dict:
    try:
        return request.app.state.service.kid_status(kid_id)
    except RuleError:
        raise HTTPException(404, "Not found")


@router.get("/")
def index(request: Request):
    svc = request.app.state.service
    kids = [svc.kid_status(k["id"]) for k in svc.list_kids()]
    return render(request, "kids_index.html", kids=kids)


def _kid_page(request: Request, kid_id: int, status_code: int = 200):
    svc = request.app.state.service
    status = _kid_or_404(request, kid_id)
    bedtime_until = bedtime_ends_at(svc.now(), svc.get_bedtimes(), svc.tz)
    return render(request, "kid.html", status_code=status_code, s=status, devices=svc.list_devices(),
                  bedtime_until=bedtime_until)


@router.get("/kid/{kid_id}")
def kid_page(request: Request, kid_id: int):
    return _kid_page(request, kid_id)


@router.post("/kid/{kid_id}/start")
def kid_start(request: Request, kid_id: int, device_id: int = Form(0), pin: str = Form(""),
              csrf: str = Form("")):
    check_csrf(request, csrf)
    svc = request.app.state.service
    _kid_or_404(request, kid_id)
    try:
        svc.start_session(kid_id, device_id, pin)
    except RuleError as e:
        flash(request, rule_message(e, svc.tz), "error")
        return _kid_page(request, kid_id, status_code=422)
    return redirect(f"/kid/{kid_id}")


@router.post("/kid/{kid_id}/stop")
def kid_stop(request: Request, kid_id: int, pin: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    svc = request.app.state.service
    status = _kid_or_404(request, kid_id)
    if not status["session"]:
        return redirect(f"/kid/{kid_id}")
    try:
        svc.stop_session(status["session"]["id"], pin=pin)
    except RuleError as e:
        flash(request, rule_message(e, svc.tz), "error")
        return _kid_page(request, kid_id, status_code=422)
    flash(request, "Stopped. Your leftover time is saved for later today.", "ok")
    return redirect(f"/kid/{kid_id}")


@router.get("/api/kid/{kid_id}/status")
def kid_status_api(request: Request, kid_id: int):
    s = _kid_or_404(request, kid_id)
    return {
        "now": s["now"],
        "remaining_s": s["remaining_s"],
        "session": ({"device": s["session"]["device"], "ends_at": s["session"]["ends_at"]}
                    if s["session"] else None),
    }
