import asyncio
import fcntl
import os

from app import inflight, leader
from app.config import get_config


def test_leader_lock_is_exclusive(tmp_path, monkeypatch):
    monkeypatch.setattr(get_config(), "data_dir", tmp_path)
    leader.release()
    # Another process (simulated with a separate open file) holds the lock.
    other = os.open(tmp_path / "leader.lock", os.O_RDWR | os.O_CREAT)
    fcntl.flock(other, fcntl.LOCK_EX)
    assert leader.try_acquire() is False and not leader.is_leader()
    fcntl.flock(other, fcntl.LOCK_UN)
    os.close(other)
    assert leader.try_acquire() is True and leader.is_leader()
    leader.release()
    assert not leader.is_leader()


async def test_drain_waits_for_running_jobs():
    done = []

    @inflight.tracked
    async def job():
        await asyncio.sleep(0.6)
        done.append(1)

    task = asyncio.create_task(job())
    await asyncio.sleep(0)
    assert inflight.busy() == 1
    assert await inflight.drain(5) is True
    assert done == [1] and inflight.busy() == 0
    await task


async def test_drain_times_out():
    @inflight.tracked
    async def slow():
        await asyncio.sleep(5)

    task = asyncio.create_task(slow())
    await asyncio.sleep(0)
    assert await inflight.drain(0.6) is False
    task.cancel()
