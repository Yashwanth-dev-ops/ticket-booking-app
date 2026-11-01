import csv
import io

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.formatting import format_dt, local_tz, parse_local_datetime, rupees
from app.models import Booking, BookingStatus, Event, EventStatus, Role, Seat, User
from app.security import check_csrf
from app.services import audit
from app.services.bookings import BookingError, check_in
from app.services.events import (
    EventError,
    bump_events_version,
    cancel_event,
    event_sales,
    parse_seat_layout,
    publish_event,
    replace_seats,
    validate_event_fields,
)
from app.storage import InvalidUpload, get_storage, store_poster
from app.web import flash, redirect, render, require_roles

router = APIRouter(prefix="/organizer")
staff = require_roles(Role.ORGANIZER, Role.ADMIN)

EXAMPLE_LAYOUT = "PLATINUM 2 10 2500\nGOLD 4 12 1500\nSILVER 6 14 800"


def _own_event(db: Session, event_id: int, user: User) -> Event:
    event = db.get(Event, event_id)
    if event is None or (user.role != Role.ADMIN and event.organizer_id != user.id):
        raise HTTPException(404, "Event not found.")
    return event


@router.get("")
def dashboard(request: Request, db: Session = Depends(get_db), user: User = Depends(staff)):
    query = select(Event).order_by(Event.starts_at.desc())
    if user.role != Role.ADMIN:
        query = query.where(Event.organizer_id == user.id)
    events = db.scalars(query.limit(200)).all()
    rows = [{"event": e, "sales": event_sales(db, e)} for e in events]
    return render(request, "organizer/dashboard.html", {"rows": rows})


@router.get("/events/new")
def new_event_form(request: Request, user: User = Depends(staff)):
    return render(request, "organizer/event_form.html", {"event": None, "form": {}})


def _event_form_values(title, description, venue, city, starts_at):
    try:
        when = parse_local_datetime(starts_at)
    except ValueError:
        raise EventError("Please enter a valid start date and time.") from None
    validate_event_fields(title, venue, city, when, description)
    return title.strip(), description.strip(), venue.strip(), city.strip().title(), when


@router.post("/events/new")
def create_event(
    request: Request,
    title: str = Form(""),
    description: str = Form(""),
    venue: str = Form(""),
    city: str = Form(""),
    starts_at: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(staff),
):
    check_csrf(request, csrf_token)
    form = {"title": title, "description": description, "venue": venue, "city": city, "starts_at": starts_at}
    try:
        title, description, venue, city, when = _event_form_values(title, description, venue, city, starts_at)
    except EventError as exc:
        return render(request, "organizer/event_form.html", {"event": None, "form": form, "error": str(exc)}, 400)
    event = Event(organizer_id=user.id, title=title, description=description, venue=venue, city=city,
                  starts_at=when, status=EventStatus.DRAFT)
    db.add(event)
    db.flush()
    audit.record(db, user, "event.create", f"event:{event.id}", title, request)
    db.commit()
    flash(request, "Event created as a draft. Now add the seat layout and a poster.", "success")
    return redirect(f"/organizer/events/{event.id}")


@router.get("/events/{event_id}")
def manage_event(request: Request, event_id: int, db: Session = Depends(get_db), user: User = Depends(staff)):
    event = _own_event(db, event_id, user)
    layout = db.execute(
        select(Seat.section, func.count(func.distinct(Seat.row_label)), func.max(Seat.number), func.max(Seat.price_paise))
        .where(Seat.event_id == event.id)
        .group_by(Seat.section)
        .order_by(func.min(Seat.id))
    ).all()
    layout_text = "\n".join(f"{s} {rows} {seats} {price / 100:g}" for s, rows, seats, price in layout)
    return render(request, "organizer/manage.html", {
        "event": event,
        "sales": event_sales(db, event),
        "layout_text": layout_text or EXAMPLE_LAYOUT,
        "has_seats": bool(layout),
        "form": {
            "title": event.title, "description": event.description, "venue": event.venue, "city": event.city,
            "starts_at": event.starts_at.astimezone(local_tz()).strftime("%Y-%m-%dT%H:%M"),
        },
    })


@router.post("/events/{event_id}/edit")
def edit_event(
    request: Request,
    event_id: int,
    title: str = Form(""),
    description: str = Form(""),
    venue: str = Form(""),
    city: str = Form(""),
    starts_at: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(staff),
):
    check_csrf(request, csrf_token)
    event = _own_event(db, event_id, user)
    if event.status == EventStatus.CANCELLED:
        flash(request, "Cancelled events can't be edited.", "error")
        return redirect(f"/organizer/events/{event_id}")
    try:
        title, description, venue, city, when = _event_form_values(title, description, venue, city, starts_at)
    except EventError as exc:
        flash(request, str(exc), "error")
        return redirect(f"/organizer/events/{event_id}")
    changes = []
    if when != event.starts_at:
        changes.append(f"time {format_dt(event.starts_at)} -> {format_dt(when)}")
    if venue != event.venue:
        changes.append(f"venue {event.venue} -> {venue}")
    event.title, event.description, event.venue, event.city, event.starts_at = title, description, venue, city, when
    audit.record(db, user, "event.edit", f"event:{event.id}", "; ".join(changes) or "details", request)
    db.commit()
    bump_events_version()
    flash(request, "Event updated.", "success")
    return redirect(f"/organizer/events/{event_id}")


