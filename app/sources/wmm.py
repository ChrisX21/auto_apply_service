"""Woonmanagement Maastricht (wmm.nl).

* Listing page: server-rendered cards at /nl/Woonaanbod.
* Detail page: Details + Voorzieningen grids.
* Apply: "Reageer op deze woning" is an AJAX POST of name/email/message to
  /nl/residence/{id}/reaction with the page's CSRF token. No login required.
"""

import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.sources.base import Applicant, ApplyError, ScrapedListing, Source
from app.sources.util import clean, kind_from_text, norm_furnishing, parse_area, parse_int, parse_price

BASE = "https://wmm.nl"
LIST_URL = f"{BASE}/nl/Woonaanbod?sortType=dateDesc"
ID_RE = re.compile(r"/Woonaanbod/([^/]+)/([^/]+)/(\d+)")


def parse_list(html: str) -> list[ScrapedListing]:
    tree = HTMLParser(html)
    out: list[ScrapedListing] = []
    for a in tree.css("a.item"):
        href = a.attributes.get("href") or ""
        m = ID_RE.search(href)
        if not m:
            continue
        street_el = a.css_first(".street")
        street_txt = clean(street_el.text()) if street_el else ""
        street, _, number = street_txt.rpartition(" ")
        if not street:  # no number present
            street, number = street_txt, ""
        place = a.css_first(".place")
        bottom = [clean(d.text()) for d in a.css(".bottom > div")]
        size = next((parse_area(t) for t in bottom if "m²" in t or "m2" in t), None)
        kind_txt = None
        bedrooms = None
        for d in a.css(".bottom > div"):
            icon = d.css_first("i")
            cls = icon.attributes.get("class", "") if icon else ""
            if "hms-room" in cls:
                kind_txt = clean(d.text())
            elif "hms-bedroom" in cls:
                bedrooms = parse_int(d.text())
        price_el = a.css_first(".price")
        out.append(
            ScrapedListing(
                source="wmm",
                external_id=m.group(3),
                url=href if href.startswith("http") else BASE + href,
                title=street_txt,
                street=street or None,
                house_number=number or None,
                city=clean(place.text()) if place else None,
                kind=kind_from_text(kind_txt),
                price_total=parse_price(price_el.text() if price_el else None),
                size_m2=size,
                bedrooms=bedrooms,
                agency="Woonmanagement Maastricht",
                raw={"kind_label": kind_txt},
            )
        )
    return out


def parse_detail(html: str, listing: ScrapedListing) -> ScrapedListing:
    tree = HTMLParser(html)

    details: dict[str, str] = {}
    for item in tree.css(".details .grid-item"):
        divs = [c for c in item.iter() if c.tag == "div"]
        if len(divs) >= 2:
            details[clean(divs[0].text()).lower()] = clean(divs[1].text())

    features: list[str] = [clean(d.text()) for d in tree.css(".features .grid-item > div")]
    feats_lower = " | ".join(features).lower()

    desc_el = tree.css_first(".description") or tree.css_first("article")
    description = clean(desc_el.text()) if desc_el else None
    # Fallback: paragraphs between "Omschrijving" and "Details"
    if not description:
        body = clean(tree.body.text()) if tree.body else ""
        m = re.search(r"Omschrijving(.*?)Details", body)
        description = m.group(1).strip() if m else None
    text_all = f"{description or ''} {feats_lower}".lower()

    listing.city = details.get("plaats") or listing.city
    listing.street = details.get("straat") or listing.street
    listing.house_number = details.get("nummer") or listing.house_number
    listing.available_from = details.get("beschikbaar per")
    listing.furnishing = norm_furnishing(details.get("oplevering"))
    listing.description = description

    if "huisdieren niet toegestaan" in feats_lower:
        listing.pets_allowed = False
    elif "huisdieren toegestaan" in feats_lower:
        listing.pets_allowed = True
    if "uitsluitend studenten" in text_all or "only students" in text_all or "exclusively for students" in text_all:
        listing.students_only = True
    if re.search(r"(geen|niet)\s+(in)?schrijv|inschrijven\s+(is\s+)?niet|no registration|registration not", text_all):
        listing.registration = False
    elif re.search(r"inschrijving\s+(is\s+)?mogelijk|inschrijven\s+(is\s+)?mogelijk|registration (is )?possible", text_all):
        listing.registration = True
    if re.search(r"huurtoeslag\s+(is\s+)?mogelijk|housing allowance possible", text_all):
        listing.housing_allowance = True
    elif re.search(r"geen huurtoeslag|huurtoeslag\s+(is\s+)?niet", text_all):
        listing.housing_allowance = False

    m = re.search(r"(\d+)\s*slaapkamer", feats_lower)
    if m:
        listing.bedrooms = int(m.group(1))

    # Status: open listings show the "Te huur" sidebar with reaction buttons.
    buttons = tree.css_first("#residence-buttons")
    if buttons is None or not tree.css_first("#commentForm"):
        listing.site_status = "closed"
        sidebar = buttons.parent if buttons else None
        status_el = sidebar.css_first(".title") if sidebar else None
        if status_el:
            listing.site_status = clean(status_el.text()).lower()
    else:
        listing.site_status = "available"
    return listing


class WMMSource(Source):
    name = "wmm"
    label = "Woonmanagement Maastricht"
    agency = "Woonmanagement Maastricht"
    can_auto_apply = True

    async def search(self) -> list[ScrapedListing]:
        r = await self.client.get(LIST_URL)
        r.raise_for_status()
        return parse_list(r.text)

    async def enrich(self, listing: ScrapedListing) -> ScrapedListing:
        r = await self.client.get(listing.url)
        r.raise_for_status()
        return parse_detail(r.text, listing)

    async def apply(self, url: str, external_id: str, applicant: Applicant, message: str) -> str:
        page = await self.client.get(url)
        page.raise_for_status()
        tree = HTMLParser(page.text)
        meta = tree.css_first('meta[name="csrf-token"]')
        form = tree.css_first("#commentForm")
        if not meta or not form:
            raise ApplyError("reaction form or CSRF token not found (listing may be closed)")
        action = form.attributes.get("action") or f"{BASE}/nl/residence/{external_id}/reaction"
        r = await self.client.post(
            action,
            data={"name": applicant.full_name, "email": applicant.email, "message": message},
            headers={
                "X-CSRF-TOKEN": meta.attributes.get("content", ""),
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json",
                "Referer": url,
                "Origin": BASE,
            },
        )
        try:
            data = r.json()
        except ValueError:
            raise ApplyError(f"unexpected response {r.status_code}: {r.text[:200]}") from None
        if r.status_code >= 400 or not data.get("success"):
            raise ApplyError(f"rejected ({r.status_code}): {data.get('message') or data.get('errors')}")
        return clean(str(data.get("message") or "Reaction sent"))
