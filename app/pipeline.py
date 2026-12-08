"""scrape -> enrich -> geocode -> evaluate -> decide -> (auto-apply | ask | notify | report)."""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app import settings_store
from app.config import get_config
from app.criteria import evaluate
from app.db import Application, Listing, log_event, session_scope, utcnow
from app.inflight import tracked
from app.geo import canonical_neighbourhood, resolve
from app.messages import applicant_from_profile, profile_is_complete, render_message
from app.notify import telegram
from app.notify.telegram import esc
from app.sources import SOURCE_CLASSES, build_source
from app.sources.base import ApplyError, ScrapedListing, make_client

log = logging.getLogger(__name__)

# Decisions stored on the listing
REJECTED = "rejected"
LOW_SCORE = "low_score"
DUPLICATE = "duplicate"
CLOSED = "closed"
AUTO_APPLY = "auto_apply"
ASK = "ask_approval"
MANUAL = "manual_apply"

_source_locks: dict[str, asyncio.Lock] = {}

UPDATABLE_FIELDS = [
    "title", "street", "house_number", "postcode", "city", "neighbourhood", "district", "kind",
    "price_total", "price_basic", "size_m2", "bedrooms", "furnishing", "available_from",
    "housing_allowance", "registration", "pets_allowed", "students_only", "site_status", "description",
]


def _norm_addr(street: str | None, number: str | None) -> str | None:
    if not street:
        return None
    key = re.sub(r"[^a-z0-9]", "", f"{street}{(number or '').split(' ')[0]}".lower())
    return key or None


@tracked
async def run_source(name: str) -> dict:
    """Run one scrape cycle for a source. Returns counters for the dashboard."""
    lock = _source_locks.setdefault(name, asyncio.Lock())
    if lock.locked():
        return {"skipped": "already running"}
    async with lock:
        try:
            return await _run_source(name)
        except Exception as e:  # noqa: BLE001
            log.exception("source %s failed", name)
            log_event(f"scrape failed: {e}", "error", name)
            return {"error": str(e)}


async def _run_source(name: str) -> dict:
    criteria = settings_store.get("criteria")
    stats = {"seen": 0, "new": 0, "eligible": 0}
    async with make_client() as client:
        source = build_source(name, client)
        scraped = await source.search()
        stats["seen"] = len(scraped)

        new_items: list[ScrapedListing] = []
        with session_scope() as s:
            for item in scraped:
                existing = s.scalar(
                    select(Listing).where(Listing.source == name, Listing.external_id == item.external_id)
                )
                if existing:
                    existing.last_seen = utcnow()
                    if item.site_status and item.site_status != existing.site_status and item.site_status != "available":
                        existing.site_status = item.site_status
                    continue
                new_items.append(item)

        for item in new_items:
            listing_id = await _process_new(source, client, item, criteria)
            stats["new"] += 1
            if listing_id:
                stats["eligible"] += 1
            await asyncio.sleep(1.5)  # be polite between detail-page requests

    if stats["new"]:
        log_event(f"{stats['new']} new listing(s), {stats['eligible']} worth a look", "info", name)
    return stats


async def _process_new(source, client, item: ScrapedListing, criteria: dict) -> int | None:  # noqa: ANN001
    """Store a new listing, decide what to do with it. Returns listing id if it was actionable."""
    # Cheap pre-check on list data so we don't fetch details for obvious misses.
    pre = evaluate(item, criteria)
    if pre.eligible:
        try:
            item = await source.enrich(item)
        except Exception as e:  # noqa: BLE001
            log.warning("enrich failed for %s: %s", item.url, e)
            item.raw["enrich_error"] = str(e)

    ev = evaluate(item, criteria)
    if ev.eligible:
        geo = await resolve(client, item.street, item.house_number, item.postcode, item.city or criteria["city"])
        if geo and geo.neighbourhood:
            item.raw["site_neighbourhood"] = item.neighbourhood
            item.neighbourhood, item.district = geo.neighbourhood, geo.district
            item.postcode = item.postcode or geo.postcode
        else:
            item.neighbourhood = canonical_neighbourhood(item.neighbourhood)
        ev = evaluate(item, criteria)

    with session_scope() as s:
        listing = Listing(source=item.source, external_id=item.external_id, url=item.url, raw=item.raw)
        for f in UPDATABLE_FIELDS:
            setattr(listing, f, getattr(item, f))
        listing.raw = {**item.raw, "agency": item.agency}
        listing.score = ev.score
        listing.score_breakdown = ev.breakdown
        reasons = ev.rejected or ev.concerns

        dup = None
        key = _norm_addr(item.street, item.house_number)
        if key and item.house_number:
            for other in s.scalars(
                select(Listing).where(Listing.source != item.source, Listing.street.ilike(item.street or ""))
            ):
                if _norm_addr(other.street, other.house_number) == key and (
                    not other.price_total or not item.price_total or abs(other.price_total - item.price_total) < 25
                ):
                    dup = other
                    break

        if dup is not None:
            listing.decision = DUPLICATE
            reasons = [f"same as {dup.source} #{dup.id}"]
        elif not ev.eligible:
            listing.decision = CLOSED if any("not available" in r for r in ev.rejected) else REJECTED
        elif ev.score < settings_store.get("automation")["notify_min_score"]:
            listing.decision = LOW_SCORE
        else:
            listing.decision = _choose_action(source, ev, s)
        listing.decision_reasons = reasons
        s.add(listing)
        s.flush()
        listing_id, decision = listing.id, listing.decision

    if decision in (AUTO_APPLY, ASK, MANUAL):
        await _act(listing_id, decision, ev.concerns, source)
        return listing_id
    return None


