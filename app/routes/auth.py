from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import check_csrf
from app.services import audit
from app.services.users import UserError, authenticate, normalize_email, register_user
from app.web import enforce_rate_limit, flash, get_current_user, redirect, render, safe_next

router = APIRouter()


def _start_session(request: Request, user: User) -> None:
    # A fresh session on login prevents session-fixation attacks.
    request.session.clear()
    request.session["user_id"] = user.id


@router.get("/register")
def register_form(request: Request, user: User | None = Depends(get_current_user)):
    if user:
        return redirect("/")
    return render(request, "auth/register.html", {"form": {}})


@router.post("/register")
def register(
    request: Request,
    email: str = Form(""),
    full_name: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    _user: User | None = Depends(get_current_user),
):
    check_csrf(request, csrf_token)
    enforce_rate_limit(request, "register", limit=5, window_seconds=3600)
    try:
        user = register_user(db, email, full_name, password)
    except UserError as exc:
        return render(request, "auth/register.html", {"error": str(exc), "form": {"email": email, "full_name": full_name}}, 400)
    _start_session(request, user)
    flash(request, f"Welcome, {user.full_name}! Your account is ready.", "success")
    return redirect("/")


@router.get("/login")
def login_form(request: Request, next: str = "/", user: User | None = Depends(get_current_user)):
    if user:
        return redirect(safe_next(next))
    return render(request, "auth/login.html", {"next": safe_next(next), "form": {}})


@router.post("/login")
def login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    next: str = Form("/"),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
    _user: User | None = Depends(get_current_user),
):
    check_csrf(request, csrf_token)
    # Limit both per IP and per account, to slow down password guessing.
    enforce_rate_limit(request, "login-ip", limit=20, window_seconds=300)
    enforce_rate_limit(request, "login-email", limit=10, window_seconds=300, identity=normalize_email(email))
    user = authenticate(db, email, password)
    if user is None:
        return render(
            request, "auth/login.html",
            {"error": "Wrong email or password.", "next": safe_next(next), "form": {"email": email}}, 400,
        )
    _start_session(request, user)
    audit.record(db, user, "user.login", f"user:{user.id}", request=request)
    db.commit()
    flash(request, f"Welcome back, {user.full_name}.", "success")
    return redirect(safe_next(next))


@router.post("/logout")
def logout(request: Request, csrf_token: str = Form("")):
    check_csrf(request, csrf_token)
    request.session.clear()
    return redirect("/")
