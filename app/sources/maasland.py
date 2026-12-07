"""Maasland Relocation (maaslandrelocation.nl).

* Listing page: every result is embedded as JSON in ``var _state = {...}`` (mapData),
  and the property type is the first URL segment (studio / apartment / room / ...).
* Detail page: clean <dt>/<dd> pairs incl. "basic rent" and "housing allowance".
  The <h2> carries a "under option:" / "rented:" prefix when it is no longer open.
* Apply: requires a (free) account. Login and the respond step run in headless
  Chromium; the session is persisted and re-established when it expires.

NOTE: the respond step after login could not be inspected without an account, so
``apply`` looks for the respond control by its label. Verify it with DRY_RUN=true
and the "Test login" button on the dashboard before going live.
"""

import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.browser import browser_page
from app.sources.base import Applicant, ApplyError, ScrapedListing, Source
from app.sources.util import clean, norm_furnishing, parse_area, parse_int, parse_price, split_street_number

BASE = "https://maaslandrelocation.nl"
LIST_URL = f"{BASE}/en/properties"
LOGIN_URL = f"{BASE}/en/account/login"
STATE_RE = re.compile(r"var _state\s*=\s*(\{.*?\});\s*</script>", re.S)

KIND_BY_SEGMENT = {
    "studio": "studio",
    "scheg-studio": "studio",
    "apartment": "apartment",
    "house": "house",
    "room": "room",
    "student-campus": None,  # can be a studio or a room: decided from the detail page
    "parking": "other",
    "commercial": "other",
}


def parse_list(html: str) -> list[ScrapedListing]:
    m = STATE_RE.search(html)
    if not m:
        return []
    state = json.loads(m.group(1))
    out: list[ScrapedListing] = []
    for item in state.get("mapData", []):
        path = item.get("u") or ""
        parts = path.strip("/").split("/")  # en / <kind> / <id> / <slug>
        if len(parts) < 4:
            continue
        segment, ext_id, slug = parts[1], parts[2], parts[3]
        kind = KIND_BY_SEGMENT.get(segment, "other")
        if kind == "other":
            continue
        street, number = split_street_number(item.get("t", ""))
        city = slug.rsplit("-", 1)[-1].replace("-", " ").title() if "-" in slug else None
        out.append(
            ScrapedListing(
                source="maasland",
                external_id=ext_id,
                url=urljoin(BASE, path),
                title=item.get("t"),
                street=street,
                house_number=number,
                city=city,
                kind=kind,
                price_total=parse_price(item.get("e")),
                agency="Maasland Relocation",
                raw={"segment": segment, "latlng": item.get("l")},
            )
        )
    return out


def parse_detail(html: str, listing: ScrapedListing) -> ScrapedListing:
    tree = HTMLParser(html)
    dl: dict[str, str] = {}
    dl_nodes: dict[str, object] = {}
    for dt in tree.css("dt"):
        dd = dt.next
        while dd is not None and dd.tag != "dd":
            dd = dd.next
        if dd is None:
            continue
        key = clean(dt.text()).lower()
        if key not in dl:
            dl[key] = clean(dd.text())
            dl_nodes[key] = dd

    h2 = tree.css_first(".title-row h2")
    prefix = h2.css_first("span") if h2 else None
    status = clean(prefix.text()).rstrip(":").lower() if prefix else ""
    listing.site_status = status or "available"

    listing.price_total = parse_price(dl.get("rent total")) or listing.price_total
    listing.price_basic = parse_price(dl.get("basic rent"))
    listing.size_m2 = parse_area(dl.get("surface"))
    listing.bedrooms = parse_int(dl.get("bedrooms"))
    listing.furnishing = norm_furnishing(dl.get("interior"))
    listing.available_from = dl.get("available per") or dl.get("available from")
    listing.city = dl.get("locality") or listing.city
    listing.neighbourhood = dl.get("neighborhood") or dl.get("neighbourhood")

    ha = (dl.get("housing allowance") or "").lower()
    if ha:
        listing.housing_allowance = "not" not in ha and "no " not in ha
    suitable = (dl.get("suitable for") or "").lower()
    listing.raw["suitable_for"] = suitable

    article = tree.css_first(".intro article")
    description = clean(article.text()) if article else ""
    listing.description = description
    text = f"{description} {' '.join(dl.values())}".lower()

    if listing.kind is None:  # student-campus units
        if re.search(r"\bstudio\b", text):
            listing.kind = "studio"
        elif re.search(r"\broom\b|\bkamer\b", text):
            listing.kind = "room"
    if re.search(r"students? only|only (for )?students|exclusively for students|student housing", text) or (
        listing.raw.get("segment") in ("student-campus", "scheg-studio")
    ):
        listing.students_only = True
    if re.search(r"no registration|registration (is )?not|not possible to register|without registration", text):
        listing.registration = False
    elif re.search(r"registration (is )?(possible|allowed)|can register", text):
        listing.registration = True
    if "no pets" in text or "pets not allowed" in text:
        listing.pets_allowed = False
    return listing


