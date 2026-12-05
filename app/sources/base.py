from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

import httpx

from app.config import get_config


@dataclass
class ScrapedListing:
    source: str
    external_id: str
    url: str
    title: str | None = None
    street: str | None = None
    house_number: str | None = None
    postcode: str | None = None
    city: str | None = None
    neighbourhood: str | None = None
    district: str | None = None
    kind: str | None = None
    price_total: float | None = None
    price_basic: float | None = None
    size_m2: float | None = None
    bedrooms: int | None = None
    furnishing: str | None = None
    available_from: str | None = None
    housing_allowance: bool | None = None
    registration: bool | None = None
    pets_allowed: bool | None = None
    students_only: bool | None = None
    site_status: str | None = "available"
    description: str | None = None
    agency: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Applicant:
    first_name: str
    last_name: str
    email: str
    phone: str

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


class ApplyError(Exception):
    pass


class Source:
    """A listing source.

    ``search`` returns lightweight listings (cheap, runs every few minutes).
    ``enrich`` fetches the detail page for listings we have not seen before.
    ``apply`` submits an application; only sources with ``can_auto_apply`` implement it.
    """

    name: ClassVar[str]
    label: ClassVar[str]
    agency: ClassVar[str] = ""
    can_auto_apply: ClassVar[bool] = False
    needs_account: ClassVar[bool] = False

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def search(self) -> list[ScrapedListing]:
        raise NotImplementedError

    async def enrich(self, listing: ScrapedListing) -> ScrapedListing:
        return listing

    async def apply(self, url: str, external_id: str, applicant: Applicant, message: str) -> str:
        """Submit an application. Returns a human-readable confirmation."""
        raise ApplyError(f"{self.label} does not support automatic applications")


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={
            "User-Agent": get_config().user_agent,
            "Accept-Language": "en-GB,en;q=0.9,nl;q=0.8",
        },
        follow_redirects=True,
        timeout=httpx.Timeout(25.0),
    )