def _choose_action(source, ev, s) -> str:  # noqa: ANN001
    automation = settings_store.get("automation")
    criteria = settings_store.get("criteria")
    if not source.can_auto_apply:
        return MANUAL
    needs_approval = bool(ev.concerns) or (
        criteria["auto_apply_only_preferred_neighbourhoods"] and not ev.preferred_location
    )
    if needs_approval or ev.score < automation["auto_apply_min_score"]:
        return ASK
    if auto_applies_today(s) >= automation["max_auto_applies_per_day"]:
        ev.concerns.append(f"daily auto-apply limit ({automation['max_auto_applies_per_day']}) reached")
        return ASK
    return AUTO_APPLY


def auto_applies_today(s) -> int:  # noqa: ANN001
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return s.scalar(
        select(func.count(Application.id)).where(
            Application.reason == "auto", Application.created_at >= start,
            Application.status.in_(["applied", "applying", "dry_run"]),
        )
    ) or 0


def listing_card(l: Listing) -> str:  # noqa: E741
    bits = [f"<b>{esc(l.address)}</b>"]
    facts = []
    if l.price_total:
        facts.append(f"€{l.price_total:.0f}" + (f" (basic €{l.price_basic:.0f})" if l.price_basic else ""))
    if l.size_m2:
        facts.append(f"{l.size_m2:.0f} m²")
    if l.kind:
        facts.append(l.kind)
    if l.furnishing:
        facts.append(l.furnishing)
    bits.append(" · ".join(facts))
    if l.neighbourhood:
        bits.append(f"📍 {esc(l.neighbourhood)}")
    src = SOURCE_CLASSES.get(l.source)
    agency = (l.raw or {}).get("agency")
    bits.append(f"🏢 {esc(agency or (src.label if src else l.source))} · score <b>{l.score:.0f}</b>")
    if l.available_from:
        bits.append(f"📅 {esc(l.available_from)}")
    return "\n".join(bits)


async def _act(listing_id: int, decision: str, concerns: list[str], source) -> None:  # noqa: ANN001
    profile = settings_store.get("profile")
    with session_scope() as s:
        listing = s.get(Listing, listing_id)
        message = render_message(profile, listing, (listing.raw or {}).get("agency") or source.agency)
        status = {"auto_apply": "applying", "ask_approval": "pending_approval", "manual_apply": "manual"}[decision]
        app = Application(
            listing_id=listing_id, status=status, message=message,
            reason="auto" if decision == AUTO_APPLY else decision,
        )
        s.add(app)
        s.flush()
        app_id = app.id
        card = listing_card(listing)
        url = listing.url

    if decision == AUTO_APPLY:
        await execute_application(app_id)
        return

    concern_txt = "\n".join(f"⚠️ {esc(c)}" for c in concerns)
    if decision == ASK:
        text = f"🤔 <b>Approve application?</b>\n{card}\n{concern_txt}".strip()
        buttons = [[("✅ Apply", f"approve:{app_id}"), ("❌ Skip", f"skip:{app_id}")], [("🔗 Open listing", url)]]
    else:
        text = (
            f"🏠 <b>Good match - apply manually</b>\n{card}\n{concern_txt}\n\n"
            f"Suggested message:\n<pre>{esc(message)}</pre>"
        ).strip()
        buttons = [[("🔗 Open listing", url)], [("✔️ I applied", f"done:{app_id}"), ("❌ Not interested", f"skip:{app_id}")]]
    mid = await telegram.send(text, buttons)
    with session_scope() as s:
        s.get(Application, app_id).telegram_message_id = mid


