from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from app.config import get_config


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Listing(Base):
    __tablename__ = "listings"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(40), index=True)
    external_id: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(500))

    title: Mapped[str | None] = mapped_column(String(300))
    street: Mapped[str | None] = mapped_column(String(200))
    house_number: Mapped[str | None] = mapped_column(String(40))
    postcode: Mapped[str | None] = mapped_column(String(10))
    city: Mapped[str | None] = mapped_column(String(80))
    neighbourhood: Mapped[str | None] = mapped_column(String(80))  # CBS buurt
    district: Mapped[str | None] = mapped_column(String(80))  # CBS wijk

    kind: Mapped[str | None] = mapped_column(String(20))  # studio | apartment | room | house | other
    price_total: Mapped[float | None] = mapped_column(Float)
    price_basic: Mapped[float | None] = mapped_column(Float)  # kale huur
    size_m2: Mapped[float | None] = mapped_column(Float)
    bedrooms: Mapped[int | None] = mapped_column(Integer)
    furnishing: Mapped[str | None] = mapped_column(String(20))  # unfurnished | upholstered | furnished
    available_from: Mapped[str | None] = mapped_column(String(60))

    # Tri-state flags: True / False / None (unknown)
    housing_allowance: Mapped[bool | None]
    registration: Mapped[bool | None]
    pets_allowed: Mapped[bool | None]
    students_only: Mapped[bool | None]

    site_status: Mapped[str | None] = mapped_column(String(60))  # e.g. "available", "under option"
    description: Mapped[str | None] = mapped_column(Text)
    raw: Mapped[dict | None] = mapped_column(JSON)

    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    score: Mapped[float | None] = mapped_column(Float)
    score_breakdown: Mapped[dict | None] = mapped_column(JSON)
    decision: Mapped[str | None] = mapped_column(String(30))  # see criteria.Decision
    decision_reasons: Mapped[list | None] = mapped_column(JSON)

    applications: Mapped[list["Application"]] = relationship(back_populates="listing")

    __table_args__ = ({"sqlite_autoincrement": True},)

    @property
    def address(self) -> str:
        parts = [p for p in [self.street, self.house_number] if p]
        line = " ".join(parts) if parts else (self.title or "")
        if self.city:
            line = f"{line}, {self.city}" if line else self.city
        return line


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"), index=True)
    # pending_approval | approved | skipped | applying | applied | manual | failed | dry_run
    status: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    telegram_message_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    listing: Mapped[Listing] = relationship(back_populates="applications")


class Account(Base):
    __tablename__ = "accounts"

    source: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(200))
    password_enc: Mapped[str] = mapped_column(Text)
    last_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str | None] = mapped_column(String(200))


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)


class Event(Base):
    """Small activity log shown on the dashboard."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    level: Mapped[str] = mapped_column(String(10))
    source: Mapped[str | None] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)


_engine = None
_SessionLocal: sessionmaker | None = None


def init_db(url: str | None = None) -> None:
    global _engine, _SessionLocal
    url = url or f"sqlite:///{get_config().db_path}"
    _engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(_engine, "connect")
    def _pragmas(dbapi_conn, _):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(_engine)
    with _engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_listing_source_ext ON listings(source, external_id)"
        )
    _SessionLocal = sessionmaker(_engine, expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    if _SessionLocal is None:
        init_db()
    assert _SessionLocal is not None
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def log_event(message: str, level: str = "info", source: str | None = None) -> None:
    import logging

    logging.getLogger("app").log(logging.getLevelName(level.upper()), "[%s] %s", source or "-", message)
    with session_scope() as s:
        s.add(Event(level=level, source=source, message=message[:4000]))
