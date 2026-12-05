import httpx

from app.sources.base import Source
from app.sources.maasland import MaaslandSource
from app.sources.mghousing import MGHousingSource
from app.sources.pararius_mail import ParariusMailSource
from app.sources.wmm import WMMSource

SOURCE_CLASSES: dict[str, type[Source]] = {
    cls.name: cls for cls in (WMMSource, MaaslandSource, MGHousingSource, ParariusMailSource)
}


def build_source(name: str, client: httpx.AsyncClient) -> Source:
    cls = SOURCE_CLASSES[name]
    if cls is MaaslandSource:
        from app.accounts import get_credentials

        return MaaslandSource(client, credentials=get_credentials("maasland"))
    return cls(client)