RESPOND_LABEL = re.compile(r"respond|react|reageer|apply|i'?m interested|express interest", re.I)


class MaaslandSource(Source):
    name = "maasland"
    label = "Maasland Relocation"
    agency = "Maasland Relocation"
    can_auto_apply = True
    needs_account = True

    def __init__(self, client, credentials: tuple[str, str] | None = None):
        super().__init__(client)
        self.credentials = credentials

    async def search(self) -> list[ScrapedListing]:
        r = await self.client.get(LIST_URL)
        r.raise_for_status()
        return parse_list(r.text)

    async def enrich(self, listing: ScrapedListing) -> ScrapedListing:
        r = await self.client.get(listing.url)
        r.raise_for_status()
        return parse_detail(r.text, listing)

    # ---- session handling -------------------------------------------------
    @staticmethod
    async def _is_logged_in(page) -> bool:  # noqa: ANN001
        # The header shows a login link (class "account-name login") when logged out.
        return await page.locator("a.account-name.login").count() == 0

    async def _login(self, page) -> None:  # noqa: ANN001
        """Log in through the Vue login form.

        The form posts in the background (submitLogin) and then redirects with JS, so we
        wait for the POST response itself and verify the result on a fresh page load.
        """
        if not self.credentials:
            raise ApplyError("no Maasland account configured (add it on the Accounts page)")
        user, password = self.credentials
        # networkidle: let Vue mount first, otherwise it resets the inputs to its empty model.
        await page.goto(LOGIN_URL, wait_until="networkidle")
        email = page.locator("#login-email, input[type=email]").first
        pw = page.locator("#login-password, input[type=password]").first
        await email.fill(user)
        await pw.fill(password)
        if await email.input_value() != user or not await pw.input_value():
            raise ApplyError("login form did not accept input (page layout may have changed)")

        submit = page.locator("form button[type=submit]").first
        try:
            async with page.expect_response(
                lambda r: r.request.method == "POST" and "login" in r.url, timeout=20_000
            ) as resp_info:
                await submit.click(timeout=10_000)
            resp = await resp_info.value
        except Exception as e:  # noqa: BLE001
            await self._save_debug(page)
            raise ApplyError(f"login request was not sent ({type(e).__name__}); sign-in button may be disabled") from None

        status = resp.status
        detail = ""
        if status >= 400:
            try:
                data = await resp.json()
                detail = data.get("message") or json.dumps(data.get("errors") or data)[:200]
            except Exception:  # noqa: BLE001
                detail = (await resp.text())[:200]

        await page.wait_for_timeout(2000)
        await page.goto(BASE + "/en", wait_until="domcontentloaded")
        if await self._is_logged_in(page):
            return
        await self._save_debug(page)
        if status in (401, 403, 422):
            raise ApplyError(f"Maasland rejected the login ({status}): {detail or 'wrong e-mail or password'}")
        if status == 419:
            raise ApplyError("Maasland login failed: session/CSRF token expired (419) - try again")
        raise ApplyError(
            f"Maasland login did not stick (login request returned {status}{': ' + detail if detail else ''}); "
            "screenshot saved to data/sessions/maasland-login-failed.png"
        )

    @staticmethod
    async def _save_debug(page) -> None:  # noqa: ANN001
        from app.browser import session_file

        try:
            await page.screenshot(path=str(session_file("maasland-login-failed").with_suffix(".png")))
        except Exception:  # noqa: BLE001
            pass

    async def ensure_session(self) -> str:
        """Open the site, re-login if needed. Used by the keep-alive job and the dashboard test button."""
        async with browser_page(self.name) as page:
            await page.goto(BASE + "/en", wait_until="domcontentloaded")
            if await self._is_logged_in(page):
                return "session still valid"
            await self._login(page)
            return "logged in again"

    async def apply(self, url: str, external_id: str, applicant: Applicant, message: str) -> str:
        async with browser_page(self.name) as page:
            await page.goto(url, wait_until="domcontentloaded")
            if not await self._is_logged_in(page):
                await self._login(page)
                await page.goto(url, wait_until="domcontentloaded")

            h2_prefix = page.locator(".title-row h2 span")
            if await h2_prefix.count():
                raise ApplyError(f"listing is '{(await h2_prefix.first.inner_text()).strip()}'")

            button = page.get_by_role("button", name=RESPOND_LABEL).or_(page.get_by_role("link", name=RESPOND_LABEL))
            if await button.count() == 0:
                raise ApplyError("respond button not found on listing page (site layout may have changed)")
            await button.first.click()
            await page.wait_for_timeout(1500)

            textarea = page.locator("textarea:visible")
            if await textarea.count():
                await textarea.first.fill(message)
            submit = page.locator(
                "form:visible button[type=submit]:visible, dialog button[type=submit]:visible"
            )
            if await submit.count():
                await submit.first.click()
                await page.wait_for_load_state("networkidle")
            body = (await page.inner_text("body"))[:2000].lower()
            if re.search(r"thank|bedankt|received|ontvangen|responded|success", body):
                return "response submitted"
            return "respond clicked; no explicit confirmation text found - please verify on the site"
