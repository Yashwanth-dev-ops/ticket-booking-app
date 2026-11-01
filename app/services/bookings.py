"""Booking logic: holding seats, paying, cancelling, refunds, check-in.

How double booking is prevented
-------------------------------
When someone selects seats we lock those seat rows in the database
(SELECT ... FOR UPDATE), always in the same order (by id). A second
customer trying to grab the same seat at the same moment waits for the
first transaction to finish, then sees the seat is no longer free and
gets a clear "seat just taken" message. Locking in a fixed order means
two customers can't end up waiting on each other forever (a deadlock).

A held seat belongs to a PENDING booking until `hold_expires_at`. If
the customer doesn't pay in time, the seat becomes free again: either
when someone else selects it, or when the `release-expired-holds`
command runs (schedule it with cron or a systemd timer).
"""

import logging
import secrets
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import metrics
from app.config import get_settings
from app.formatting import format_dt, rupees
from app.models import (
    Booking,
    BookingEvent,
    BookingItem,
    BookingStatus,
    Event,
    EventStatus,
    Payment,
    PaymentStatus,
    Role,
    Seat,
    SeatStatus,
    User,
    utcnow,
)
from app.payments import METHODS, TEST_OUTCOMES, calculate_charges, get_gateway
from app.services import audit

log = logging.getLogger(__name__)

# No 0/O or 1/I, so codes are easy to read out loud at the venue gate.
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class BookingError(Exception):
    """An expected problem with a message that is safe to show the user."""


class SeatsUnavailable(BookingError):
    pass


class HoldExpired(BookingError):
    pass


class PaymentFailed(BookingError):
    pass


def _ticket_code() -> str:
    return "TB-" + "".join(secrets.choice(_CODE_ALPHABET) for _ in range(10))


def add_timeline(db: Session, booking: Booking, kind: str, message: str) -> None:
    db.add(BookingEvent(booking_id=booking.id, kind=kind, message=message[:300]))


def _lock_booking(db: Session, public_id: str, user: User | None = None) -> Booking | None:
    query = select(Booking).where(Booking.public_id == public_id).with_for_update()
    if user is not None:
        query = query.where(Booking.user_id == user.id)
    return db.scalar(query)


def _release_seats(db: Session, booking: Booking) -> None:
    seats = db.scalars(
        select(Seat).where(Seat.booking_id == booking.id).order_by(Seat.id).with_for_update()
    ).all()
    for seat in seats:
        seat.status = SeatStatus.AVAILABLE
        seat.booking_id = None
        seat.held_until = None


def _end_booking(db: Session, booking: Booking, status: BookingStatus, reason: str) -> None:
    _release_seats(db, booking)
    booking.status = status
    if status == BookingStatus.CANCELLED:
        booking.cancelled_at = utcnow()
    add_timeline(db, booking, status.value, reason)


def hold_seats(db: Session, user: User, event_id: int, seat_ids: list[int]) -> Booking:
    settings = get_settings()
    seat_ids = sorted(set(seat_ids))
    if not seat_ids:
        raise BookingError("Select at least one seat.")
    if len(seat_ids) > settings.max_seats_per_booking:
        raise BookingError(f"You can book at most {settings.max_seats_per_booking} seats at a time.")

    now = utcnow()
    event = db.get(Event, event_id)
    if event is None or event.status != EventStatus.PUBLISHED:
        raise BookingError("This event is not open for booking.")
    if event.starts_at <= now:
        raise BookingError("This event has already started.")

    # A customer has at most one unpaid hold per event: drop the old one.
    old_holds = db.scalars(
        select(Booking)
        .where(
            Booking.user_id == user.id,
            Booking.event_id == event.id,
            Booking.status == BookingStatus.PENDING,
        )
        .order_by(Booking.id)
        .with_for_update()
    ).all()
    for old in old_holds:
        _end_booking(db, old, BookingStatus.CANCELLED, "Replaced by a new seat selection")
    db.flush()

    seats = db.scalars(
        select(Seat)
        .where(Seat.id.in_(seat_ids), Seat.event_id == event.id)
        .order_by(Seat.id)
        .with_for_update()
    ).all()
    if len(seats) != len(seat_ids):
        db.rollback()
        raise SeatsUnavailable("Some of the selected seats don't exist.")
    taken = [s.label for s in seats if not s.is_free(now)]
    if taken:
        db.rollback()
        metrics.SEAT_HOLDS.labels("conflict").inc()
        raise SeatsUnavailable(f"Sorry, these seats were just taken: {', '.join(taken)}. Please pick others.")

    expires = now + timedelta(minutes=settings.seat_hold_minutes)
    booking = Booking(
        public_id=uuid.uuid4().hex,
        user_id=user.id,
        event_id=event.id,
        status=BookingStatus.PENDING,
        hold_expires_at=expires,
    )
    db.add(booking)
    db.flush()

    subtotal = 0
    for seat in seats:
        # If this seat came from someone else's expired hold, that
        # booking will fail at payment time and be cleaned up then.
        seat.status = SeatStatus.HELD
        seat.booking_id = booking.id
        seat.held_until = expires
        db.add(BookingItem(booking_id=booking.id, seat_id=seat.id, seat_label=seat.label, price_paise=seat.price_paise))
        subtotal += seat.price_paise

    fee, tax, total = calculate_charges(subtotal)
    booking.subtotal_paise, booking.fee_paise, booking.tax_paise, booking.total_paise = subtotal, fee, tax, total
    add_timeline(db, booking, "held", f"{len(seats)} seat(s) held until {format_dt(expires)}")
    db.commit()
    metrics.SEAT_HOLDS.labels("success").inc()
    log.info("seats held", extra={"fields": {"booking": booking.public_id, "seats": len(seats)}})
    return booking


