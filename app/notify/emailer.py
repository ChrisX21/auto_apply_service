import asyncio
import smtplib
from email.message import EmailMessage

from app.config import get_config


def _send(subject: str, html: str, text: str) -> None:
    cfg = get_config()
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.smtp_from or cfg.smtp_user
    msg["To"] = cfg.report_email_to
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    if cfg.smtp_port == 465:
        with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=30) as smtp:
            smtp.login(cfg.smtp_user, cfg.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30) as smtp:
            smtp.starttls()
            smtp.login(cfg.smtp_user, cfg.smtp_password)
            smtp.send_message(msg)


def email_enabled() -> bool:
    cfg = get_config()
    return bool(cfg.smtp_host and cfg.report_email_to)


async def send_email(subject: str, html: str, text: str = "") -> None:
    if not email_enabled():
        return
    await asyncio.to_thread(_send, subject, html, text or subject)
