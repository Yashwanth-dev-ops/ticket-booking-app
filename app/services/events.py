"""Events: creating, seat layouts, publishing, cancelling, listing."""

import logging
import re
from dataclasses import dataclass
from datetime import datetime

from fastapi import Request
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Booking, BookingStatus, Event, EventStatus, Seat, SeatStatus, User, utcnow
from app.redis_client import cache_get, cache_set, get_redis
from app.services import audit

log = logging.getLogger(__name__)

PAGE_SIZE = 12
MAX_SEATS_PER_EVENT = 2000
ROW_LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_SECTION_RE = re.compile(r"^[A-Za-z0-9]{1,20}$")
_EVENTS_VERSION_KEY = "events:version"


class EventError(Exception):
    pass


@dataclass
class SectionSpec:
    section: str
    rows: int
    seats_per_row: int
    price_paise: int


def validate_event_fields(title: str, venue: str, city: str, starts_at: datetime, description: str) -> None:
    if not title.strip() or len(title) > 200:
        raise EventError("Title is required (up to 200 characters).")
    if not venue.strip() or len(venue) > 200:
        raise EventError("Venue is required (up to 200 characters).")
    if not city.strip() or len(city) > 100:
        raise EventError("City is required (up to 100 characters).")
    if len(description) > 5000:
        raise EventError("Description is too long (up to 5000 characters).")
    if starts_at <= utcnow():
        raise EventError("The event must start in the future.")


def parse_seat_layout(text: str) -> list[SectionSpec]:
    """Parse lines like `GOLD 3 10 1500` = section, rows, seats per row, price in rupees."""
    specs: list[SectionSpec] = []
    seen: set[str] = set()
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.replace(",", " ").strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 4:
            raise EventError(f"Line {line_no}: expected 4 values: SECTION ROWS SEATS_PER_ROW PRICE")
        section, rows_s, seats_s, price_s = parts
        if not _SECTION_RE.match(section):
            raise EventError(f"Line {line_no}: section name must be letters/numbers, up to 20 characters.")
        section = section.upper()
        if section in seen:
            raise EventError(f"Line {line_no}: section {section} appears twice.")
        seen.add(section)
        try:
            rows, seats, price = int(rows_s), int(seats_s), float(price_s)
        except ValueError:
            raise EventError(f"Line {line_no}: rows and seats must be whole numbers, price a number.") from None
        if not 1 <= rows <= len(ROW_LABELS):
            raise EventError(f"Line {line_no}: rows must be between 1 and {len(ROW_LABELS)}.")
        if not 1 <= seats <= 50:
            raise EventError(f"Line {line_no}: seats per row must be between 1 and 50.")
        if not 0 <= price <= 100_000:
            raise EventError(f"Line {line_no}: price must be between 0 and 1,00,000 rupees.")
        specs.append(SectionSpec(section, rows, seats, round(price * 100)))
    if not specs:
        raise EventError("Add at least one section.")
    if sum(s.rows * s.seats_per_row for s in specs) > MAX_SEATS_PER_EVENT:
        raise EventError(f"An event can have at most {MAX_SEATS_PER_EVENT} seats.")
    return specs


def replace_seats(db: Session, event: Event, specs: list[SectionSpec]) -> int:
    if event.status != EventStatus.DRAFT:
        raise EventError("Seats can only be changed while the event is a draft.")
    db.execute(delete(Seat).where(Seat.event_id == event.id))
    count = 0
    for spec in specs:
        for r in range(spec.rows):
            for n in range(1, spec.seats_per_row + 1):
                db.add(Seat(event_id=event.id, section=spec.section, row_label=ROW_LABELS[r], number=n,
                            price_paise=spec.price_paise))
                count += 1
    return count


def publish_event(db: Session, actor: User, event: Event, request: Request | None = None) -> None:
    if event.status != EventStatus.DRAFT:
        raise EventError("Only draft events can be published.")
    if event.starts_at <= utcnow():
        raise EventError("This event's start time is in the past. Edit it first.")
    if not db.scalar(select(func.count(Seat.id)).where(Seat.event_id == event.id)):
        raise EventError("Add a seat layout before publishing.")
    event.status = EventStatus.PUBLISHED
    audit.record(db, actor, "event.publish", f"event:{event.id}", event.title, request)
    db.commit()
    bump_events_version()


