"""Background jobs, run by the worker process.

Every job opens its own database session, and is written so that
running it twice does no harm (RQ retries failed jobs).
"""

import logging

from sqlalchemy import select

from app import metrics
from app.db import SessionLocal
from app.emailer import Attachment, OutgoingEmail, send_email
from app.formatting import format_dt, rupees
from app.models import Booking, BookingEvent, BookingStatus
from app.services.bookings import _end_booking, add_timeline, refund_and_cancel
from app.tickets import receipt_text, ticket_qr_png

log = logging.getLogger(__name__)


def _already_done(db, booking: Booking, kind: str) -> bool:
    return db.scalar(
        select(BookingEvent.id).where(BookingEvent.booking_id == booking.id, BookingEvent.kind == kind)
    ) is not None


def send_ticket_email(booking_id: int) -> None:
    with SessionLocal() as db:
        booking = db.get(Booking, booking_id)
        if booking is None or booking.status != BookingStatus.CONFIRMED:
            return
        if _already_done(db, booking, "ticket_emailed"):
            return
        try:
            send_email(
                OutgoingEmail(
                    to=booking.user.email,
                    subject=f"Your tickets for {booking.event.title} ({booking.ticket_code})",
                    body=(
                        f"Hi {booking.user.full_name},\n\nYour booking is confirmed. "
                        f"Show the attached QR code at the entrance.\n\n{receipt_text(booking)}\n"
                    ),
                    attachments=[Attachment(f"{booking.ticket_code}.png", ticket_qr_png(booking.ticket_code), "image", "png")],
                )
            )
        except Exception:
            metrics.JOBS.labels("send_ticket_email", "failed").inc()
            raise
        add_timeline(db, booking, "ticket_emailed", f"Ticket and receipt emailed to {booking.user.email}")
        db.commit()
        metrics.JOBS.labels("send_ticket_email", "succeeded").inc()


def send_cancellation_email(booking_id: int) -> None:
    with SessionLocal() as db:
        booking = db.get(Booking, booking_id)
        if booking is None or booking.status != BookingStatus.CANCELLED:
            return
        if _already_done(db, booking, "cancellation_emailed"):
            return
        refunded = sum(p.amount_paise for p in booking.payments if p.kind == "refund")
        send_email(
            OutgoingEmail(
                to=booking.user.email,
                subject=f"Booking cancelled: {booking.event.title}",
                body=(
                    f"Hi {booking.user.full_name},\n\nYour booking {booking.public_id} for "
                    f"{booking.event.title} on {format_dt(booking.event.starts_at)} has been cancelled.\n"
                    f"Refund: {rupees(refunded)} (demo money).\n"
                ),
            )
        )
        add_timeline(db, booking, "cancellation_emailed", f"Cancellation notice emailed to {booking.user.email}")
        db.commit()
        metrics.JOBS.labels("send_cancellation_email", "succeeded").inc()


def refund_event_bookings(event_id: int) -> None:
    """After an organizer cancels an event: refund every booking, one at a time."""
    from app.queue import enqueue

    with SessionLocal() as db:
        ids = db.scalars(
            select(Booking.id).where(
                Booking.event_id == event_id,
                Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.PENDING]),
            )
        ).all()

    refunded = 0
    for booking_id in ids:
        # One transaction per booking: if the job crashes halfway, the
        # finished refunds stay done and a retry continues with the rest.
        with SessionLocal() as db:
            booking = db.scalar(select(Booking).where(Booking.id == booking_id).with_for_update())
            if booking is None:
                continue
            if booking.status == BookingStatus.PENDING:
                _end_booking(db, booking, BookingStatus.CANCELLED, "Event cancelled by the organizer")
                db.commit()
            elif booking.status == BookingStatus.CONFIRMED:
                refund_and_cancel(db, booking, "Event cancelled by the organizer")
                db.commit()
                refunded += 1
                enqueue(send_cancellation_email, booking.id)
    log.info("event bookings refunded", extra={"fields": {"event_id": event_id, "refunded": refunded}})
    metrics.JOBS.labels("refund_event_bookings", "succeeded").inc()
