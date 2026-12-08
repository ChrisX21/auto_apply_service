"""Counts work that must not be cut off by a deploy (scrapes, applications, logins).

On shutdown the old container stops scheduling new jobs and waits for ``drain()`` so
an application that is halfway through a form is finished before the process exits.
"""

import asyncio
import functools
import time

_count = 0


def tracked(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        global _count
        _count += 1
        try:
            return await fn(*args, **kwargs)
        finally:
            _count -= 1

    return wrapper


def busy() -> int:
    return _count


async def drain(timeout_s: float) -> bool:
    """Wait until nothing is in flight. Returns False if the timeout was hit."""
    deadline = time.monotonic() + timeout_s
    while _count and time.monotonic() < deadline:
        await asyncio.sleep(0.5)
    return _count == 0
