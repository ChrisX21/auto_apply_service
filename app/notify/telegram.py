"""Minimal Telegram Bot API client (long polling: outbound-only, no open ports needed)."""

import asyncio
import html
import logging
from typing import Awaitable, Callable

import httpx

from app.config import get_config

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"

CallbackHandler = Callable[[str, int | None], Awaitable[str | None]]
CommandHandler = Callable[[str], Awaitable[str]]


def esc(s: object) -> str:
    return html.escape(str(s) if s is not None else "")


def enabled() -> bool:
    cfg = get_config()
    return bool(cfg.telegram_bot_token and cfg.telegram_chat_id)


async def _call(method: str, payload: dict, timeout: float = 30) -> dict:
    cfg = get_config()
    async with httpx.AsyncClient(timeout=timeout + 10) as client:
        r = await client.post(API.format(token=cfg.telegram_bot_token, method=method), json=payload)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {data.get('description')}")
        return data["result"]


def _keyboard(buttons: list[list[tuple[str, str]]] | None) -> dict | None:
    if not buttons:
        return None
    rows = []
    for row in buttons:
        rows.append(
            [
                {"text": label, "url": value} if value.startswith("http") else {"text": label, "callback_data": value}
                for label, value in row
            ]
        )
    return {"inline_keyboard": rows}


async def send(text: str, buttons: list[list[tuple[str, str]]] | None = None) -> int | None:
    """Send an HTML message. Buttons: rows of (label, callback_data or URL)."""
    if not enabled():
        log.info("Telegram disabled; would send: %s", text[:200])
        return None
    payload = {
        "chat_id": get_config().telegram_chat_id,
        "text": text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    kb = _keyboard(buttons)
    if kb:
        payload["reply_markup"] = kb
    try:
        res = await _call("sendMessage", payload)
        return res.get("message_id")
    except Exception as e:  # noqa: BLE001
        log.error("Telegram send failed: %s", e)
        return None


async def edit(message_id: int, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> None:
    if not enabled() or not message_id:
        return
    payload = {
        "chat_id": get_config().telegram_chat_id,
        "message_id": message_id,
        "text": text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": _keyboard(buttons) or {"inline_keyboard": []},
    }
    try:
        await _call("editMessageText", payload)
    except Exception as e:  # noqa: BLE001
        log.warning("Telegram edit failed: %s", e)


async def poll_forever(on_callback: CallbackHandler, on_command: CommandHandler) -> None:
    """Long-poll getUpdates. Only messages from the configured chat are honoured."""
    if not enabled():
        return
    chat_id = str(get_config().telegram_chat_id)
    offset = 0
    while True:
        try:
            updates = await _call(
                "getUpdates",
                {"offset": offset, "timeout": 50, "allowed_updates": ["message", "callback_query"]},
                timeout=60,
            )
            for upd in updates:
                offset = upd["update_id"] + 1
                if cq := upd.get("callback_query"):
                    msg = cq.get("message") or {}
                    if str(msg.get("chat", {}).get("id")) != chat_id:
                        continue
                    answer = await on_callback(cq.get("data", ""), msg.get("message_id"))
                    await _call("answerCallbackQuery", {"callback_query_id": cq["id"], "text": answer or ""})
                elif m := upd.get("message"):
                    if str(m.get("chat", {}).get("id")) != chat_id:
                        continue
                    text = (m.get("text") or "").strip()
                    if text.startswith("/"):
                        reply = await on_command(text)
                        await send(reply)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram polling error: %s", e)
            await asyncio.sleep(15)
