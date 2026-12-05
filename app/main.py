import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import scheduler, settings_store
from app.config import get_config
from app.db import init_db, log_event
from app.notify import telegram
from app.pipeline import handle_callback, handle_command
from app.web.routes import router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_: FastAPI):
    cfg = get_config()
    init_db()
    settings_store.seed_profile_from_file()
    scheduler.start()
    poller = asyncio.create_task(telegram.poll_forever(handle_callback, handle_command))
    log_event(f"service started ({'DRY RUN' if cfg.dry_run else 'LIVE'})", "info", "system")
    if not cfg.dashboard_password:
        log_event("DASHBOARD_PASSWORD is empty - dashboard has no login", "warning", "system")
    yield
    poller.cancel()
    if scheduler.scheduler:
        scheduler.scheduler.shutdown(wait=False)


app = FastAPI(title="Auto-apply", lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(router)


def run() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=get_config().port, workers=1)


if __name__ == "__main__":
    run()
