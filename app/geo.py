"""Resolve an address to its official CBS neighbourhood (buurt) and district (wijk).

Uses PDOK Locatieserver, the free Dutch government geocoder. Each site names
neighbourhoods differently (Pararius: CBS names, Maasland: its own), so we
normalise everything through this.
"""

import logging
import re
import unicodedata
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

PDOK_URL = "https://api.pdok.nl/bzk/locatieserver/search/v3_1/free"

# Names used on agency sites -> CBS buurt names
ALIASES = {
    "centrum": "Binnenstad",
    "city centre": "Binnenstad",
    "city center": "Binnenstad",
    "binnenstad": "Binnenstad",
    "ceramique": "Wyck",
    "jekerkwartier": "Jekerkwartier",
    "kommelkwartier": "Kommelkwartier",
    "wyck": "Wyck",
    "mariaberg": "Mariaberg",
    "randwyck": "Randwyck",
}


@dataclass
class GeoResult:
    neighbourhood: str | None
    district: str | None
    postcode: str | None
    city: str | None


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def canonical_neighbourhood(name: str | None) -> str | None:
    if not name:
        return None
    return ALIASES.get(_norm(name), name.strip())


_cache: dict[str, GeoResult | None] = {}


async def resolve(
    client: httpx.AsyncClient,
    street: str | None,
    house_number: str | None = None,
    postcode: str | None = None,
    city: str = "Maastricht",
) -> GeoResult | None:
    if not street and not postcode:
        return None
    query = " ".join(p for p in [street, house_number, postcode, city] if p)
    if query in _cache:
        return _cache[query]

    result: GeoResult | None = None
    try:
        r = await client.get(
            PDOK_URL,
            params={
                "q": query,
                "fq": "type:adres",
                "rows": 5,
                "fl": "straatnaam,huisnummer,postcode,woonplaatsnaam,buurtnaam,wijknaam",
            },
            timeout=15,
        )
        r.raise_for_status()
        docs = r.json().get("response", {}).get("docs", [])
        # PDOK is fuzzy; insist the street actually matches when we have one.
        want_street = _norm(street) if street else None
        for d in docs:
            if want_street and _norm(d.get("straatnaam", "")) != want_street:
                continue
            if city and _norm(d.get("woonplaatsnaam", "")) != _norm(city):
                continue
            result = GeoResult(
                neighbourhood=d.get("buurtnaam"),
                district=d.get("wijknaam"),
                postcode=d.get("postcode"),
                city=d.get("woonplaatsnaam"),
            )
            break
    except (httpx.HTTPError, ValueError) as e:
        log.warning("PDOK lookup failed for %r: %s", query, e)
        return None  # don't cache failures

    _cache[query] = result
    return result
