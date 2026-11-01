from collections import OrderedDict
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Event, EventStatus, Role, User, utcnow
from app.services.events import cities, list_published_events
from app.web import get_current_user, render

router = APIRouter()


@router.get("/")
def home(
    request: Request,
    q: str = "",
    city: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
    _user: User | None = Depends(get_current_user),
):
    data = list_published_events(db, q, city, page)
    for e in data["events"]:
        e["starts_at"] = datetime.fromisoformat(e["starts_at"])
    return render(request, "events/list.html", {**data, "q": q, "city": city, "cities": cities(db)})


def seat_map(event: Event, now: datetime) -> "OrderedDict[str, OrderedDict[str, list]]":
    """Seats grouped as {section: {row: [seat, ...]}} for drawing the map."""
    sections: OrderedDict = OrderedDict()
    for seat in sorted(event.seats, key=lambda s: (s.id)):
        sections.setdefault(seat.section, OrderedDict()).setdefault(seat.row_label, []).append(
            {"id": seat.id, "number": seat.number, "label": seat.label, "price_paise": seat.price_paise,
             "free": seat.is_free(now)}
        )
    return sections


@router.get("/events/{event_id}")
def event_detail(
    request: Request,
    event_id: int,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_current_user),
):
    event = db.get(Event, event_id)
    if event is None:
        raise HTTPException(404, "Event not found.")
    is_owner = user is not None and (user.role == Role.ADMIN or user.id == event.organizer_id)
    if event.status == EventStatus.DRAFT and not is_owner:
        raise HTTPException(404, "Event not found.")
    now = utcnow()
    sections = seat_map(event, now)
    prices = sorted({s["price_paise"] for rows in sections.values() for seats in rows.values() for s in seats})
    return render(request, "events/detail.html", {
        "event": event,
        "sections": sections,
        "prices": prices,
        "bookable": event.status == EventStatus.PUBLISHED and event.starts_at > now,
        "is_owner": is_owner,
    })
