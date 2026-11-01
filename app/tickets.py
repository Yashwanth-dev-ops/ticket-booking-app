"""Ticket QR codes and receipt text."""

import io

import qrcode

from app.config import get_settings
from app.formatting import format_dt, rupees
from app.models import Booking


def ticket_qr_png(ticket_code: str) -> bytes:
    """QR code that encodes the ticket code, scanned at the venue."""
    img = qrcode.make(ticket_code, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def receipt_text(booking: Booking) -> str:
    settings = get_settings()
    lines = [
        f"{settings.company_name}",
        f"GSTIN: {settings.company_gstin}",
        "",
        f"Invoice: {booking.invoice_number}",
        f"Booking: {booking.public_id}",
        f"Ticket code: {booking.ticket_code}",
        f"Customer: {booking.user.full_name} <{booking.user.email}>",
        "",
        f"Event: {booking.event.title}",
        f"When:  {format_dt(booking.event.starts_at)}",
        f"Where: {booking.event.venue}, {booking.event.city}",
        "",
        "Seats:",
    ]
    for item in booking.items:
        lines.append(f"  {item.seat_label:<20} {rupees(item.price_paise):>12}")
    lines += [
        "",
        f"  {'Tickets':<20} {rupees(booking.subtotal_paise):>12}",
        f"  {'Convenience fee':<20} {rupees(booking.fee_paise):>12}",
        f"  {'GST on fee':<20} {rupees(booking.tax_paise):>12}",
        f"  {'Total paid':<20} {rupees(booking.total_paise):>12}",
        "",
        "DEMO ONLY: no real money was charged.",
        f"View your ticket: {settings.base_url}/bookings/{booking.public_id}",
    ]
    return "\n".join(lines)