def cancel_event(db: Session, actor: User, event: Event, request: Request | None = None) -> None:
    if event.status == EventStatus.CANCELLED:
        raise EventError("This event is already cancelled.")
    event.status = EventStatus.CANCELLED
    audit.record(db, actor, "event.cancel", f"event:{event.id}", event.title, request)
    db.commit()
    bump_events_version()

    from app import jobs
    from app.queue import enqueue

    enqueue(jobs.refund_event_bookings, event.id)


# --- Listing with a cache -------------------------------------------------
# Cached lists include a version number in their key. Publishing or
# cancelling an event bumps the version, so old cached pages are simply
# never read again (they expire on their own).

def bump_events_version() -> None:
    try:
        get_redis().incr(_EVENTS_VERSION_KEY)
    except Exception as exc:  # cache problems must never break a write
        log.warning("could not bump events cache version", extra={"fields": {"error": str(exc)}})


def _events_version() -> str:
    try:
        value = get_redis().get(_EVENTS_VERSION_KEY)
        return value.decode() if value else "0"
    except Exception:
        return "nocache"


def list_published_events(db: Session, q: str = "", city: str = "", page: int = 1) -> dict:
    q, city, page = q.strip()[:100], city.strip()[:100], max(1, min(page, 1000))
    version = _events_version()
    key = f"events:list:v{version}:{q.lower()}:{city.lower()}:{page}"
    if version != "nocache":
        cached = cache_get(key)
        if cached is not None:
            return cached

    query = select(Event).where(Event.status == EventStatus.PUBLISHED, Event.starts_at > utcnow())
    if q:
        like = f"%{q}%"
        query = query.where(or_(Event.title.ilike(like), Event.venue.ilike(like)))
    if city:
        query = query.where(Event.city.ilike(city))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    events = db.scalars(query.order_by(Event.starts_at).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()

    ids = [e.id for e in events]
    stats = {}
    if ids:
        rows = db.execute(
            select(
                Seat.event_id,
                func.min(Seat.price_paise),
                func.count(Seat.id).filter(Seat.status == SeatStatus.AVAILABLE),
            )
            .where(Seat.event_id.in_(ids))
            .group_by(Seat.event_id)
        ).all()
        stats = {r[0]: (r[1], r[2]) for r in rows}

    result = {
        "events": [
            {
                "id": e.id,
                "title": e.title,
                "venue": e.venue,
                "city": e.city,
                "starts_at": e.starts_at.isoformat(),
                "poster_key": e.poster_key,
                "min_price_paise": stats.get(e.id, (0, 0))[0],
                "seats_left": stats.get(e.id, (0, 0))[1],
            }
            for e in events
        ],
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "total": total,
    }
    if version != "nocache":
        cache_set(key, result, get_settings().events_cache_seconds)
    return result


def cities(db: Session) -> list[str]:
    return list(
        db.scalars(
            select(Event.city)
            .where(Event.status == EventStatus.PUBLISHED, Event.starts_at > utcnow())
            .distinct()
            .order_by(Event.city)
        )
    )


def event_sales(db: Session, event: Event) -> dict:
    confirmed = db.scalars(
        select(Booking).where(Booking.event_id == event.id, Booking.status == BookingStatus.CONFIRMED)
    ).all()
    seat_counts = dict(
        db.execute(
            select(Seat.status, func.count(Seat.id)).where(Seat.event_id == event.id).group_by(Seat.status)
        ).all()
    )
    return {
        "bookings": len(confirmed),
        "tickets": sum(len(b.items) for b in confirmed),
        "checked_in": sum(1 for b in confirmed if b.checked_in_at),
        "ticket_revenue_paise": sum(b.subtotal_paise for b in confirmed),
        "seats_sold": seat_counts.get(SeatStatus.SOLD, 0),
        "seats_held": seat_counts.get(SeatStatus.HELD, 0),
        "seats_available": seat_counts.get(SeatStatus.AVAILABLE, 0),
    }
