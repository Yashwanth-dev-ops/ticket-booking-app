from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Booking, BookingStatus, Role, User, utcnow
from app.payments import METHODS, TEST_OUTCOMES
from app.security import check_csrf
from app.services.bookings import BookingError, cancel_booking, hold_seats, pay_for_booking
from app.tickets import ticket_qr_png
from app.web import enforce_rate_limit, flash, redirect, render, require_user

router = APIRouter()


def _get_visible_booking(db: Session, public_id: str, user: User) -> Booking:
    booking = db.scalar(select(Booking).where(Booking.public_id == public_id))
    if booking is None:
        raise HTTPException(404, "Booking not found.")
    allowed = (
        booking.user_id == user.id
        or user.role == Role.ADMIN
        or (user.role == Role.ORGANIZER and booking.event.organizer_id == user.id)
    )
    if not allowed:
        # 404, not 403: don't reveal that the booking exists.
        raise HTTPException(404, "Booking not found.")
    return booking


@router.post("/events/{event_id}/hold")
async def hold(
    request: Request,
    event_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    form = await request.form()
    check_csrf(request, form.get("csrf_token"))
    enforce_rate_limit(request, "hold", limit=20, window_seconds=60, identity=f"user:{user.id}")
    try:
        seat_ids = [int(v) for v in form.getlist("seat_ids")]
    except ValueError:
        raise HTTPException(400, "Invalid seat selection.") from None
    try:
        booking = hold_seats(db, user, event_id, seat_ids)
    except BookingError as exc:
        flash(request, str(exc), "error")
        return redirect(f"/events/{event_id}")
    return redirect(f"/bookings/{booking.public_id}/checkout")


@router.get("/bookings/{public_id}/checkout")
def checkout(request: Request, public_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    booking = _get_visible_booking(db, public_id, user)
    if booking.user_id != user.id:
        raise HTTPException(404, "Booking not found.")
    if booking.status != BookingStatus.PENDING:
        return redirect(f"/bookings/{public_id}")
    seconds_left = max(0, int((booking.hold_expires_at - utcnow()).total_seconds()))
    return render(request, "bookings/checkout.html", {
        "booking": booking, "methods": METHODS, "outcomes": TEST_OUTCOMES, "seconds_left": seconds_left,
    })


@router.post("/bookings/{public_id}/pay")
def pay(
    request: Request,
    public_id: str,
    method: str = Form(""),
    test_outcome: str = Form("success"),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    check_csrf(request, csrf_token)
    enforce_rate_limit(request, "pay", limit=10, window_seconds=60, identity=f"user:{user.id}")
    try:
        booking = pay_for_booking(db, user, public_id, method, test_outcome)
    except BookingError as exc:
        flash(request, str(exc), "error")
        booking = db.scalar(select(Booking).where(Booking.public_id == public_id, Booking.user_id == user.id))
        if booking is not None and booking.status == BookingStatus.PENDING:
            return redirect(f"/bookings/{public_id}/checkout")
        if booking is not None:
            return redirect(f"/events/{booking.event_id}")
        return redirect("/")
    flash(request, "Payment successful. Your tickets are confirmed!", "success")
    return redirect(f"/bookings/{booking.public_id}")


@router.get("/bookings/{public_id}")
def booking_detail(request: Request, public_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    booking = _get_visible_booking(db, public_id, user)
    can_cancel = (
        booking.status in (BookingStatus.PENDING, BookingStatus.CONFIRMED)
        and booking.checked_in_at is None
        and booking.event.starts_at > utcnow()
        and (booking.user_id == user.id or user.role == Role.ADMIN)
    )
    return render(request, "bookings/detail.html", {"booking": booking, "can_cancel": can_cancel, "methods": METHODS})


@router.get("/bookings/{public_id}/qr.png")
def booking_qr(public_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    booking = _get_visible_booking(db, public_id, user)
    if booking.status != BookingStatus.CONFIRMED or not booking.ticket_code:
        raise HTTPException(404, "No ticket for this booking.")
    return Response(ticket_qr_png(booking.ticket_code), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"})


@router.get("/bookings/{public_id}/receipt")
def receipt(request: Request, public_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    booking = _get_visible_booking(db, public_id, user)
    if not booking.invoice_number:
        raise HTTPException(404, "This booking has no receipt yet.")
    return render(request, "bookings/receipt.html", {"booking": booking, "methods": METHODS})


@router.post("/bookings/{public_id}/cancel")
def cancel(
    request: Request,
    public_id: str,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    check_csrf(request, csrf_token)
    try:
        booking = cancel_booking(db, user, public_id)
    except BookingError as exc:
        flash(request, str(exc), "error")
        return redirect(f"/bookings/{public_id}")
    flash(request, "Booking cancelled." + (" A refund has been issued (demo money)." if booking.payments else ""), "success")
    return redirect(f"/bookings/{public_id}")


@router.get("/my/bookings")
def my_bookings(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    bookings = db.scalars(
        select(Booking)
        .where(Booking.user_id == user.id, Booking.status != BookingStatus.EXPIRED)
        .order_by(Booking.created_at.desc())
        .limit(100)
    ).all()
    return render(request, "bookings/my.html", {"bookings": bookings, "now": utcnow()})
