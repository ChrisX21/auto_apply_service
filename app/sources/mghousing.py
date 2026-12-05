"""M&G Housing (mghousing.nl).

* Listing page: server-rendered cards, 15 per page, ?page=N.
* Detail page: page title carries street + postcode; spec chips carry m2/type/bedrooms.
* Apply: the interest form is protected by ALTCHA (an anti-bot check), so this source
  is notify-only: you get a Telegram message with the link and a ready-made message.
"""

import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.sources.base import ScrapedListing, Source
from app.sources.util import clean, find_postcode, kind_from_text, norm_furnishing, parse_area, parse_int, parse_price

BASE = "https://mghousing.nl"
LIST_URL = f"{BASE}/aanbod-maastricht/huur"
ID_RE = re.compile(r"aanbod/huur/([a-z0-9-]+)/([0-9a-f]{16,})")
MAX_PAGES = 5


def parse_list(html: str) -> list[ScrapedListing]:
    tree = HTMLParser(html)
    out: list[ScrapedListing] = []
    seen: set[str] = set()
    for a in tree.css("a"):
        href = a.attributes.get("href") or ""
        m = ID_RE.search(href)
        if not m or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        city_el = a.css_first("p.subtitle")
        street_el = a.css_first("h4")
        price_el = next((p for p in a.css("p") if "€" in p.text()), None)
        # Badge sits in the image block: "Nieuw", "Verhuurd onder voorbehoud", "BusinessSpace" ...
        badge = None
        img_block = a.css_first("div.relative")
        if img_block:
            badge_txt = clean(img_block.text())
            badge = badge_txt or None
        status = "available"
        if badge and re.search(r"verhuurd|onder optie|onder voorbehoud", badge, re.I):
            status = badge.lower()
        if badge and "business" in badge.lower():
            continue  # commercial property
        out.append(
            ScrapedListing(
                source="mghousing",
                external_id=m.group(2),
                url=urljoin(BASE + "/", href.lstrip("./").replace("../", "")),
                title=clean(street_el.text()) if street_el else None,
                street=clean(street_el.text()) if street_el else None,
                city=clean(city_el.text()) if city_el else None,
                price_total=parse_price(price_el.text()) if price_el else None,
                site_status=status,
                agency="M&G Housing",
                raw={"badge": badge},
            )
        )
    return out


def parse_detail(html: str, listing: ScrapedListing) -> ScrapedListing:
    tree = HTMLParser(html)
    title = clean(tree.css_first("title").text()) if tree.css_first("title") else ""
    listing.postcode = find_postcode(title) or listing.postcode

    chips = [clean(p.text()) for p in tree.css("p") if len(clean(p.text())) < 60]
    for chip in chips:
        low = chip.lower()
        if "oppervlakte" in low:
            listing.size_m2 = parse_area(chip)
        elif "slaapkamer" in low:
            listing.bedrooms = parse_int(chip)
        elif low.startswith("is ") and norm_furnishing(low):
            listing.furnishing = norm_furnishing(low)
        elif listing.kind is None and kind_from_text(chip) and len(chip.split()) <= 2:
            listing.kind = kind_from_text(chip)

    # M&G labels studios as "Appartement"; a small 1-bedroom-count unit is a studio in practice.
    if listing.kind == "apartment" and (listing.bedrooms or 0) <= 1 and (listing.size_m2 or 99) <= 35:
        listing.kind = "studio"

    body = clean(tree.body.text()).lower() if tree.body else ""
    if "verhuurd onder voorbehoud" in body[:3000]:
        listing.site_status = "verhuurd onder voorbehoud"
    if re.search(r"geen inschrijving|inschrijven niet|no registration", body):
        listing.registration = False
    if re.search(r"huurtoeslag\s+(is\s+)?mogelijk|housing allowance possible", body):
        listing.housing_allowance = True
    elif re.search(r"geen huurtoeslag|huurtoeslag\s+(is\s+)?niet", body):
        listing.housing_allowance = False
    if "studenten" in body and re.search(r"(alleen|uitsluitend)\s+(voor\s+)?studenten", body):
        listing.students_only = True
    return listing


class MGHousingSource(Source):
    name = "mghousing"
    label = "M&G Housing"
    agency = "M&G Housing"
    can_auto_apply = False

    async def search(self) -> list[ScrapedListing]:
        results: list[ScrapedListing] = []
        seen: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            r = await self.client.get(LIST_URL, params={"page": page} if page > 1 else None)
            r.raise_for_status()
            batch = [x for x in parse_list(r.text) if x.external_id not in seen]
            if not batch:
                break
            seen.update(x.external_id for x in batch)
            results.extend(batch)
            # The list is newest-first; once a page is all "rented" there is little point going on.
            if all(x.site_status != "available" for x in batch):
                break
        return results

    async def enrich(self, listing: ScrapedListing) -> ScrapedListing:
        r = await self.client.get(listing.url)
        r.raise_for_status()
        return parse_detail(r.text, listing)
