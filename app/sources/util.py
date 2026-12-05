import re
import unicodedata

_PRICE_RE = re.compile(r"€\s*([0-9][0-9.,\s  ]*)")


def parse_price(text: str | None) -> float | None:
    """Parse '€ 1.140 p.m.', '€ 853,03', '€ 2,200.00', '€ 861.09' -> float."""
    if not text:
        return None
    m = _PRICE_RE.search(text)
    raw = (m.group(1) if m else text).strip()
    raw = re.sub(r"[\s  ]", "", raw).rstrip(".,")
    if not raw or not re.search(r"\d", raw):
        return None
    if "," in raw and "." in raw:
        # whichever comes last is the decimal separator
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        head, _, tail = raw.rpartition(",")
        raw = f"{head.replace(',', '')}.{tail}" if len(tail) == 2 else raw.replace(",", "")
    elif "." in raw:
        head, _, tail = raw.rpartition(".")
        if len(tail) == 3:  # thousands separator: 1.140
            raw = raw.replace(".", "")
    try:
        return float(raw)
    except ValueError:
        return None


def parse_int(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"\d+", text)
    return int(m.group()) if m else None


def parse_area(text: str | None) -> float | None:
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:m²|m2|m&sup2;|m\b)", text)
    return float(m.group(1).replace(",", ".")) if m else None


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


POSTCODE_RE = re.compile(r"\b(\d{4})\s?([A-Z]{2})\b")


def find_postcode(text: str | None) -> str | None:
    if not text:
        return None
    m = POSTCODE_RE.search(text)
    return f"{m.group(1)}{m.group(2)}" if m else None


def split_street_number(addr: str) -> tuple[str, str | None]:
    """'Orleansstraat 51 C 01' -> ('Orleansstraat', '51 C 01'); 'Kommel' -> ('Kommel', None)."""
    addr = clean(addr)
    m = re.match(r"^(.*?[^\d\s])\s+(\d+.*)$", addr)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return addr, None


def norm_furnishing(text: str | None) -> str | None:
    if not text:
        return None
    t = unicodedata.normalize("NFKD", text).lower()
    if any(w in t for w in ("unfurnished", "kaal", "shell", "casco")):
        return "unfurnished"
    if any(w in t for w in ("upholstered", "gestoffeerd", "semi")):
        return "upholstered"
    if any(w in t for w in ("furnished", "gemeubileerd", "gemeubeld")):
        return "furnished"
    return None


def kind_from_text(text: str | None) -> str | None:
    if not text:
        return None
    t = text.lower()
    if "studio" in t:
        return "studio"
    if any(w in t for w in ("kamer", "room", "chambre")) and "slaapkamer" not in t and "bedroom" not in t:
        return "room"
    if any(w in t for w in ("appartement", "apartment", "flat", "bovenwoning", "benedenwoning")):
        return "apartment"
    if any(w in t for w in ("huis", "house", "woning", "eengezins")):
        return "house"
    return None
