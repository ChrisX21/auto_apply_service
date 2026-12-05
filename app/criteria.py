"""Filtering and scoring. Pure functions: no I/O, easy to unit-test.

evaluate() returns:
  * rejected  - a hard requirement fails (wrong city/type, too expensive, no registration ...)
  * concerns  - things that mean "ask me first" (>= approval price, huurtoeslag unknown, ...)
  * score     - 0..100 ranking (price closeness to ideal, neighbourhood, size)
"""

from dataclasses import dataclass, field
from typing import Any, Protocol


class ListingLike(Protocol):
    city: str | None
    kind: str | None
    price_total: float | None
    price_basic: float | None
    size_m2: float | None
    bedrooms: int | None
    furnishing: str | None
    neighbourhood: str | None
    district: str | None
    housing_allowance: bool | None
    registration: bool | None
    students_only: bool | None
    site_status: str | None


@dataclass
class Evaluation:
    score: float = 0.0
    breakdown: dict[str, float] = field(default_factory=dict)
    rejected: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)
    preferred_location: bool = False

    @property
    def eligible(self) -> bool:
        return not self.rejected


def _lerp_score(value: float, zero_at: float, full_at: float) -> float:
    """Linear 0..100 between zero_at and full_at (either direction), clamped."""
    if zero_at == full_at:
        return 100.0 if value == full_at else 0.0
    t = (value - zero_at) / (full_at - zero_at)
    return max(0.0, min(1.0, t)) * 100.0


def price_score(price: float, ideal: float, approval_price: float) -> float:
    """100 at or below the ideal price, falling linearly to 0 at the approval price."""
    if price <= ideal:
        return 100.0
    return _lerp_score(price, approval_price, ideal)


def location_score(listing: ListingLike, c: dict[str, Any]) -> tuple[float, bool]:
    nb_scores: dict[str, float] = c["neighbourhood_scores"]
    if listing.neighbourhood and listing.neighbourhood in nb_scores:
        return float(nb_scores[listing.neighbourhood]), True
    d_scores: dict[str, float] = c["district_scores"]
    if listing.district and listing.district in d_scores:
        return float(d_scores[listing.district]), True
    return float(c["other_neighbourhood_score"]), False


def evaluate(listing: ListingLike, c: dict[str, Any]) -> Evaluation:
    ev = Evaluation()

    # ---- hard filters -------------------------------------------------------
    city = (listing.city or "").strip().lower()
    if city and city != c["city"].lower():
        ev.rejected.append(f"not in {c['city']} ({listing.city})")

    status = (listing.site_status or "").lower()
    if status and status not in ("available", "new"):
        ev.rejected.append(f"not available on site ({listing.site_status})")

    kind = listing.kind
    if kind == "room":
        ev.rejected.append("room, not a studio")
    elif kind and kind not in c["allowed_kinds"]:
        ev.rejected.append(f"type '{kind}' not wanted")
    elif kind is None:
        ev.concerns.append("property type unknown")

    if listing.bedrooms is not None and listing.bedrooms > c["max_bedrooms"]:
        ev.rejected.append(f"{listing.bedrooms} bedrooms")

    price = listing.price_total
    if price is None:
        ev.concerns.append("price unknown")
    elif price > c["hard_max_price"]:
        ev.rejected.append(f"EUR {price:.0f} above hard max {c['hard_max_price']}")
    elif price >= c["approval_price"]:
        ev.concerns.append(f"EUR {price:.0f} is at/above EUR {c['approval_price']}")

    if listing.size_m2 is not None and listing.size_m2 < c["min_size_m2"]:
        ev.rejected.append(f"{listing.size_m2:.0f} m2 below minimum {c['min_size_m2']}")

    if c["require_registration"]:
        if listing.registration is False:
            ev.rejected.append("registration not allowed")
        elif listing.registration is None:
            # Independent studios almost always allow registration; flag but don't block.
            pass

    if c["require_housing_allowance"]:
        ha = housing_allowance_verdict(listing, c["housing_allowance_max_basic_rent"])
        if ha is False:
            ev.rejected.append("no huurtoeslag possible")
        elif ha is None:
            ev.concerns.append("huurtoeslag eligibility unclear")

    if listing.students_only and not c["accept_students_only"]:
        ev.rejected.append("students only")

    # ---- score --------------------------------------------------------------
    w = c["weights"]
    p = price_score(price, c["ideal_price"], c["approval_price"]) if price is not None else 50.0
    loc, preferred = location_score(listing, c)
    size = (
        _lerp_score(listing.size_m2, c["size_floor_m2"], c["size_target_m2"])
        if listing.size_m2 is not None
        else 40.0
    )
    total = w["price"] * p + w["location"] * loc + w["size"] * size
    if listing.furnishing == "unfurnished":
        total += c["unfurnished_bonus"]
    ev.preferred_location = preferred
    ev.breakdown = {"price": round(p, 1), "location": round(loc, 1), "size": round(size, 1)}
    ev.score = round(min(100.0, total), 1)

    if listing.neighbourhood is None and listing.district is None:
        ev.concerns.append("neighbourhood unknown")

    return ev


def housing_allowance_verdict(listing: ListingLike, max_basic_rent: float) -> bool | None:
    """True = eligible, False = definitely not, None = can't tell."""
    if listing.housing_allowance is not None:
        return listing.housing_allowance
    if listing.kind == "room":
        return False  # huurtoeslag requires independent living space
    if listing.price_basic is not None:
        return listing.price_basic <= max_basic_rent
    if listing.price_total is not None and listing.price_total <= max_basic_rent:
        # basic rent <= total rent, so it is under the ceiling too
        return True
    return None