@tracked
async def execute_application(app_id: int) -> str:
    cfg = get_config()
    profile = settings_store.get("profile")
    with session_scope() as s:
        app = s.get(Application, app_id)
        listing = app.listing
        source_name, url, ext_id, message = listing.source, listing.url, listing.external_id, app.message
        card = listing_card(listing)
        mid = app.telegram_message_id
        app.status = "applying"

    def _finish(status: str, error: str | None = None) -> None:
        with session_scope() as s:
            a = s.get(Application, app_id)
            a.status = status
            a.error = error

    if not profile_is_complete(profile):
        _finish("failed", "applicant profile incomplete")
        await _notify_result(mid, f"⚠️ <b>Can't apply - profile incomplete</b>\n{card}\nFill it in on the dashboard.")
        return "profile incomplete"

    if cfg.dry_run:
        _finish("dry_run")
        await _notify_result(mid, f"🧪 <b>DRY RUN - would apply now</b>\n{card}\n\n<pre>{esc(message)}</pre>")
        log_event(f"dry run: would apply to {url}", "info", source_name)
        return "dry run"

    async with make_client() as client:
        source = build_source(source_name, client)
        try:
            confirmation = await source.apply(url, ext_id, applicant_from_profile(profile), message)
        except (ApplyError, Exception) as e:  # noqa: BLE001
            _finish("failed", str(e))
            log_event(f"apply failed for {url}: {e}", "error", source_name)
            await _notify_result(mid, f"❌ <b>Application failed</b>\n{card}\n{esc(e)}", [[("🔗 Open listing", url)]])
            return f"failed: {e}"

    _finish("applied")
    log_event(f"applied to {url}: {confirmation}", "info", source_name)
    await _notify_result(mid, f"✅ <b>Applied</b>\n{card}\n<i>{esc(confirmation)}</i>", [[("🔗 Open listing", url)]])
    return "applied"


async def _notify_result(message_id: int | None, text: str, buttons=None) -> None:  # noqa: ANN001
    if message_id:
        await telegram.edit(message_id, text, buttons)
    else:
        await telegram.send(text, buttons)


async def handle_callback(data: str, message_id: int | None) -> str | None:
    action, _, raw_id = data.partition(":")
    if not raw_id.isdigit():
        return None
    app_id = int(raw_id)
    with session_scope() as s:
        app = s.get(Application, app_id)
        if app is None:
            return "Unknown application"
        if message_id and not app.telegram_message_id:
            app.telegram_message_id = message_id
        listing = app.listing
        card = listing_card(listing)
        source = SOURCE_CLASSES.get(listing.source)
        status = app.status

    if action == "skip":
        set_application_status(app_id, "skipped")
        await telegram.edit(message_id, f"❌ <s>Skipped</s>\n{card}")
        return "Skipped"
    if action == "done":
        set_application_status(app_id, "applied")
        await telegram.edit(message_id, f"✅ <b>Marked as applied</b>\n{card}")
        return "Marked as applied"
    if action == "approve":
        if status not in ("pending_approval", "failed"):
            return f"Already {status}"
        if source and source.can_auto_apply:
            set_application_status(app_id, "approved")
            asyncio.create_task(execute_application(app_id))
            return "Applying…"
        set_application_status(app_id, "manual")
        return "This site needs a manual application"
    return None


def set_application_status(app_id: int, status: str) -> None:
    with session_scope() as s:
        s.get(Application, app_id).status = status


async def handle_command(text: str) -> str:
    cmd = text.split()[0].split("@")[0].lower()
    if cmd in ("/start", "/help"):
        return (
            "Commands:\n/status - what's happening\n/top - best open listings\n"
            "/run - scrape all sources now\n/report - send today's report now"
        )
    if cmd == "/status":
        with session_scope() as s:
            since = utcnow() - timedelta(hours=24)
            n_new = s.scalar(select(func.count(Listing.id)).where(Listing.first_seen >= since))
            pending = s.scalar(select(func.count(Application.id)).where(Application.status == "pending_approval"))
            applied = s.scalar(
                select(func.count(Application.id)).where(Application.status == "applied", Application.updated_at >= since)
            )
        mode = "DRY RUN" if get_config().dry_run else "LIVE"
        return f"Mode: {mode}\nNew listings (24h): {n_new}\nApplied (24h): {applied}\nWaiting for approval: {pending}"
    if cmd == "/top":
        with session_scope() as s:
            rows = s.scalars(
                select(Listing)
                .where(Listing.decision.in_([AUTO_APPLY, ASK, MANUAL]), Listing.first_seen >= utcnow() - timedelta(days=7))
                .order_by(Listing.score.desc())
                .limit(5)
            ).all()
            if not rows:
                return "Nothing good in the last 7 days yet."
            return "\n\n".join(f"{listing_card(l)}\n{l.url}" for l in rows)  # noqa: E741
    if cmd == "/run":
        for name in settings_store.get("automation")["enabled_sources"]:
            asyncio.create_task(run_source(name))
        return "Scraping all sources now…"
    if cmd == "/report":
        from app.report import send_daily_report

        asyncio.create_task(send_daily_report())
        return "Building report…"
    return "Unknown command. Try /help"
