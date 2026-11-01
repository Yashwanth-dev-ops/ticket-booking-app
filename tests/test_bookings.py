import threading
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import emailer
from app.db import SessionLocal
from app.models import Booking, BookingStatus, Payment, Role, Seat, SeatStatus, User, utcnow
from app.services.bookings import (
    BookingError,
    HoldExpired,
    PaymentFailed,
    SeatsUnavailable,
    check_in,
    hold_seats,
    pay_for_booking,
    release_expired_holds,
)
from tests.conftest import csrf_from, login, make_event, make_user


def expire_hold(db, booking: Booking) -> None:
    """Pretend the hold timer ran out (booking and its seats)."""
    past = utcnow() - timedelta(seconds=1)
    booking.hold_expires_at = past
    for seat in db.scalars(select(Seat).where(Seat.booking_id == booking.id)):
        seat.held_until = past
    db.commit()


@pytest.fixture
def setup(db):
    organizer = make_user(db, "org@example.com", Role.ORGANIZER, "Org")
    customer = make_user(db, "cust@example.com", Role.CUSTOMER, "Cust")
    event = make_event(db, organizer, layout="A 1 5 100\nB 1 5 250")
    seats = db.scalars(select(Seat).where(Seat.event_id == event.id).order_by(Seat.id)).all()
    return organizer, customer, event, seats


def test_full_web_booking_flow(client, db, setup):
    _org, customer, event, seats = setup
    login(client, customer.email)
    token = csrf_from(client, f"/events/{event.id}")

    r = client.post(f"/events/{event.id}/hold", data={"csrf_token": token, "seat_ids": [seats[0].id, seats[5].id]},
                    follow_redirects=False)
    assert r.status_code == 303
    checkout_url = r.headers["location"]
    page = client.get(checkout_url).text
    # Tickets 100 + 250 = 350; fee 4% = 14; GST 18% of fee = 2.52; total 366.52
    assert "₹350.00" in page and "₹14.00" in page and "₹2.52" in page and "₹366.52" in page

    public_id = checkout_url.split("/")[2]
    pay_url = f"/bookings/{public_id}/pay"

    r = client.post(pay_url, data={"csrf_token": token, "method": "upi", "test_outcome": "declined"},
                    follow_redirects=False)
    assert r.headers["location"] == checkout_url  # back to checkout, seats still held
    db.expire_all()
    booking = db.scalar(select(Booking).where(Booking.public_id == public_id))
    assert booking.status == BookingStatus.PENDING

    r = client.post(pay_url, data={"csrf_token": token, "method": "card", "test_outcome": "success"},
                    follow_redirects=False)
    assert r.headers["location"] == f"/bookings/{public_id}"
    db.expire_all()
    booking = db.scalar(select(Booking).where(Booking.public_id == public_id))
    assert booking.status == BookingStatus.CONFIRMED
    assert booking.ticket_code.startswith("TB-") and booking.invoice_number.startswith("INV-")
    assert {s.status for s in db.scalars(select(Seat).where(Seat.booking_id == booking.id))} == {SeatStatus.SOLD}

    kinds = [t.kind for t in booking.timeline]
    assert kinds == ["held", "payment_failed", "paid", "confirmed", "ticket_emailed"]

    assert len(emailer.sent_messages) == 1
    mail = emailer.sent_messages[0]
    assert mail.to == customer.email and booking.ticket_code in mail.subject
    assert mail.attachments[0].content.startswith(b"\x89PNG")

    ticket = client.get(f"/bookings/{public_id}").text
    assert booking.ticket_code in ticket and "A-A1" in ticket
    qr = client.get(f"/bookings/{public_id}/qr.png")
    assert qr.status_code == 200 and qr.content.startswith(b"\x89PNG")
    receipt = client.get(f"/bookings/{public_id}/receipt").text
    assert booking.invoice_number in receipt and "₹366.52" in receipt

    # Paying again (double click, browser retry) never charges twice.
    client.post(pay_url, data={"csrf_token": token, "method": "card", "test_outcome": "success"})
    charges = db.scalars(select(Payment).where(Payment.booking_id == booking.id, Payment.status == "succeeded")).all()
    assert len(charges) == 1


def test_seat_already_taken(db, setup):
    _org, customer, event, seats = setup
    other = make_user(db, "other@example.com")
    hold_seats(db, customer, event.id, [seats[0].id])
    with pytest.raises(SeatsUnavailable):
        hold_seats(db, other, event.id, [seats[0].id, seats[1].id])
    db.expire_all()
    assert db.get(Seat, seats[1].id).status == SeatStatus.AVAILABLE  # nothing half-held


def test_only_one_customer_wins_a_seat_under_concurrency(db, setup):
    _org, _customer, event, seats = setup
    users = [make_user(db, f"racer{i}@example.com") for i in range(8)]
    results = []
    barrier = threading.Barrier(len(users))

    def attempt(user_id: int) -> None:
        with SessionLocal() as session:
            user = session.get(User, user_id)
            barrier.wait()
            try:
                hold_seats(session, user, event.id, [seats[2].id])
                results.append("won")
            except SeatsUnavailable:
                results.append("lost")

    threads = [threading.Thread(target=attempt, args=(u.id,)) for u in users]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("won") == 1 and results.count("lost") == 7


