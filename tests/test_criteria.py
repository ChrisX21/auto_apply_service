import copy

from app.criteria import evaluate, housing_allowance_verdict, price_score
from app.settings_store import DEFAULTS
from app.sources.base import ScrapedListing

C = copy.deepcopy(DEFAULTS["criteria"])


def L(**kw) -> ScrapedListing:  # noqa: N802
    base = dict(
        source="t", external_id="1", url="u", city="Maastricht", kind="studio", price_total=820.0,
        price_basic=650.0, size_m2=30.0, bedrooms=1, neighbourhood="Jekerkwartier",
        district="Wijk 00 Centrum", housing_allowance=None, registration=None, students_only=None,
        site_status="available",
    )
    base.update(kw)
    return ScrapedListing(**base)


def test_ideal_listing_is_eligible_without_concerns():
    ev = evaluate(L(price_total=790, size_m2=40), C)
    assert ev.eligible and not ev.concerns
    assert ev.preferred_location
    assert ev.score == 100


def test_price_score_curve():
    assert price_score(750, 800, 1000) == 100
    assert price_score(900, 800, 1000) == 50
    assert price_score(1000, 800, 1000) == 0


def test_room_rejected():
    assert not evaluate(L(kind="room"), C).eligible


def test_two_bedrooms_rejected():
    assert not evaluate(L(kind="apartment", bedrooms=2), C).eligible


def test_other_city_rejected():
    assert not evaluate(L(city="Heerlen"), C).eligible


def test_at_or_above_1000_needs_approval():
    ev = evaluate(L(price_total=1000, price_basic=900), C)
    assert ev.eligible
    assert any("1000" in c for c in ev.concerns)


def test_way_too_expensive_rejected():
    assert not evaluate(L(price_total=1400), C).eligible


def test_no_registration_rejected():
    assert not evaluate(L(registration=False), C).eligible


def test_housing_allowance():
    assert housing_allowance_verdict(L(housing_allowance=True), 932.93) is True
    assert housing_allowance_verdict(L(price_basic=990, price_total=1100), 932.93) is False
    assert housing_allowance_verdict(L(price_basic=None, price_total=850), 932.93) is True
    assert housing_allowance_verdict(L(price_basic=None, price_total=980), 932.93) is None
    ev = evaluate(L(price_basic=None, price_total=980), C)
    assert ev.eligible and "huurtoeslag eligibility unclear" in ev.concerns
    assert not evaluate(L(housing_allowance=False), C).eligible


def test_neighbourhood_ranking():
    jeker = evaluate(L(neighbourhood="Jekerkwartier"), C).score
    kommel = evaluate(L(neighbourhood="Kommelkwartier"), C).score
    wyck = evaluate(L(neighbourhood="Wyck"), C).score
    other = evaluate(L(neighbourhood="Malberg", district="Wijk 01 Buitenwijk Noordwest"), C)
    assert jeker > kommel > wyck > other.score
    assert not other.preferred_location


def test_unfurnished_bonus():
    assert evaluate(L(furnishing="unfurnished"), C).score > evaluate(L(furnishing="furnished"), C).score


def test_closed_listing_rejected():
    assert not evaluate(L(site_status="under option"), C).eligible
