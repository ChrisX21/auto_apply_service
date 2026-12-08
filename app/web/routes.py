import asyncio
import json
import secrets
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from app import accounts, inflight, leader, scheduler, settings_store, sysmon
from app.config import get_config
from app.db import Account, Application, Event, Listing, Setting, session_scope, utcnow
from app.messages import render_message
from app.notify import telegram
from app.pipeline import (
    ASK, AUTO_APPLY, MANUAL, execute_application, run_source, set_application_status,
)
from app.report import send_daily_report
from app.sources import SOURCE_CLASSES, build_source
from app.sources.base import make_client

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
security = HTTPBasic(auto_error=False)


def auth(creds: HTTPBasicCredentials | None = Depends(security)) -> None:
    cfg = get_config()
    if not cfg.dashboard_password:
        return
    ok = creds is not None and secrets.compare_digest(creds.username, cfg.dashboard_user) and secrets.compare_digest(
        creds.password, cfg.dashboard_password
    )
    if not ok:
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


router = APIRouter(dependencies=[Depends(auth)])
public_router = APIRouter()


@public_router.get("/healthz")
def healthz() -> JSONResponse:
    """Unauthenticated liveness check for Docker, the proxy and the deploy script."""
    with session_scope() as s:
        s.scalar(select(func.count(Setting.key)))  # the database is reachable
    return JSONResponse({"ok": True, "leader": leader.is_leader(), "busy": inflight.busy(),
                         "version": get_config().app_version})


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.update(request=request, cfg=get_config(), sources=SOURCE_CLASSES, flash=request.query_params.get("msg"),
               is_leader=leader.is_leader())
    return templates.TemplateResponse(request, name, ctx)


def back(path: str, msg: str) -> RedirectResponse:
    from urllib.parse import quote

    return RedirectResponse(f"{path}?msg={quote(msg)}", status_code=303)


@router.get("/static/style.css")
def style() -> FileResponse:
    return FileResponse(HERE / "static" / "style.css", media_type="text/css")


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    since = utcnow() - timedelta(hours=24)
    with session_scope() as s:
        stats = {
            "new_24h": s.scalar(select(func.count(Listing.id)).where(Listing.first_seen >= since)),
            "matches_24h": s.scalar(
                select(func.count(Listing.id)).where(
                    Listing.first_seen >= since, Listing.decision.in_([AUTO_APPLY, ASK, MANUAL])
                )
            ),
            "applied_total": s.scalar(select(func.count(Application.id)).where(Application.status == "applied")),
            "total": s.scalar(select(func.count(Listing.id))),
        }
        pending = s.scalars(
            select(Application).where(Application.status.in_(["pending_approval", "manual"])).order_by(Application.id.desc())
        ).all()
        pending = [(a, a.listing) for a in pending]
        events = s.scalars(select(Event).order_by(Event.id.desc()).limit(40)).all()
        last_run = {
            name: s.scalar(select(func.max(Listing.last_seen)).where(Listing.source == name)) for name in SOURCE_CLASSES
        }
    jobs = {j.id: j.next_run_time for j in (scheduler.scheduler.get_jobs() if scheduler.scheduler else [])}
    return render(request, "dashboard.html", stats=stats, pending=pending, events=events, jobs=jobs, last_run=last_run,
                  pi=sysmon.snapshot(str(get_config().data_dir)), human=sysmon.human_duration)


CHARTS = [
    # field, title, unit, fixed (lo, hi) or None for auto
    ("temp_c", "Temperature", "°C", (30, 85)),
    ("cpu_pct", "CPU", "%", (0, 100)),
    ("mem_used_pct", "Memory used (whole Pi)", "%", (0, 100)),
    ("app_mem_mb", "App memory (Python + Chromium)", "MB", None),
    ("load1", "Load average (1 min)", "", None),
]


@router.get("/system", response_class=HTMLResponse)
def system(request: Request, hours: float = 24):
    hours = min(max(hours, 1), 24)
    charts = []
    for field, title, unit, bounds in CHARTS:
        pts = sysmon.series(field, hours)
        vals = [v for _, v in pts]
        if bounds:
            lo, hi = bounds
        else:
            lo, hi = 0, (max(vals) * 1.2 if vals else 1) or 1
        charts.append({
            "title": title, "unit": unit, "lo": lo, "hi": hi,
            "line": sysmon.sparkline(pts, lo, hi),
            "now": vals[-1] if vals else None,
            "min": min(vals) if vals else None,
            "max": max(vals) if vals else None,
            "avg": sum(vals) / len(vals) if vals else None,
        })
    first = sysmon.history[0].ts if sysmon.history else None
    return render(request, "system.html", pi=sysmon.snapshot(str(get_config().data_dir)), charts=charts,
                  hours=hours, human=sysmon.human_duration, samples=len(sysmon.history), first=first)


@router.get("/listings", response_class=HTMLResponse)
def listings(request: Request, decision: str = "matches", source: str = "", q: str = ""):
    with session_scope() as s:
        stmt = select(Listing)
        if decision == "matches":
            stmt = stmt.where(Listing.decision.in_([AUTO_APPLY, ASK, MANUAL]))
        elif decision:
            stmt = stmt.where(Listing.decision == decision)
        if source:
            stmt = stmt.where(Listing.source == source)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(Listing.street.ilike(like) | Listing.neighbourhood.ilike(like) | Listing.title.ilike(like))
        rows = s.scalars(stmt.order_by(Listing.first_seen.desc()).limit(300)).all()
    return render(request, "listings.html", rows=rows, decision=decision, source=source, q=q)