def test_expired_hold_cannot_be_paid_and_is_released(db, setup):
    _org, customer, event, seats = setup
    booking = hold_seats(db, customer, event.id, [seats[0].id])
    expire_hold(db, booking)
    with pytest.raises(HoldExpired):
        pay_for_booking(db, customer, booking.public_id, "upi", "success")
    db.expire_all()
    assert db.get(Booking, booking.id).status == BookingStatus.EXPIRED
    assert db.get(Seat, seats[0].id).status == SeatStatus.AVAILABLE


def test_release_expired_holds_command(db, setup):
    _org, customer, event, seats = setup
    booking = hold_seats(db, customer, event.id, [seats[0].id, seats[1].id])
    assert release_expired_holds(db) == 0
    expire_hold(db, booking)
    assert release_expired_holds(db) == 1
    db.expire_all()
    assert {db.get(Seat, s.id).status for s in seats[:2]} == {SeatStatus.AVAILABLE}


def test_someone_else_can_take_an_expired_hold(db, setup):
    _org, customer, event, seats = setup
    other = make_user(db, "other@example.com")
    first = hold_seats(db, customer, event.id, [seats[0].id])
    expire_hold(db, first)
    second = hold_seats(db, other, event.id, [seats[0].id])
    assert second.status == BookingStatus.PENDING
    with pytest.raises(HoldExpired):
        pay_for_booking(db, customer, first.public_id, "upi", "success")


def test_failed_payment_keeps_the_hold(db, setup):
    _org, customer, event, seats = setup
    booking = hold_seats(db, customer, event.id, [seats[0].id])
    with pytest.raises(PaymentFailed):
        pay_for_booking(db, customer, booking.public_id, "netbanking", "insufficient_funds")
    db.expire_all()
    assert db.get(Seat, seats[0].id).status == SeatStatus.HELD
    paid = pay_for_booking(db, customer, booking.public_id, "netbanking", "success")
    assert paid.status == BookingStatus.CONFIRMED


def test_new_selection_replaces_old_hold(db, setup):
    _org, customer, event, seats = setup
    first = hold_seats(db, customer, event.id, [seats[0].id])
    hold_seats(db, customer, event.id, [seats[1].id])
    db.expire_all()
    assert db.get(Booking, first.id).status == BookingStatus.CANCELLED
    assert db.get(Seat, seats[0].id).status == SeatStatus.AVAILABLE


def test_seat_limit(db, setup):
    _org, customer, event, _seats = setup
    with pytest.raises(BookingError, match="at most"):
        hold_seats(db, customer, event.id, list(range(1, 10)))


def test_cancel_confirmed_booking_refunds(client, db, setup):
    _org, customer, event, seats = setup
    booking = pay_for_booking(db, customer, hold_seats(db, customer, event.id, [seats[0].id]).public_id, "upi", "success")
    login(client, customer.email)
    token = csrf_from(client, f"/bookings/{booking.public_id}")
    client.post(f"/bookings/{booking.public_id}/cancel", data={"csrf_token": token})
    db.expire_all()
    booking = db.get(Booking, booking.id)
    assert booking.status == BookingStatus.CANCELLED
    assert any(p.kind == "refund" and p.status == "refunded" for p in booking.payments)
    assert db.get(Seat, seats[0].id).status == SeatStatus.AVAILABLE
    assert emailer.sent_messages[-1].subject.startswith("Booking cancelled")


def test_bookings_are_private(client, db, setup):
    _org, customer, event, seats = setup
    booking = hold_seats(db, customer, event.id, [seats[0].id])
    make_user(db, "nosy@example.com")
    login(client, "nosy@example.com")
    assert client.get(f"/bookings/{booking.public_id}").status_code == 404


def test_check_in_once_only(db, setup):
    organizer, customer, event, seats = setup
    booking = pay_for_booking(db, customer, hold_seats(db, customer, event.id, [seats[0].id]).public_id, "upi", "success")
    checked = check_in(db, organizer, booking.ticket_code.lower())
    assert checked.checked_in_at is not None
    with pytest.raises(BookingError, match="Already used"):
        check_in(db, organizer, booking.ticket_code)
    stranger = make_user(db, "org2@example.com", Role.ORGANIZER)
    with pytest.raises(BookingError):
        check_in(db, stranger, booking.ticket_code)


def test_cancelling_event_refunds_everyone(client, db, setup):
    organizer, customer, event, seats = setup
    other = make_user(db, "other@example.com")
    paid = pay_for_booking(db, customer, hold_seats(db, customer, event.id, [seats[0].id]).public_id, "upi", "success")
    pending = hold_seats(db, other, event.id, [seats[1].id])

    login(client, organizer.email)
    token = csrf_from(client, f"/organizer/events/{event.id}")
    client.post(f"/organizer/events/{event.id}/cancel", data={"csrf_token": token})

    db.expire_all()
    assert db.get(Booking, paid.id).status == BookingStatus.CANCELLED
    assert db.get(Booking, pending.id).status == BookingStatus.CANCELLED
    assert all(s.status == SeatStatus.AVAILABLE for s in db.scalars(select(Seat).where(Seat.event_id == event.id)))
    assert any(p.kind == "refund" for p in db.get(Booking, paid.id).payments)
