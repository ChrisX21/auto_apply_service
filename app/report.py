"""Daily report: Telegram summary + full HTML e-mail."""

from collections import Counter
from datetime import timedelta
from html import escape

from sqlalchemy import select

from app.config import get_config
from app.db import Application, Event, Listing, log_event, session_scope, utcnow
from app.notify import telegram
from app.notify.emailer import email_enabled, send_email
from app.pipeline import ASK, AUTO_APPLY, MANUAL, listing_card
from app.sources import SOURCE_CLASSES

ACTIONABLE = (AUTO_APPLY, ASK, MANUAL)


def _row(l: Listing, status: str = "") -> str:  # noqa: E741
    src = SOURCE_CLASSES.get(l.source)
    return (
        "<tr>"
        f"<td>{l.score or 0:.0f}</td>"
        f"<td><a href='{escape(l.url)}'>{escape(l.address)}</a></td>"
        f"<td>{escape(l.neighbourhood or '')}</td>"
        f"<td>{'€%.0f' % l.price_total if l.price_total else ''}</td>"
        f"<td>{'%.0f m²' % l.size_m2 if l.size_m2 else ''}</td>"
        f"<td>{escape(src.label if src else l.source)}</td>"
        f"<td>{escape(status or l.decision or '')}</td>"
        "</tr>"
    )


async def send_daily_report() -> None:
    since = utcnow() - timedelta(hours=24)
    with session_scope() as s:
        new = s.scalars(select(Listing).where(Listing.first_seen >= since).order_by(Listing.score.desc())).all()
        apps = s.scalars(select(Application).where(Application.updated_at >= since)).all()
        app_rows = [(a, a.listing) for a in apps]
        pending = s.scalars(select(Application).where(Application.status == "pending_approval")).all()
        pending_rows = [(a, a.listing) for a in pending]
        errors = s.scalars(select(Event).where(Event.ts >= since, Event.level == "error")).all()
        error_msgs = [f"{e.source}: {e.message}" for e in errors]

        good = [l for l in new if l.decision in ACTIONABLE]  # noqa: E741
        by_decision = Counter(l.decision for l in new)
        by_source = Counter(l.source for l in new)
        app_status = Counter(a.status for a, _ in app_rows)

        # --- Telegram summary
        mode = "🧪 DRY RUN" if get_config().dry_run else "🟢 LIVE"
        lines = [
            f"📊 <b>Daily report</b> ({mode})",
            f"New listings: {len(new)} ({', '.join(f'{k}: {v}' for k, v in by_source.items()) or 'none'})",
            f"Matches: {len(good)} · rejected: {by_decision.get('rejected', 0)} · low score: {by_decision.get('low_score', 0)}",
            f"Applied: {app_status.get('applied', 0)} · dry-run: {app_status.get('dry_run', 0)} · "
            f"failed: {app_status.get('failed', 0)} · waiting for you: {len(pending_rows)}",
        ]
        if good:
            lines.append("\n<b>Top matches</b>")
            lines += [listing_card(l) for l in good[:3]]  # noqa: E741
        if error_msgs:
            lines.append(f"\n⚠️ {len(error_msgs)} error(s) - see dashboard")

        # --- E-mail
        table_head = "<tr><th>Score</th><th>Address</th><th>Area</th><th>Rent</th><th>Size</th><th>Source</th><th>Status</th></tr>"
        html = [
            "<html><body style='font-family:system-ui,sans-serif'>",
            f"<h2>Daily rental report</h2><p>{escape(' · '.join(lines[1:4]))}</p>",
        ]
        if good:
            html += ["<h3>Matches</h3><table border='1' cellpadding='4' cellspacing='0'>", table_head]
            html += [_row(l) for l in good] + ["</table>"]  # noqa: E741
        if app_rows:
            html += ["<h3>Applications</h3><table border='1' cellpadding='4' cellspacing='0'>", table_head]
            html += [_row(l, a.status + (f" ({a.error})" if a.error else "")) for a, l in app_rows] + ["</table>"]  # noqa: E741
        if pending_rows:
            html += ["<h3>Waiting for your approval</h3><table border='1' cellpadding='4' cellspacing='0'>", table_head]
            html += [_row(l, "pending") for _, l in pending_rows] + ["</table>"]  # noqa: E741
        others = [l for l in new if l.decision not in ACTIONABLE]  # noqa: E741
        if others:
            html += ["<h3>Everything else seen today</h3><table border='1' cellpadding='4' cellspacing='0'>", table_head]
            html += [
                _row(l, f"{l.decision}: {'; '.join(l.decision_reasons or [])}") for l in others[:100]  # noqa: E741
            ] + ["</table>"]
        if error_msgs:
            html += ["<h3>Errors</h3><ul>"] + [f"<li>{escape(m)}</li>" for m in error_msgs[:30]] + ["</ul>"]
        html.append("</body></html>")

    await telegram.send("\n".join(lines))
    if email_enabled():
        try:
            await send_email("Rental report", "".join(html), "\n".join(lines))
        except Exception as e:  # noqa: BLE001
            log_event(f"report e-mail failed: {e}", "error", "report")
    log_event("daily report sent", "info", "report")
