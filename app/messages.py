from app.sources.base import Applicant

KIND_LABEL = {"studio": "studio", "apartment": "apartment", "house": "house", "room": "room"}


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return ""


def applicant_from_profile(profile: dict) -> Applicant:
    return Applicant(
        first_name=profile.get("first_name", ""),
        last_name=profile.get("last_name", ""),
        email=profile.get("email", ""),
        phone=profile.get("phone", ""),
    )


def profile_is_complete(profile: dict) -> bool:
    return all(profile.get(k) for k in ("first_name", "last_name", "email", "phone", "intro"))


def render_message(profile: dict, listing, agency: str | None) -> str:  # noqa: ANN001
    address = listing.address or listing.title or "your listing"
    values = _SafeDict(
        agency=agency or "Sir/Madam",
        kind=KIND_LABEL.get(listing.kind or "", "property"),
        address=address,
        price=f"{listing.price_total:.0f}" if listing.price_total else "",
        **{k: v for k, v in profile.items() if isinstance(v, str)},
    )
    return profile.get("message_template", "{intro}").format_map(values).strip()
