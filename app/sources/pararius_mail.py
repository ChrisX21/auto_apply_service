"""Pararius, via its own e-mail search alerts.

Pararius blocks automated page requests (Cloudflare challenge), so instead of
scraping the site we read the alert e-mails Pararius sends for your saved search
(Maastricht, studio, max EUR 1000) from a mailbox over IMAP. This also covers
Green Housing, which only advertises on Pararius.

Applying on Pararius needs a logged-in session behind the same protection, so this
source is notify-only.
"""

import asyncio
import email
import imaplib
import logging
import re
from email.header import decode_header, make_header
from email.message import Message
from urllib.parse import unquote

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.config import get_config
from app.sources.base import ScrapedListing, Source
from app.sources.util import clean, find_postcode, norm_furnishing, parse_area, parse_price

log = logging.getLogger(__name__)

LISTING_RE = re.compile(
    r"https?://(?:www\.)?pararius\.(?:com|nl)/"
    r"(?P<kind>studio|apartment|room|house|appartement|kamer|huis)[a-z-]*-(?:for-rent|te-huur)/"
    r"(?P<city>[a-z-]+)/(?P<id>[0-9a-f]{8})/(?P<slug>[a-z0-9-]+)"
)
KIND_MAP = {"appartement": "apartment", "kamer": "room", "huis": "house"}
NEIGHBOURHOOD_RE = re.compile(r"\b\d{4}\s?[A-Z]{2}\s+[A-Za-z' -]+?\s*\(([^)]+)\)")


def _body_html(msg: Message) -> str:
    html, text = "", ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if part.get_content_maintype() == "multipart":
            continue
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        decoded = payload.decode(charset, errors="replace")
        if ctype == "text/html":
            html += decoded
        elif ctype == "text/plain":
            text += decoded
    return html or f"<pre>{text}</pre>"


def parse_alert_html(html: str) -> list[ScrapedListing]:
    tree = HTMLParser(html)
    found: dict[str, ScrapedListing] = {}
    for a in tree.css("a"):
        href = unquote(unquote(a.attributes.get("href") or ""))
        m = LISTING_RE.search(href)
        if not m or m.group("id") in found:
            continue
        # Walk up until the block contains a price: that's the listing "card" in the e-mail.
        node, block = a, ""
        for _ in range(8):
            if node.parent is None:
                break
            node = node.parent
            block = clean(node.text(separator=" "))
            if "€" in block or len(block) > 500:
                break
        kind = KIND_MAP.get(m.group("kind"), m.group("kind"))
        street = m.group("slug").replace("-", " ").title()
        nb = NEIGHBOURHOOD_RE.search(block)
        found[m.group("id")] = ScrapedListing(
            source="pararius_mail",
            external_id=m.group("id"),
            url=m.group(0),
            title=clean(a.text()) or street,
            street=street,
            postcode=find_postcode(block),
            city=m.group("city").replace("-", " ").title(),
            neighbourhood=nb.group(1) if nb else None,
            kind=kind,
            price_total=parse_price(block) if "€" in block else None,
            size_m2=parse_area(block),
            furnishing=norm_furnishing(block),
            agency=None,
            raw={"email_block": block[:500]},
        )
    return list(found.values())


def _fetch_alerts() -> list[ScrapedListing]:
    cfg = get_config()
    if not cfg.imap_host:
        return []
    results: list[ScrapedListing] = []
    with imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port) as imap:
        imap.login(cfg.imap_user, cfg.imap_password)
        imap.select(cfg.imap_folder)
        status, data = imap.search(None, '(UNSEEN FROM "pararius")')
        if status != "OK":
            return []
        for num in data[0].split():
            status, msg_data = imap.fetch(num, "(BODY.PEEK[])")
            if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            subject = str(make_header(decode_header(msg.get("Subject", ""))))
            listings = parse_alert_html(_body_html(msg))
            log.info("Pararius alert %r: %d listing(s)", subject, len(listings))
            results.extend(listings)
            imap.store(num, "+FLAGS", "\\Seen")
    return results


class ParariusMailSource(Source):
    name = "pararius_mail"
    label = "Pararius (e-mail alerts)"
    agency = "Pararius"
    can_auto_apply = False

    async def search(self) -> list[ScrapedListing]:
        return await asyncio.to_thread(_fetch_alerts)