def pay_for_booking(db: Session, user: User, public_id: str, method: str, test_outcome: str) -> Booking:
    if method not in METHODS:
        raise BookingError("Please choose a payment method.")
    if test_outcome not in TEST_OUTCOMES:
        raise BookingError("Please choose a test outcome.")

    booking = _lock_booking(db, public_id, user)
    if booking is None:
        raise BookingError("Booking not found.")
    if booking.status == BookingStatus.CONFIRMED:
        db.rollback()
        return booking  # already paid: a double click must not charge twice
    if booking.status != BookingStatus.PENDING:
        db.rollback()
        raise BookingError("This booking can no longer be paid. Please select seats again.")

    now = utcnow()
    if booking.hold_expires_at < now:
        _end_booking(db, booking, BookingStatus.EXPIRED, "Seat hold expired before payment")
        db.commit()
        raise HoldExpired("Your seat hold expired. Please select seats again.")

    seats = db.scalars(
        select(Seat).where(Seat.booking_id == booking.id).order_by(Seat.id).with_for_update()
    ).all()
    if len(seats) != len(booking.items) or any(s.status != SeatStatus.HELD for s in seats):
        _end_booking(db, booking, BookingStatus.EXPIRED, "Some seats were released before payment")
        db.commit()
        raise HoldExpired("Some of your seats were released. Please select seats again.")

    gateway = get_gateway()
    attempt = len(booking.payments) + 1
    # Note: we call the gateway while holding row locks. That keeps the
    # logic simple and correct; at very large scale you'd split this into
    # "start payment" and a webhook that confirms it.
    result = gateway.charge(
        booking.total_paise, method, idempotency_key=f"{booking.public_id}:{attempt}", test_outcome=test_outcome
    )
    db.add(
        Payment(
            booking_id=booking.id,
            provider=gateway.name,
            method=method,
            kind="charge",
            provider_ref=result.reference or "-",
            amount_paise=booking.total_paise,
            status=PaymentStatus.SUCCEEDED if result.ok else PaymentStatus.FAILED,
            failure_reason=result.error,
        )
    )
    if not result.ok:
        add_timeline(db, booking, "payment_failed", f"Payment via {METHODS[method]} failed: {result.error}")
        db.commit()
        metrics.PAYMENTS.labels("failed").inc()
        raise PaymentFailed(f"{result.error} Your seats are still held until {format_dt(booking.hold_expires_at)}.")

    for seat in seats:
        seat.status = SeatStatus.SOLD
        seat.held_until = None
    booking.status = BookingStatus.CONFIRMED
    booking.confirmed_at = now
    booking.ticket_code = _ticket_code()
    booking.invoice_number = f"INV-{now:%Y%m}-{booking.id:07d}"
    add_timeline(db, booking, "paid", f"Paid {rupees(booking.total_paise)} via {METHODS[method]} (demo money)")
    add_timeline(db, booking, "confirmed", f"Ticket {booking.ticket_code} issued")
    db.commit()
    metrics.PAYMENTS.labels("succeeded").inc()
    metrics.BOOKINGS_CONFIRMED.inc()
    log.info("booking confirmed", extra={"fields": {"booking": booking.public_id, "total_paise": booking.total_paise}})

    from app import jobs
    from app.queue import enqueue

    enqueue(jobs.send_ticket_email, booking.id)
    return booking


