"""The admin area: one or more parent accounts."""

from __future__ import annotations

import ipaddress
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request

from .. import audit
from ..clock import day_bounds, hhmm, local_dt
from ..schedule import WEEKDAYS, infer_mode_fields
from ..service import RuleError
from ..tv import store as tv_store
from .deps import admin_actor, check_csrf, flash, redirect, render, require_admin

router = APIRouter(prefix="/admin")

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
BONUS_BUTTONS = (15, 30, 60)
UNLOCK_PRESETS = ((30, "30 min"), (60, "1 hour"), (120, "2 hours"))

ACTION_LABELS = {
    "session_start": "Started watching",
    "session_end": "Stopped watching",
    "unlock": "Unlocked",
    "unlock_end": "Unlock ended",
    "lock": "Locked",
    "bonus": "Bonus time",
    "kid_create": "Added kid",
    "kid_update": "Changed kid",
    "kid_delete": "Removed kid",
    "kid_pin_change": "Changed PIN",
    "override_set": "One-off allowance",
    "device_create": "Added device",
    "device_update": "Changed device",
    "device_delete": "Removed device",
    "bedtime_set": "Changed bedtime",
    "admin_create": "Added admin",
    "admin_delete": "Removed admin",
    "admin_password_change": "Changed password",
    "login_locked": "Login locked (wrong password)",
    "pin_locked": "PIN locked (wrong PIN)",
    "sync_pause": "Paused router sync",
    "sync_resume": "Resumed router sync",
    "access_control_force_enable": "Turned on Access Control anyway",
    "router_error": "Router not responding",
    "router_recovered": "Router back in sync",
    "tv_pair": "Paired TV",
    "tv_unpair": "Unpaired TV",
    "tv_off": "TV switched off",
}

TV_STATUS = {
    "paired": "Paired",
    "unpaired": "Not paired",
    "pairing": "Accept the prompt on the TV with the remote…",
    "refused": "Refused on the TV",
    "unreachable": "TV not reachable — is it on, with an address on the home network?",
    "no_answer": "No answer on the TV",
    "key_rejected": "Not paired — pair again",
}

TV_TEST_FLASH = {
    "ok": ("Sent. Check the TV.", "ok"),
    "unreachable": ("TV not reachable — is it on, with an address on the home network?", "error"),
    "key_rejected": ("The TV no longer accepts this app. Pair again.", "error"),
    "not_paired": ("Pair the TV first.", "error"),
}

END_REASONS = {
    "stopped": "stopped", "time_up": "time ran out", "bedtime": "bedtime", "midnight": "midnight",
    "admin_end": "ended by a parent", "admin_lock": "locked by a parent", "admin_unlock": "a parent unlocked",
    "timer": "timer ran out", "replaced": "replaced by a new unlock", "device_removed": "device removed",
    "tv_off": "TV switched off", "tv_lost": "TV switched off",
}


def _svc(request: Request):
    return request.app.state.service


def _fail(request: Request, e: RuleError, back: str):
    flash(request, str(e) if str(e) != e.code else e.code.replace("_", " "), "error")
    return redirect(back)


# ------------------------------------------------------------------ login

@router.get("/login")
def login_form(request: Request):
    return render(request, "admin_login.html", no_admins=not _svc(request).list_admins())


@router.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    svc = _svc(request)
    try:
        admin = svc.authenticate(username, password)
    except RuleError as e:
        msg = ("Too many attempts. Try again at " + hhmm(e.info["until"], svc.tz) + "."
               if e.code == "login_locked" else "Wrong username or password.")
        flash(request, msg, "error")
        return render(request, "admin_login.html", status_code=422, no_admins=False, username=username)
    request.session["admin_id"] = admin["id"]
    request.session["admin_sv"] = admin["session_version"]
    return redirect("/admin")


@router.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    check_csrf(request, csrf)
    request.session.pop("admin_id", None)
    request.session.pop("admin_sv", None)
    return redirect("/admin/login")


# ------------------------------------------------------------------ now

