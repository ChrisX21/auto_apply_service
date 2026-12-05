from pathlib import Path

import pytest

from app.sources import maasland, mghousing, pararius_mail, wmm
from app.sources.util import parse_price, split_street_number

FX = Path(__file__).parent / "fixtures"


def read(name: str) -> str:
    return (FX / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("€ 1.140 p.m.", 1140.0),
        ("€ 853,03", 853.03),
        ("€ 2,200.00", 2200.0),
        ("€ 861.09", 861.09),
        ("€ 1.000,00", 1000.0),
        ("€917 pcm", 917.0),
        ("Price on request", None),
    ],
)
def test_parse_price(text, expected):
    assert parse_price(text) == expected


def test_split_street_number():
    assert split_street_number("Orleansstraat 51 C 01") == ("Orleansstraat", "51 C 01")
    assert split_street_number("Kommel") == ("Kommel", None)
    assert split_street_number("Dokter Nevenstraat 1B18") == ("Dokter Nevenstraat", "1B18")


def test_wmm_list():
    items = wmm.parse_list(read("wmm_list.html"))
    assert len(items) == 7
    orl = next(i for i in items if i.external_id == "7782")
    assert orl.street == "Orleansstraat" and orl.house_number == "51"
    assert orl.price_total == 853.03
    assert orl.size_m2 == 32
    assert orl.kind == "studio"
    assert orl.city == "Maastricht"
    assert any(i.kind == "room" for i in items)


def test_wmm_detail():
    item = next(i for i in wmm.parse_list(read("wmm_list.html")) if i.external_id == "7782")
    item = wmm.parse_detail(read("wmm_detail.html"), item)
    assert item.furnishing == "upholstered"
    assert item.pets_allowed is False
    assert item.students_only is True
    assert item.available_from == "04-01-2027"
    assert item.site_status == "available"
    assert item.bedrooms == 1


def test_maasland_list():
    items = maasland.parse_list(read("maasland_list.html"))
    assert len(items) > 20
    bat = next(i for i in items if i.title == "Batterijstraat")
    assert bat.kind == "studio"
    assert bat.price_total == 861.09
    assert bat.city == "Maastricht"
    assert bat.url.endswith("/en/studio/l1pvno1o/batterijstraat-maastricht")
    assert any(i.city == "Beek" for i in items)
    assert any(i.kind == "room" for i in items)


def test_maasland_detail_under_option():
    item = next(i for i in maasland.parse_list(read("maasland_list.html")) if i.title == "Batterijstraat")
    item = maasland.parse_detail(read("maasland_detail_option.html"), item)
    assert item.site_status == "under option"
    assert item.price_basic == 654.09
    assert item.price_total == 861.09
    assert item.housing_allowance is True
    assert item.neighbourhood == "Binnenstad"
    assert item.size_m2 == 23
    assert item.furnishing == "furnished"


def test_mg_list():
    items = mghousing.parse_list(read("mg_list.html"))
    assert len(items) >= 10
    fr = next(i for i in items if i.external_id == "6b0e8d4561c420afbe635934")
    assert fr.street == "Franciscus Romanusweg"
    assert fr.price_total == 850
    assert fr.site_status == "available"
    assert fr.url == "https://mghousing.nl/aanbod/huur/franciscus-romanusweg/6b0e8d4561c420afbe635934"
    assert any(i.site_status.startswith("verhuurd") for i in items)
    assert not any("business" in (i.raw.get("badge") or "").lower() for i in items)


def test_mg_detail():
    item = next(i for i in mghousing.parse_list(read("mg_list.html")) if i.external_id == "6b0e8d4561c420afbe635934")
    item = mghousing.parse_detail(read("mg_detail.html"), item)
    assert item.postcode == "6221AE"
    assert item.size_m2 == 19
    assert item.bedrooms == 1
    assert item.kind == "studio"  # "Appartement", 19 m2, 1 bedroom
    assert item.furnishing == "upholstered"


def test_pararius_alert_parsing():
    html = """
    <table><tr><td>
      <a href="https://www.pararius.com/studio-for-rent/maastricht/918b26c3/orleansstraat?utm_source=alert">Studio Orleansstraat 51 C 01</a>
      <p>6217 LD Maastricht (Brusselsepoort)</p><p>€853 per month</p><p>32 m² · 1 room · Upholstered</p>
    </td></tr><tr><td>
      <a href="https://click.example.com/?u=https%3A%2F%2Fwww.pararius.com%2Fapartment-for-rent%2Fmaastricht%2Fabcdef12%2Fkommel">Apartment Kommel</a>
      <p>6211 NX Maastricht (Kommelkwartier)</p><p>€1,050 per month</p><p>45 m²</p>
    </td></tr></table>
    """
    items = pararius_mail.parse_alert_html(html)
    assert len(items) == 2
    a, b = items
    assert a.external_id == "918b26c3" and a.kind == "studio" and a.price_total == 853
    assert a.postcode == "6217LD" and a.neighbourhood == "Brusselsepoort" and a.size_m2 == 32
    assert a.furnishing == "upholstered"
    assert b.kind == "apartment" and b.price_total == 1050 and b.neighbourhood == "Kommelkwartier"