@router.get("/listings/{listing_id}", response_class=HTMLResponse)
def listing_detail(request: Request, listing_id: int):
    with session_scope() as s:
        listing = s.get(Listing, listing_id)
        if not listing:
            raise HTTPException(404)
        apps = list(listing.applications)
    profile = settings_store.get("profile")
    preview = render_message(profile, listing, (listing.raw or {}).get("agency"))
    return render(request, "listing.html", l=listing, apps=apps, preview=preview,
                  raw=json.dumps(listing.raw or {}, indent=2, ensure_ascii=False))


@router.post("/listings/{listing_id}/apply")
async def listing_apply(listing_id: int):
    profile = settings_store.get("profile")
    with session_scope() as s:
        listing = s.get(Listing, listing_id)
        src = SOURCE_CLASSES[listing.source]
        app = Application(
            listing_id=listing_id,
            status="approved" if src.can_auto_apply else "manual",
            reason="dashboard",
            message=render_message(profile, listing, (listing.raw or {}).get("agency")),
        )
        s.add(app)
        s.flush()
        app_id = app.id
    if not src.can_auto_apply:
        return back(f"/listings/{listing_id}", f"{src.label} needs a manual application - message prepared below")
    result = await execute_application(app_id)
    return back(f"/listings/{listing_id}", f"Result: {result}")


@router.post("/applications/{app_id}/{action}")
async def application_action(app_id: int, action: str, next: str = Form("/")):
    if action == "approve":
        set_application_status(app_id, "approved")
        asyncio.create_task(execute_application(app_id))
        return back(next, "Applying in the background")
    if action in ("skip", "done"):
        set_application_status(app_id, "skipped" if action == "skip" else "applied")
        return back(next, "Updated")
    raise HTTPException(400)


@router.get("/applications", response_class=HTMLResponse)
def applications(request: Request):
    with session_scope() as s:
        rows = [(a, a.listing) for a in s.scalars(select(Application).order_by(Application.id.desc()).limit(300))]
    return render(request, "applications.html", rows=rows)


@router.get("/accounts", response_class=HTMLResponse)
def accounts_page(request: Request):
    with session_scope() as s:
        accs = {a.source: a for a in s.scalars(select(Account))}
    needed = {k: v for k, v in SOURCE_CLASSES.items() if v.needs_account}
    return render(request, "accounts.html", accs=accs, needed=needed)


@router.post("/accounts/{source}")
def accounts_save(source: str, username: str = Form(...), password: str = Form("")):
    if source not in SOURCE_CLASSES:
        raise HTTPException(404)
    with session_scope() as s:
        exists = s.get(Account, source) is not None
    if not exists and not password:
        return back("/accounts", "Password is required for a new account")
    accounts.save_account(source, username.strip(), password)
    return back("/accounts", "Saved (encrypted). Use 'Test login' to verify.")


@router.post("/accounts/{source}/delete")
def accounts_delete(source: str):
    from app.browser import clear_session

    accounts.delete_account(source)
    clear_session(source)
    return back("/accounts", "Account and stored session removed")


@router.post("/accounts/{source}/test")
async def accounts_test(source: str):
    async with make_client() as client:
        src = build_source(source, client)
        try:
            result = await src.ensure_session()  # type: ignore[attr-defined]
            accounts.mark_status(source, result, logged_in=True)
            return back("/accounts", f"OK: {result}")
        except Exception as e:  # noqa: BLE001
            accounts.mark_status(source, f"login failed: {e}")
            return back("/accounts", f"Login failed: {e}")


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return render(
        request, "settings.html",
        profile=settings_store.get("profile"),
        criteria=json.dumps(settings_store.get("criteria"), indent=2, ensure_ascii=False),
        automation=json.dumps(settings_store.get("automation"), indent=2),
    )


@router.post("/settings/profile")
def settings_profile(
    first_name: str = Form(""), last_name: str = Form(""), email: str = Form(""), phone: str = Form(""),
    intro: str = Form(""), message_template: str = Form(""),
):
    settings_store.put("profile", {
        "first_name": first_name.strip(), "last_name": last_name.strip(), "email": email.strip(),
        "phone": phone.strip(), "intro": intro.strip(), "message_template": message_template.strip(),
    })
    return back("/settings", "Profile saved")


@router.post("/settings/{section}")
def settings_json(section: str, value: str = Form(...)):
    if section not in ("criteria", "automation"):
        raise HTTPException(404)
    try:
        data = json.loads(value)
        if not isinstance(data, dict):
            raise ValueError("must be a JSON object")
    except ValueError as e:
        return back("/settings", f"Invalid JSON for {section}: {e}")
    settings_store.put(section, data)
    if section == "automation":
        scheduler.restart()
    return back("/settings", f"{section.title()} saved")


@router.post("/run/{source}")
async def run_now(source: str):
    if source not in SOURCE_CLASSES:
        raise HTTPException(404)
    stats = await run_source(source)
    return back("/", f"{SOURCE_CLASSES[source].label}: {stats}")


@router.post("/report")
async def report_now():
    await send_daily_report()
    return back("/", "Report sent")


@router.post("/telegram/test")
async def telegram_test():
    if not telegram.enabled():
        return back("/", "Telegram is not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")
    mid = await telegram.send("👋 Test message from your auto-apply service.")
    return back("/", "Telegram test sent" if mid else "Telegram send failed - check logs")