@router.post("/events/{event_id}/seats")
def set_seats(
    request: Request,
    event_id: int,
    layout: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(staff),
):
    check_csrf(request, csrf_token)
    event = _own_event(db, event_id, user)
    try:
        count = replace_seats(db, event, parse_seat_layout(layout))
    except EventError as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return redirect(f"/organizer/events/{event_id}")
    audit.record(db, user, "event.seats", f"event:{event.id}", f"{count} seats", request)
    db.commit()
    flash(request, f"Seat layout saved: {count} seats.", "success")
    return redirect(f"/organizer/events/{event_id}")


@router.post("/events/{event_id}/poster")
async def upload_poster(
    request: Request,
    event_id: int,
    poster: UploadFile = File(...),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(staff),
):
    check_csrf(request, csrf_token)
    event = _own_event(db, event_id, user)
    data = await poster.read()
    try:
        key = store_poster(event.id, data)
    except InvalidUpload as exc:
        flash(request, str(exc), "error")
        return redirect(f"/organizer/events/{event_id}")
    old_key = event.poster_key
    event.poster_key = key
    db.commit()
    if old_key:
        get_storage().delete(old_key)
    bump_events_version()
    flash(request, "Poster uploaded.", "success")
    return redirect(f"/organizer/events/{event_id}")


@router.post("/events/{event_id}/publish")
def publish(request: Request, event_id: int, csrf_token: str = Form(""), db: Session = Depends(get_db),
            user: User = Depends(staff)):
    check_csrf(request, csrf_token)
    event = _own_event(db, event_id, user)
    try:
        publish_event(db, user, event, request)
    except EventError as exc:
        flash(request, str(exc), "error")
    else:
        flash(request, "Event published. Customers can book now.", "success")
    return redirect(f"/organizer/events/{event_id}")


@router.post("/events/{event_id}/cancel")
def cancel(request: Request, event_id: int, csrf_token: str = Form(""), db: Session = Depends(get_db),
           user: User = Depends(staff)):
    check_csrf(request, csrf_token)
    event = _own_event(db, event_id, user)
    try:
        cancel_event(db, user, event, request)
    except EventError as exc:
        flash(request, str(exc), "error")
    else:
        flash(request, "Event cancelled. All bookings are being refunded in the background.", "success")
    return redirect(f"/organizer/events/{event_id}")


def _event_bookings(db: Session, event: Event) -> list[Booking]:
    return list(db.scalars(
        select(Booking)
        .where(Booking.event_id == event.id, Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.CANCELLED]))
        .order_by(Booking.confirmed_at.desc().nulls_last())
    ).all())


@router.get("/events/{event_id}/sales")
def sales(request: Request, event_id: int, db: Session = Depends(get_db), user: User = Depends(staff)):
    event = _own_event(db, event_id, user)
    return render(request, "organizer/sales.html", {
        "event": event, "sales": event_sales(db, event), "bookings": _event_bookings(db, event),
    })


@router.get("/events/{event_id}/sales.csv")
def sales_csv(event_id: int, db: Session = Depends(get_db), user: User = Depends(staff)):
    event = _own_event(db, event_id, user)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["booking", "invoice", "ticket_code", "status", "customer", "email", "seats",
                     "tickets_rupees", "fee_rupees", "gst_rupees", "total_rupees", "confirmed_at", "checked_in_at"])
    for b in _event_bookings(db, event):
        writer.writerow([
            b.public_id, b.invoice_number, b.ticket_code, b.status, b.user.full_name, b.user.email,
            " ".join(i.seat_label for i in b.items), f"{b.subtotal_paise / 100:.2f}", f"{b.fee_paise / 100:.2f}",
            f"{b.tax_paise / 100:.2f}", f"{b.total_paise / 100:.2f}", format_dt(b.confirmed_at), format_dt(b.checked_in_at),
        ])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="event-{event.id}-sales.csv"'})


@router.get("/check-in")
def check_in_form(request: Request, user: User = Depends(staff)):
    return render(request, "organizer/check_in.html", {})


@router.post("/check-in")
def check_in_submit(
    request: Request,
    ticket_code: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(staff),
):
    check_csrf(request, csrf_token)
    try:
        booking = check_in(db, user, ticket_code)
    except BookingError as exc:
        return render(request, "organizer/check_in.html", {"error": str(exc), "code": ticket_code}, 400)
    return render(request, "organizer/check_in.html", {
        "ok": booking, "message": f"Valid ticket: {len(booking.items)} seat(s) for {booking.user.full_name}. "
                                  f"Seats: {', '.join(i.seat_label for i in booking.items)}. Total {rupees(booking.total_paise)}.",
    })