def refund_and_cancel(db: Session, booking: Booking, reason: str) -> None:
    """Refund a confirmed booking's payment and free its seats. Caller commits."""
    charge = next(
        (p for p in booking.payments if p.kind == "charge" and p.status == PaymentStatus.SUCCEEDED), None
    )
    if charge is not None:
        result = get_gateway().refund(charge.provider_ref, charge.amount_paise)
        db.add(
            Payment(
                booking_id=booking.id,
                provider=charge.provider,
                method=charge.method,
                kind="refund",
                provider_ref=result.reference or "-",
                amount_paise=charge.amount_paise,
                status=PaymentStatus.REFUNDED if result.ok else PaymentStatus.FAILED,
                failure_reason=result.error,
            )
        )
        if not result.ok:
            raise BookingError("The refund failed. Please try again later.")
        add_timeline(db, booking, "refunded", f"Refund of {rupees(charge.amount_paise)} issued (demo money)")
    _end_booking(db, booking, BookingStatus.CANCELLED, reason)


def cancel_booking(db: Session, actor: User, public_id: str) -> Booking:
    is_admin = actor.role == Role.ADMIN
    booking = _lock_booking(db, public_id, None if is_admin else actor)
    if booking is None:
        raise BookingError("Booking not found.")
    who = "an admin" if is_admin and booking.user_id != actor.id else "the customer"

    if booking.status == BookingStatus.PENDING:
        _end_booking(db, booking, BookingStatus.CANCELLED, f"Seat hold cancelled by {who}")
        db.commit()
        return booking
    if booking.status != BookingStatus.CONFIRMED:
        db.rollback()
        raise BookingError("This booking is already closed.")
    if booking.checked_in_at is not None:
        db.rollback()
        raise BookingError("This ticket was already used for entry and can't be cancelled.")
    if booking.event.starts_at <= utcnow():
        db.rollback()
        raise BookingError("Tickets can't be cancelled after the event has started.")

    refund_and_cancel(db, booking, f"Booking cancelled by {who}")
    if is_admin:
        audit.record(db, actor, "booking.cancel", f"booking:{booking.public_id}")
    db.commit()

    from app import jobs
    from app.queue import enqueue

    enqueue(jobs.send_cancellation_email, booking.id)
    return booking


def check_in(db: Session, staff: User, ticket_code: str) -> Booking:
    code = ticket_code.strip().upper()
    booking = db.scalar(select(Booking).where(Booking.ticket_code == code).with_for_update())
    if booking is None:
        raise BookingError("No ticket found with that code.")
    if staff.role != Role.ADMIN and booking.event.organizer_id != staff.id:
        db.rollback()
        raise BookingError("This ticket is for another organizer's event.")
    if booking.status != BookingStatus.CONFIRMED:
        db.rollback()
        raise BookingError(f"This ticket is {booking.status} and not valid for entry.")
    if booking.checked_in_at is not None:
        db.rollback()
        raise BookingError(f"Already used: this ticket was checked in at {format_dt(booking.checked_in_at)}.")
    booking.checked_in_at = utcnow()
    add_timeline(db, booking, "checked_in", f"Checked in at the venue by {staff.full_name}")
    audit.record(db, staff, "ticket.check_in", f"booking:{booking.public_id}", code)
    db.commit()
    return booking


def release_expired_holds(db: Session, limit: int = 500) -> int:
    """Expire unpaid bookings whose hold ran out. Safe to run in parallel."""
    bookings = db.scalars(
        select(Booking)
        .where(Booking.status == BookingStatus.PENDING, Booking.hold_expires_at < utcnow())
        .order_by(Booking.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    for booking in bookings:
        _end_booking(db, booking, BookingStatus.EXPIRED, "Seat hold expired before payment")
    db.commit()
    if bookings:
        log.info("released expired holds", extra={"fields": {"count": len(bookings)}})
    return len(bookings)
