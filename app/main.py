import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import inflight, leader, scheduler, settings_store
from app.config import get_config
from app.db import init_db, log_event
from app.notify import telegram
from app.pipeline import handle_callback, handle_command
from app.web.routes import public_router, router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)
log = logging.getLogger("app")

SHUTDOWN_DRAIN_S = 75  # keep below stop_grace_period in docker-compose.yml


async def _run_as_leader() -> None:
    """Wait for the leader lock, then start the background work (scheduler + Telegram)."""
    if not leader.try_acquire():
        log.info("another instance is active; serving the dashboard and waiting to take over")
        await leader.wait_for_leadership()
    cfg = get_config()
    log.info("became leader (version %s)", cfg.app_version)
    scheduler.start()
    asyncio.create_task(telegram.poll_forever(handle_callback, handle_command), name="telegram-poller")

    mode = "DRY RUN" if cfg.dry_run else "LIVE"
    previous = settings_store.get("deploy").get("version")
    if previous and previous != cfg.app_version:
        log_event(f"updated {previous[:7]} → {cfg.app_version[:7]} ({mode})", "info", "system")
        await telegram.send(f"🚀 Updated to <code>{telegram.esc(cfg.app_version[:7])}</code> ({mode})")
    else:
        log_event(f"service started ({mode})", "info", "system")
    settings_store.put("deploy", {"version": cfg.app_version})


@asynccontextmanager
async def lifespan(_: FastAPI):
    cfg = get_config()
    init_db()
    settings_store.seed_profile_from_file()
    if not cfg.dashboard_password:
        log_event("DASHBOARD_PASSWORD is empty - dashboard has no login", "warning", "system")
    takeover = asyncio.create_task(_run_as_leader(), name="leader")
    yield
    # Graceful stop: no new jobs, let running scrapes/applications finish, then release the lock.
    takeover.cancel()
    for task in asyncio.all_tasks():
        if task.get_name() == "telegram-poller":
            task.cancel()
    if scheduler.scheduler:
        scheduler.scheduler.shutdown(wait=False)
    if inflight.busy():
        log.info("waiting for %d running job(s) to finish", inflight.busy())
        if not await inflight.drain(SHUTDOWN_DRAIN_S):
            log.warning("shutdown timeout: %d job(s) still running", inflight.busy())
    leader.release()


app = FastAPI(title="Auto-apply", lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(public_router)
app.include_router(router)


def run() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=get_config().port, workers=1, timeout_graceful_shutdown=90)


if __name__ == "__main__":
    run()
