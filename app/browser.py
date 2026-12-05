"""Headless Chromium for sites that need a logged-in session.

The Pi 3B+ has 1 GB RAM, so:
  * only one browser runs at a time (global lock),
  * it is started on demand and closed straight after,
  * cookies/localStorage are persisted per source in data/sessions/<source>.json
    so we only log in again when the session has actually expired.
"""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from app.config import get_config

_lock = asyncio.Lock()

CHROMIUM_ARGS = [
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-zygote",
    "--disable-extensions",
    "--js-flags=--max-old-space-size=256",
]


def session_file(source: str):
    return get_config().sessions_dir / f"{source}.json"


@asynccontextmanager
async def browser_page(source: str) -> AsyncIterator["object"]:
    """Yield a Playwright page with the stored session for ``source`` loaded.

    The (possibly refreshed) session is saved back when the block exits cleanly.
    """
    from playwright.async_api import async_playwright  # imported lazily: heavy

    async with _lock:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=CHROMIUM_ARGS)
            try:
                sf = session_file(source)
                ctx = await browser.new_context(
                    storage_state=str(sf) if sf.exists() else None,
                    user_agent=get_config().user_agent,
                    locale="en-GB",
                    viewport={"width": 1280, "height": 900},
                )
                # Don't download images/fonts/media: saves a lot of RAM and bandwidth on the Pi.
                await ctx.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in ("image", "media", "font")
                    else route.continue_(),
                )
                page = await ctx.new_page()
                page.set_default_timeout(30_000)
                yield page
                state = await ctx.storage_state()
                sf.write_text(json.dumps(state))
                os.chmod(sf, 0o600)
                await ctx.close()
            finally:
                await browser.close()


def clear_session(source: str) -> None:
    sf = session_file(source)
    if sf.exists():
        sf.unlink()
