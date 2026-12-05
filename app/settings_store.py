"""Runtime settings, stored in the DB and editable from the dashboard.

Defaults encode the search brief:
  * Maastricht, studio (or a 1-bedroom independent flat), no rooms, no 2+ bedrooms
  * up to EUR 1000, ideally ~800; >= 1000 always asks for approval
  * registration + huurtoeslag (housing allowance) are required
  * neighbourhood preference: Jekerkwartier > Kommelkwartier > centre / Wyck / Mariaberg / Randwyck
"""

import copy
import json
from typing import Any

from app.config import get_config
from app.db import Setting, session_scope

DEFAULTS: dict[str, Any] = {
    "criteria": {
        "city": "Maastricht",
        # Listings at or above this total monthly rent need your approval via Telegram.
        "approval_price": 1000,
        # Listings above this are ignored entirely (keeps the noise down).
        "hard_max_price": 1250,
        "ideal_price": 800,
        "min_size_m2": 16,
        "allowed_kinds": ["studio", "apartment"],
        "max_bedrooms": 1,
        "require_registration": True,
        "require_housing_allowance": True,
        # Huurtoeslag rent ceiling (kale huur, "liberalisatiegrens"). Check every January.
        "housing_allowance_max_basic_rent": 932.93,
        "accept_students_only": True,
        # CBS neighbourhood ("buurt") -> score 0..100
        "neighbourhood_scores": {
            "Jekerkwartier": 100,
            "Kommelkwartier": 90,
            "Binnenstad": 80,
            "Wyck": 75,
            "Mariaberg": 70,
            "Randwyck": 70,
        },
        # CBS district ("wijk") fallback when the buurt is not in the list above
        "district_scores": {"Wijk 00 Centrum": 70},
        "other_neighbourhood_score": 25,
        # Only auto-apply when the neighbourhood is one you listed (else ask first).
        "auto_apply_only_preferred_neighbourhoods": True,
        "weights": {"price": 0.40, "location": 0.35, "size": 0.25},
        "size_floor_m2": 18,  # scores 0 at or below this
        "size_target_m2": 40,  # scores 100 at or above this
        "unfurnished_bonus": 3,
    },
    "automation": {
        "auto_apply_min_score": 70,
        "notify_min_score": 45,
        "max_auto_applies_per_day": 3,
        "scrape_interval_minutes": 5,
        "report_time": "20:00",
        "enabled_sources": ["wmm", "maasland", "mghousing", "pararius_mail"],
    },
    "profile": {
        "first_name": "",
        "last_name": "",
        "email": "",
        "phone": "",
        "intro": "",
        "message_template": (
            "Dear {agency},\n\n"
            "I am very interested in the {kind} at {address}.\n\n"
            "{intro}\n\n"
            "I would love to schedule a viewing at your earliest convenience. "
            "You can reach me at {phone} or {email}.\n\n"
            "Kind regards,\n{first_name} {last_name}"
        ),
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k not in ("neighbourhood_scores", "district_scores"):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def get(section: str) -> dict:
    with session_scope() as s:
        row = s.get(Setting, section)
        stored = row.value if row and isinstance(row.value, dict) else {}
    return _deep_merge(DEFAULTS.get(section, {}), stored)


def put(section: str, value: dict) -> None:
    with session_scope() as s:
        row = s.get(Setting, section)
        if row:
            row.value = value
        else:
            s.add(Setting(key=section, value=value))


def seed_profile_from_file() -> None:
    """On first start, load the applicant profile from config/profile.local.json if present."""
    path = get_config().profile_file
    with session_scope() as s:
        if s.get(Setting, "profile") is not None:
            return
    if path.exists():
        data = json.loads(path.read_text())
        put("profile", _deep_merge(DEFAULTS["profile"], data))
