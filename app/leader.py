"""Single-leader election for blue/green deployments.

During an update two containers run side by side for a moment. Both serve the dashboard,
but only the one holding an exclusive lock on ``data/leader.lock`` runs the scheduler and
the Telegram poller (Telegram allows only one getUpdates consumer). The lock is an fcntl
lock on the shared bind mount, so the kernel releases it automatically when the old
process exits, even if it crashes, and the waiting container takes over within a second.
"""

import asyncio
import fcntl
import os

from app.config import get_config

_fd: int | None = None


def try_acquire() -> bool:
    global _fd
    if _fd is not None:
        return True
    fd = os.open(get_config().data_dir / "leader.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.uname().nodename}\n".encode())  # container id, for debugging
    _fd = fd
    return True


async def wait_for_leadership(poll_s: float = 1.0) -> None:
    while not try_acquire():
        await asyncio.sleep(poll_s)


def is_leader() -> bool:
    return _fd is not None


def release() -> None:
    global _fd
    if _fd is not None:
        fcntl.flock(_fd, fcntl.LOCK_UN)
        os.close(_fd)
        _fd = None
