from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import AuditLog, Booking, BookingStatus, Event, EventStatus, Payment, Role, User
from app.security import check_csrf
from app.services import audit
from app.web import flash, redirect, render, require_roles

router = APIRouter(prefix="/admin")
admin_only = require_roles(Role.ADMIN)


@router.get("")
def overview(request: Request, db: Session = Depends(get_db), user: User = Depends(admin_only)):
    def count(model, *where):
        return db.scalar(select(func.count()).select_from(model).where(*where)) or 0

    charged = db.scalar(select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(
        Payment.kind == "charge", Payment.status == "succeeded")) or 0
    refunded = db.scalar(select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(
        Payment.kind == "refund", Payment.status == "refunded")) or 0
    stats = {
        "users": count(User),
        "organizers": count(User, User.role == Role.ORGANIZER),
        "events_live": count(Event, Event.status == EventStatus.PUBLISHED),
        "events_draft": count(Event, Event.status == EventStatus.DRAFT),
        "bookings_confirmed": count(Booking, Booking.status == BookingStatus.CONFIRMED),
        "bookings_pending": count(Booking, Booking.status == BookingStatus.PENDING),
        "payments_failed": count(Payment, Payment.status == "failed"),
        "gross_paise": charged,
        "refunded_paise": refunded,
        "net_paise": charged - refunded,
    }
    recent = db.scalars(select(Booking).order_by(Booking.created_at.desc()).limit(15)).all()
    return render(request, "admin/overview.html", {"stats": stats, "recent": recent})


@router.get("/users")
def users(request: Request, q: str = "", db: Session = Depends(get_db), user: User = Depends(admin_only)):
    query = select(User).order_by(User.created_at.desc()).limit(200)
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(User.email.ilike(like), User.full_name.ilike(like)))
    return render(request, "admin/users.html", {"users": db.scalars(query).all(), "q": q, "roles": list(Role)})


@router.post("/users/{user_id}/role")
def change_role(request: Request, user_id: int, role: str = Form(""), csrf_token: str = Form(""),
                db: Session = Depends(get_db), user: User = Depends(admin_only)):
    check_csrf(request, csrf_token)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found.")
    if role not in {r.value for r in Role}:
        raise HTTPException(400, "Unknown role.")
    if target.id == user.id:
        flash(request, "You can't change your own role.", "error")
        return redirect("/admin/users")
    old = target.role
    target.role = role
    audit.record(db, user, "user.role", f"user:{target.id}", f"{target.email}: {old} -> {role}", request)
    db.commit()
    flash(request, f"{target.email} is now {role}.", "success")
    return redirect("/admin/users")


@router.post("/users/{user_id}/active")
def toggle_active(request: Request, user_id: int, csrf_token: str = Form(""),
                  db: Session = Depends(get_db), user: User = Depends(admin_only)):
    check_csrf(request, csrf_token)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found.")
    if target.id == user.id:
        flash(request, "You can't deactivate yourself.", "error")
        return redirect("/admin/users")
    target.is_active = not target.is_active
    audit.record(db, user, "user.active", f"user:{target.id}", f"{target.email}: active={target.is_active}", request)
    db.commit()
    flash(request, f"{target.email} {'activated' if target.is_active else 'deactivated'}.", "success")
    return redirect("/admin/users")


@router.get("/bookings")
def bookings(request: Request, q: str = "", db: Session = Depends(get_db), user: User = Depends(admin_only)):
    query = select(Booking).join(User, Booking.user_id == User.id).order_by(Booking.created_at.desc()).limit(200)
    if q.strip():
        term = q.strip()
        query = query.where(or_(
            Booking.public_id == term.lower(),
            Booking.ticket_code == term.upper(),
            Booking.invoice_number == term.upper(),
            User.email.ilike(f"%{term}%"),
        ))
    return render(request, "admin/bookings.html", {"bookings": db.scalars(query).all(), "q": q})


@router.get("/audit")
def audit_log(request: Request, action: str = "", db: Session = Depends(get_db), user: User = Depends(admin_only)):
    query = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(300)
    if action.strip():
        query = query.where(AuditLog.action == action.strip())
    actions = db.scalars(select(AuditLog.action).distinct().order_by(AuditLog.action)).all()
    return render(request, "admin/audit.html", {"entries": db.scalars(query).all(), "action": action, "actions": actions})
