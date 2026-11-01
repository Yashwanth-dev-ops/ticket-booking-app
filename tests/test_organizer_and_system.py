import io
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy import select

from app.formatting import local_tz
from app.models import Event, EventStatus, Role, utcnow
from app.payments import calculate_charges
from app.services.bookings import hold_seats, pay_for_booking
from app.services.events import EventError, parse_seat_layout
from tests.conftest import csrf_from, login, make_event, make_user


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), (240, 162, 2)).save(buf, format="PNG")
    return buf.getvalue()


def test_organizer_creates_and_publishes_event(client, db):
    make_user(db, "org@example.com", Role.ORGANIZER)
    login(client, "org@example.com")
    token = csrf_from(client, "/organizer/events/new")
    when = (utcnow() + timedelta(days=5)).astimezone(local_tz()).strftime("%Y-%m-%dT%H:%M")
    r = client.post("/organizer/events/new", data={
        "title": "Jazz Night", "venue": "Blue Room", "city": "hyderabad", "starts_at": when,
        "description": "Live jazz", "csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    event = db.scalar(select(Event).where(Event.title == "Jazz Night"))
    assert event.status == EventStatus.DRAFT and event.city == "Hyderabad"

    # Publishing without seats is refused.
    client.post(f"/organizer/events/{event.id}/publish", data={"csrf_token": token})
    db.refresh(event)
    assert event.status == EventStatus.DRAFT

    page = client.post(f"/organizer/events/{event.id}/seats", data={"layout": "GOLD 2 5 999", "csrf_token": token}).text
    assert "10 seats" in page

    r = client.post(f"/organizer/events/{event.id}/poster", data={"csrf_token": token},
                    files={"poster": ("evil.png", b"<?php echo 1; ?>", "image/png")})
    assert "not a valid image" in r.text
    r = client.post(f"/organizer/events/{event.id}/poster", data={"csrf_token": token},
                    files={"poster": ("poster.png", _png(), "image/png")})
    assert "Poster uploaded" in r.text
    db.refresh(event)
    assert client.get(f"/media/{event.poster_key}").status_code == 200

    client.post(f"/organizer/events/{event.id}/publish", data={"csrf_token": token})
    db.refresh(event)
    assert event.status == EventStatus.PUBLISHED
    assert "Jazz Night" in client.get("/").text


def test_sales_report_and_csv(client, db):
    organizer = make_user(db, "org@example.com", Role.ORGANIZER)
    customer = make_user(db, "cust@example.com")
    event = make_event(db, organizer)
    seat_id = event.seats[0].id
    booking = pay_for_booking(db, customer, hold_seats(db, customer, event.id, [seat_id]).public_id, "upi", "success")
    login(client, organizer.email)
    assert booking.ticket_code in client.get(f"/organizer/events/{event.id}/sales").text
    csv_text = client.get(f"/organizer/events/{event.id}/sales.csv").text
    assert csv_text.startswith("booking,invoice") and booking.invoice_number in csv_text


def test_organizer_cannot_manage_others_events(client, db):
    owner = make_user(db, "owner@example.com", Role.ORGANIZER)
    make_user(db, "org2@example.com", Role.ORGANIZER)
    event = make_event(db, owner)
    login(client, "org2@example.com")
    assert client.get(f"/organizer/events/{event.id}").status_code == 404


def test_draft_events_are_hidden(client, db):
    organizer = make_user(db, "org@example.com", Role.ORGANIZER)
    event = make_event(db, organizer, publish=False)
    assert client.get(f"/events/{event.id}").status_code == 404
    assert client.get(f"/api/v1/events/{event.id}").status_code == 404


def test_seat_layout_parsing():
    specs = parse_seat_layout("gold 2 10 1500\nSILVER, 3, 5, 99.50")
    assert specs[0].section == "GOLD" and specs[0].price_paise == 150000
    assert specs[1].price_paise == 9950
    for bad in ["", "GOLD 2 10", "GOLD 0 10 100", "GOLD 2 51 100", "GOLD 2 10 -1", "A 1 1 1\nA 1 1 1", "G@LD 1 1 1"]:
        with pytest.raises(EventError):
            parse_seat_layout(bad)


def test_charges_calculation():
    fee, tax, total = calculate_charges(100_000)  # ₹1000 of tickets
    assert (fee, tax, total) == (4000, 720, 104_720)


def test_health_readiness_metrics_and_api(client, db):
    organizer = make_user(db, "org@example.com", Role.ORGANIZER)
    event = make_event(db, organizer)
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz").json()
    assert ready["status"] == "ok" and ready["checks"] == {"database": "ok", "redis": "ok"}
    data = client.get("/api/v1/events").json()
    assert data["events"][0]["title"] == "Test Concert" and data["events"][0]["seats_left"] == 5
    detail = client.get(f"/api/v1/events/{event.id}").json()
    assert len(detail["seats"]) == 5
    metrics = client.get("/metrics").text
    assert "http_requests_total" in metrics and "seat_holds_total" in metrics


def test_security_headers_and_request_id(client):
    r = client.get("/", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_not_found_page(client):
    r = client.get("/events/99999")
    assert r.status_code == 404 and "Page not found" in r.text
    assert client.get("/api/v1/events/99999").json() == {"detail": "Event not found."}