@router.get("")
def now_page(request: Request, admin: dict = Depends(require_admin)):
    svc = _svc(request)
    sync = request.app.state.sync
    kids = [svc.kid_status(k["id"]) for k in svc.list_kids()]
    tvs = {t.device_id: t for t in tv_store.all_tvs(svc.db)}
    return render(request, "admin_now.html", devices=svc.list_devices(), kids=kids, health=sync.health, tvs=tvs,
                  paused_until=sync.paused_until(), bonus_buttons=BONUS_BUTTONS,
                  unlock_presets=UNLOCK_PRESETS, tab="now")


@router.get("/router")
def router_page(request: Request, admin: dict = Depends(require_admin)):
    sync = request.app.state.sync
    settings = request.app.state.settings
    fake = request.app.state.router if settings.router_mode == "fake" else None
    return render(request, "admin_router.html", health=sync.health, paused_until=sync.paused_until(),
                  clients=sync.clients, fake=fake, router_host=settings.router_host,
                  router_mode=settings.router_mode, tab="router")


def _int_or_none(v: str) -> int | None:
    v = (v or "").strip()
    if not v:
        return None
    try:
        return int(v)
    except ValueError:
        raise RuleError("invalid", "Please enter a whole number of minutes")


@router.post("/device/{device_id}/unlock")
def device_unlock(request: Request, device_id: int, minutes: str = Form(""), csrf: str = Form(""),
                  admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    try:
        _svc(request).unlock(device_id, admin_actor(admin), _int_or_none(minutes))
    except RuleError as e:
        return _fail(request, e, "/admin")
    return redirect("/admin")


@router.post("/device/{device_id}/lock")
def device_lock(request: Request, device_id: int, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    try:
        _svc(request).lock(device_id, admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, "/admin")
    return redirect("/admin")


@router.post("/device/{device_id}/end")
def device_end(request: Request, device_id: int, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    svc = _svc(request)
    try:
        st = svc.device_state(device_id)
        if st["session"]:
            svc.stop_session(st["session"]["id"], actor=admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, "/admin")
    return redirect("/admin")


@router.post("/kid/{kid_id}/bonus")
def kid_bonus(request: Request, kid_id: int, minutes: str = Form(""), note: str = Form(""),
              back: str = Form("/admin"), csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    back = back if back.startswith("/admin") else "/admin"
    svc = _svc(request)
    try:
        stored = svc.add_bonus(kid_id, _int_or_none(minutes) or 0, note, admin_actor(admin))
        name = svc.get_kid(kid_id)["name"]
        flash(request, f"{'+' if stored > 0 else ''}{stored} min for {name}.", "ok")
    except RuleError as e:
        return _fail(request, e, back)
    return redirect(back)


@router.post("/sync/pause")
def sync_pause(request: Request, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    request.app.state.sync.pause(admin_actor(admin), minutes=15)
    flash(request, "Router sync paused for 15 minutes. You can use the router's own web page now.", "ok")
    return redirect("/admin/router")


@router.post("/sync/resume")
def sync_resume(request: Request, back: str = Form("/admin/router"), csrf: str = Form(""),
                admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    request.app.state.sync.resume(admin_actor(admin))
    return redirect(back if back.startswith("/admin") else "/admin/router")


@router.post("/sync/force-enable")
def sync_force(request: Request, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    request.app.state.sync.force_enable(admin_actor(admin))
    return redirect("/admin/router")


# ------------------------------------------------------------------ kids

def _schedule_fields(form) -> tuple[str, dict]:
    mode = form.get("mode", "daily")
    try:
        if mode == "daily":
            return mode, {"daily": int(form.get("daily") or 0)}
        if mode == "weekday_weekend":
            return mode, {"weekday": int(form.get("weekday") or 0), "weekend": int(form.get("weekend") or 0)}
        if mode == "per_day":
            return mode, {"per_day": {d: int(form.get(d) or 0) for d in WEEKDAYS}}
    except ValueError:
        raise RuleError("invalid", "Allowances must be whole numbers of minutes")
    raise RuleError("invalid", "Pick how the allowance is set")


def _kid_form_ctx(kid: dict | None, form=None) -> dict:
    days = kid["days"] if kid else dict.fromkeys(WEEKDAYS, 60)
    fields = infer_mode_fields(days)
    values = {
        "name": kid["name"] if kid else "",
        "color": kid["color"] if kid else "#4f7cff",
        "mode": kid["schedule_mode"] if kid else "daily",
        "daily": fields["daily"], "weekday": fields["weekday"], "weekend": fields["weekend"], **days,
    }
    if form is not None:
        values.update({k: form.get(k) for k in values if form.get(k) is not None})
    return {"kid": kid, "v": values, "weekdays": list(zip(WEEKDAYS, DAY_NAMES)), "tab": "kids"}


@router.get("/kids")
def kids_list(request: Request, admin: dict = Depends(require_admin)):
    svc = _svc(request)
    kids = [svc.kid_status(k["id"]) for k in svc.list_kids()]
    return render(request, "admin_kids.html", kids=kids, day_names=list(zip(WEEKDAYS, DAY_NAMES)), tab="kids")


@router.get("/kids/new")
def kid_new_form(request: Request, admin: dict = Depends(require_admin)):
    return render(request, "admin_kid_edit.html", **_kid_form_ctx(None))


@router.post("/kids/new")
async def kid_new(request: Request, admin: dict = Depends(require_admin)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    try:
        mode, fields = _schedule_fields(form)
        kid_id = _svc(request).create_kid(form.get("name", ""), form.get("pin", ""), mode, fields,
                                          form.get("color", "#4f7cff"), admin_actor(admin))
    except RuleError as e:
        flash(request, str(e), "error")
        return render(request, "admin_kid_edit.html", status_code=422, **_kid_form_ctx(None, form))
    flash(request, "Kid added.", "ok")
    return redirect(f"/admin/kids/{kid_id}")


def _kid_or_404(request: Request, kid_id: int) -> dict:
    try:
        return _svc(request).get_kid(kid_id)
    except RuleError:
        raise HTTPException(404, "Not found")


@router.get("/kids/{kid_id}")
def kid_edit_form(request: Request, kid_id: int, admin: dict = Depends(require_admin)):
    svc = _svc(request)
    kid = _kid_or_404(request, kid_id)
    return render(request, "admin_kid_edit.html", overrides=svc.list_overrides(kid_id),
                  status=svc.kid_status(kid_id), today=svc.today(), bonus_buttons=BONUS_BUTTONS,
                  **_kid_form_ctx(kid))


@router.post("/kids/{kid_id}")
async def kid_edit(request: Request, kid_id: int, admin: dict = Depends(require_admin)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    svc = _svc(request)
    kid = _kid_or_404(request, kid_id)
    actor = admin_actor(admin)
    try:
        mode, fields = _schedule_fields(form)
        svc.update_kid(kid_id, name=form.get("name", ""), color=form.get("color", kid["color"]), mode=mode,
                       days=fields, actor=actor)
        if form.get("pin"):
            svc.set_pin(kid_id, form.get("pin"), actor)
    except RuleError as e:
        flash(request, str(e), "error")
        return render(request, "admin_kid_edit.html", status_code=422, overrides=svc.list_overrides(kid_id),
                      status=svc.kid_status(kid_id), today=svc.today(), bonus_buttons=BONUS_BUTTONS,
                      **_kid_form_ctx(kid, form))
    flash(request, "Saved.", "ok")
    return redirect(f"/admin/kids/{kid_id}")


@router.post("/kids/{kid_id}/override")
def kid_override(request: Request, kid_id: int, date_: str = Form("", alias="date"), minutes: str = Form(""),
                 csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    try:
        _svc(request).set_override(kid_id, date_, _int_or_none(minutes), admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, f"/admin/kids/{kid_id}")
    return redirect(f"/admin/kids/{kid_id}")


@router.post("/kids/{kid_id}/delete")
def kid_delete(request: Request, kid_id: int, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    try:
        _svc(request).delete_kid(kid_id, admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, "/admin/kids")
    flash(request, "Kid removed. Their history is kept.", "ok")
    return redirect("/admin/kids")


# ------------------------------------------------------------------ devices

def _parse_macs(form) -> list[str]:
    macs = [m.strip() for m in (form.get("macs") or "").replace(",", "\n").splitlines()]
    macs += [m for m in form.getlist("client_mac")]
    return [m for m in macs if m]


def _clients(request: Request, exclude: set[str]) -> list:
    return [c for c in request.app.state.sync.clients if c.mac not in exclude]


def _used_macs(request: Request) -> set[str]:
    return {m for d in _svc(request).list_devices() for m in d["macs"]}


@router.get("/devices")
def devices_list(request: Request, admin: dict = Depends(require_admin)):
    return render(request, "admin_devices.html", devices=_svc(request).list_devices(), tab="devices")


def _tv_fields(form) -> tuple[str | None, str | None]:
    """The TV control part of the device form: (kind or None, manual address or None)."""
    kind = (form.get("tv_kind") or "").strip() or None
    if kind is not None and kind not in tv_store.KINDS:
        raise RuleError("invalid", "Unknown TV type")
    host = (form.get("tv_host") or "").strip() or None
    if host is not None:
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            raise RuleError("invalid", f"Not an IP address: {host}")
    return kind, host


def _device_page(request: Request, device: dict | None, status_code: int = 200, form=None):
    tv = tv_store.get(_svc(request).db, device["id"]) if device else None
    if form is not None:
        name, macs = form.get("name", ""), form.get("macs", "")
        tv_kind, tv_host = form.get("tv_kind", ""), form.get("tv_host", "")
    else:
        name, macs = (device["name"], "\n".join(device["macs"])) if device else ("", "")
        tv_kind, tv_host = (tv.kind, tv.host_manual or "") if tv else ("", "")
    return render(request, "admin_device_edit.html", status_code=status_code, device=device, name=name,
                  macs=macs, tv=tv, tv_kind=tv_kind, tv_host=tv_host, tv_kinds=tv_store.KINDS,
                  tv_status=TV_STATUS, clients=_clients(request, _used_macs(request)), tab="devices")


@router.get("/devices/new")
def device_new_form(request: Request, admin: dict = Depends(require_admin)):
    return _device_page(request, None)


@router.post("/devices/new")
async def device_new(request: Request, admin: dict = Depends(require_admin)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    svc = _svc(request)
    try:
        tv_kind, tv_host = _tv_fields(form)
        device_id = svc.create_device(form.get("name", ""), _parse_macs(form), admin_actor(admin))
    except RuleError as e:
        flash(request, str(e), "error")
        return _device_page(request, None, 422, form)
    tv_store.configure(svc.db, device_id, tv_kind, tv_host)
    flash(request, "Device added. It will be blocked until a kid starts a session or you unlock it.", "ok")
    return redirect("/admin/devices")


def _device_or_404(request: Request, device_id: int) -> dict:
    try:
        return _svc(request).device_state(device_id)
    except RuleError:
        raise HTTPException(404, "Not found")


@router.get("/devices/{device_id}")
def device_edit_form(request: Request, device_id: int, admin: dict = Depends(require_admin)):
    return _device_page(request, _device_or_404(request, device_id))


@router.post("/devices/{device_id}")
async def device_edit(request: Request, device_id: int, admin: dict = Depends(require_admin)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    svc = _svc(request)
    try:
        tv_kind, tv_host = _tv_fields(form)
        svc.update_device(device_id, form.get("name", ""), _parse_macs(form), admin_actor(admin))
    except RuleError as e:
        flash(request, str(e), "error")
        return _device_page(request, _device_or_404(request, device_id), 422, form)
    tv_store.configure(svc.db, device_id, tv_kind, tv_host)
    flash(request, "Saved.", "ok")
    return redirect("/admin/devices")


@router.post("/devices/{device_id}/tv/pair")
def device_tv_pair(request: Request, device_id: int, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    _device_or_404(request, device_id)
    try:
        request.app.state.tv.start_pairing(device_id, admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, f"/admin/devices/{device_id}")
    return redirect(f"/admin/devices/{device_id}")


@router.post("/devices/{device_id}/tv/test")
def device_tv_test(request: Request, device_id: int, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    _device_or_404(request, device_id)
    flash(request, *TV_TEST_FLASH[request.app.state.tv.test_message(device_id)])
    return redirect(f"/admin/devices/{device_id}")


@router.post("/devices/{device_id}/tv/unpair")
def device_tv_unpair(request: Request, device_id: int, csrf: str = Form(""),
                     admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    _device_or_404(request, device_id)
    request.app.state.tv.unpair(device_id, admin_actor(admin))
    flash(request, "TV unpaired. It won't get messages or be switched off any more.", "ok")
    return redirect(f"/admin/devices/{device_id}")


@router.post("/devices/{device_id}/delete")
def device_delete(request: Request, device_id: int, csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    try:
        _svc(request).delete_device(device_id, admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, "/admin/devices")
    flash(request, "Device no longer controlled. Its router block is removed unless you had set it yourself.",
          "ok")
    return redirect("/admin/devices")


# ------------------------------------------------------------------ bedtime

@router.get("/bedtime")
def bedtime_form(request: Request, admin: dict = Depends(require_admin)):
    rows = [(b, DAY_NAMES[b.weekday]) for b in _svc(request).get_bedtimes()]
    return render(request, "admin_bedtime.html", rows=rows, tab="bedtime")


@router.post("/bedtime")
async def bedtime_save(request: Request, admin: dict = Depends(require_admin)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    svc = _svc(request)
    try:
        with svc.db.tx():
            for d in range(7):
                svc.set_bedtime(d, form.get(f"enabled_{d}") == "on", form.get(f"start_{d}", ""),
                                form.get(f"end_{d}", ""), admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, "/admin/bedtime")
    flash(request, "Bedtime saved.", "ok")
    return redirect("/admin/bedtime")


# ------------------------------------------------------------------ history

def _period(svc, period: str, start: str, end: str) -> tuple[str, str, str]:
    today = date.fromisoformat(svc.today())
    if period == "week":
        s = today - timedelta(days=today.weekday())
        return period, s.isoformat(), (s + timedelta(days=7)).isoformat()
    if period == "month":
        s = today.replace(day=1)
        e = (s + timedelta(days=32)).replace(day=1)
        return period, s.isoformat(), e.isoformat()
    if period == "custom":
        try:
            s, e = date.fromisoformat(start), date.fromisoformat(end) + timedelta(days=1)
            if e > s:
                return period, s.isoformat(), e.isoformat()
        except ValueError:
            pass
    return "today", today.isoformat(), (today + timedelta(days=1)).isoformat()


def _describe(item: dict, tz) -> str:
    d = item["details"]
    a = item["action"]
    parts = []
    if d.get("kid") and item["actor_type"] != "kid":
        parts.append(d["kid"])
    if a == "bonus":
        parts.append(f"{'+' if d['minutes'] > 0 else ''}{d['minutes']} min")
        if d.get("note"):
            parts.append(f"“{d['note']}”")
    elif a in ("session_end", "unlock_end"):
        parts.append(f"{d.get('minutes', 0):g} min, {END_REASONS.get(d.get('reason'), d.get('reason', ''))}")
    elif a == "unlock":
        parts.append(f"for {d['minutes']} min" if d.get("minutes") else "until midnight or locked")
    elif a == "session_start":
        parts.append(f"until {hhmm(d['ends_at'], tz)}" if d.get("ends_at") else "")
    elif a == "override_set":
        parts.append(f"{d['date']}: " + (f"{d['minutes']} min" if d.get("minutes") is not None else "removed"))
    elif a == "bedtime_set":
        parts.append(f"{d['weekday'].title()} " + (f"{d['start']}–{d['end']}" if d.get("enabled") else "off"))
    elif a in ("admin_create", "admin_delete", "admin_password_change"):
        parts.append(d.get("username", ""))
    elif a == "router_error":
        parts.append(d.get("error", ""))
    elif a in ("device_create", "device_update", "device_delete"):
        parts.append(d.get("name", ""))
    return " · ".join(p for p in parts if p)


@router.get("/history")
def history(request: Request, period: str = "today", start: str = "", end: str = "", actor: str = "",
            admin: dict = Depends(require_admin)):
    svc = _svc(request)
    period, s_date, e_date = _period(svc, period, start, end)
    s_ts, _ = day_bounds(s_date, svc.tz)
    e_ts, _ = day_bounds(e_date, svc.tz)
    stats = audit.stats(svc.db, s_ts, e_ts, svc.now(), svc.tz)
    actor_type, actor_id = None, None
    if actor == "system":
        actor_type = "system"
    elif ":" in actor:
        t, _, i = actor.partition(":")
        if t in ("kid", "admin") and i.isdigit():
            actor_type, actor_id = t, int(i)
    log = audit.query(svc.db, actor_type=actor_type, actor_id=actor_id, start=s_ts, end=e_ts, limit=500)
    for item in log:
        item["label"] = ACTION_LABELS.get(item["action"], item["action"])
        item["text"] = _describe(item, svc.tz)
        item["when"] = local_dt(item["at"], svc.tz).strftime("%a %d %b %H:%M")
        item["actor_display"] = audit.display_name(item["actor_name"])
    days = []
    d = date.fromisoformat(s_date)
    while d < date.fromisoformat(e_date) and len(days) < 62:
        days.append(d.isoformat())
        d += timedelta(days=1)
    return render(request, "admin_history.html", stats=stats, log=log, period=period, s_date=s_date,
                  e_date=(date.fromisoformat(e_date) - timedelta(days=1)).isoformat(), actor=actor,
                  kids_all=svc.list_kids(), admins_all=svc.list_admins(), days=days, tab="history")


# ------------------------------------------------------------------ admins

@router.get("/admins")
def admins_page(request: Request, admin: dict = Depends(require_admin)):
    return render(request, "admin_admins.html", admins=_svc(request).list_admins(), tab="admins")


@router.post("/admins")
async def admins_action(request: Request, admin: dict = Depends(require_admin)):
    form = await request.form()
    check_csrf(request, form.get("csrf"))
    svc = _svc(request)
    actor = admin_actor(admin)
    action = form.get("action")
    try:
        if action == "create":
            svc.create_admin(form.get("username", ""), form.get("password", ""), actor)
            flash(request, f"Admin {form.get('username')} added.", "ok")
        elif action == "reset":
            target = int(form.get("admin_id") or 0)
            svc.change_password(target, form.get("password", ""), actor)
            if target == admin["id"]:
                request.session["admin_sv"] = svc.get_admin(target)["session_version"]
            flash(request, "Password reset. They've been logged out everywhere.", "ok")
        elif action == "delete":
            target = int(form.get("admin_id") or 0)
            svc.delete_admin(target, actor)
            flash(request, "Admin removed.", "ok")
            if target == admin["id"]:
                return redirect("/admin/login")
        else:
            raise RuleError("invalid", "Unknown action")
    except RuleError as e:
        flash(request, str(e), "error")
    return redirect("/admin/admins")


@router.get("/account")
def account_page(request: Request, admin: dict = Depends(require_admin)):
    return render(request, "admin_account.html", tab="account")


@router.post("/account")
def account_save(request: Request, current: str = Form(""), new: str = Form(""), confirm: str = Form(""),
                 csrf: str = Form(""), admin: dict = Depends(require_admin)):
    check_csrf(request, csrf)
    svc = _svc(request)
    try:
        svc.authenticate(admin["username"], current)
    except RuleError:
        flash(request, "Your current password is wrong.", "error")
        return redirect("/admin/account")
    if new != confirm:
        flash(request, "The new passwords don't match.", "error")
        return redirect("/admin/account")
    try:
        svc.change_password(admin["id"], new, admin_actor(admin))
    except RuleError as e:
        return _fail(request, e, "/admin/account")
    request.session["admin_sv"] = svc.get_admin(admin["id"])["session_version"]
    flash(request, "Password changed. Other browsers have been logged out.", "ok")
    return redirect("/admin")
