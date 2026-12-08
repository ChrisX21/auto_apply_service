from datetime import timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import delete

from app import settings_store, sysmon
from app.accounts import get_credentials, mark_status
from app.config import get_config
from app.inflight import tracked
from app.db import Event, log_event, session_scope, utcnow
from app.pipeline import run_source
from app.report import send_daily_report
from app.sources import SOURCE_CLASSES, build_source
from app.sources.base import make_client

scheduler: AsyncIOScheduler | None = None


@tracked
async def keep_sessions_alive() -> None:
    """Re-login to account-based sites before sessions expire, so applying is instant."""
    for name, cls in SOURCE_CLASSES.items():
        if not cls.needs_account or not get_credentials(name):
            continue
        async with make_client() as client:
            src = build_source(name, client)
            try:
                result = await src.ensure_session()  # type: ignore[attr-defined]
                mark_status(name, result, logged_in=True)
            except Exception as e:  # noqa: BLE001
                mark_status(name, f"login failed: {e}")
                log_event(f"session refresh failed: {e}", "error", name)
                from app.notify import telegram

                await telegram.send(f"🔑 <b>{cls.label}</b>: login failed - {telegram.esc(e)}\nCheck the Accounts page.")


async def prune_events() -> None:
    with session_scope() as s:
        s.execute(delete(Event).where(Event.ts < utcnow() - timedelta(days=30)))


def start() -> AsyncIOScheduler:
    global scheduler
    tz = get_config().timezone
    automation = settings_store.get("automation")
    scheduler = AsyncIOScheduler(timezone=tz)
    interval = max(2, int(automation["scrape_interval_minutes"]))
    for i, name in enumerate(automation["enabled_sources"]):
        if name not in SOURCE_CLASSES:
            continue
        scheduler.add_job(
            run_source, IntervalTrigger(minutes=interval, jitter=45), args=[name], id=f"scrape:{name}",
            max_instances=1, coalesce=True, next_run_time=utcnow() + timedelta(seconds=20 + 25 * i),
        )
    hh, mm = (automation["report_time"] or "20:00").split(":")
    scheduler.add_job(send_daily_report, CronTrigger(hour=int(hh), minute=int(mm)), id="daily_report")
    scheduler.add_job(keep_sessions_alive, IntervalTrigger(hours=12, jitter=600), id="sessions",
                      next_run_time=utcnow() + timedelta(minutes=2))
    scheduler.add_job(prune_events, CronTrigger(hour=4), id="prune")
    scheduler.add_job(sysmon.sample_job, IntervalTrigger(seconds=60), id="sysmon",
                      max_instances=1, coalesce=True, next_run_time=utcnow())
    scheduler.start()
    return scheduler


def restart() -> None:
    """Re-read settings (interval, sources, report time) after they change on the dashboard."""
    global scheduler
    from app import leader

    if not leader.is_leader():  # standby container during a deploy: the leader re-reads on takeover
        return
    if scheduler:
        scheduler.shutdown(wait=False)
    start()
