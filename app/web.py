"""Shared web helpers: templates, flash messages, login checks."""

from pathlib import Path

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.formatting import format_dt, rupees
from app.models import Role, User
from app.redis_client import rate_limit_exceeded
from app.security import csrf_token
from app.storage import get_storage

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["rupees"] = rupees
templates.env.filters["dt"] = format_dt


def poster_url(key: str | None) -> str | None:
    return get_storage().url(key) if key else None


templates.env.globals["poster_url"] = poster_url


class LoginRequired(Exception):
    def __init__(self, next_url: str) -> None:
        self.next_url = next_url


def flash(request: Request, message: str, kind: str = "info") -> None:
    messages = list(request.session.get("flash", []))
    messages.append({"kind": kind, "message": message})
    request.session["flash"] = messages


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = dict(context or {})
    ctx.setdefault("user", getattr(request.state, "user", None))
    ctx["csrf_token"] = csrf_token(request)
    ctx["flashes"] = request.session.pop("flash", [])
    ctx["settings"] = get_settings()
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    # 303 makes the browser follow with a GET after a form POST.
    return RedirectResponse(url, status_code=303)


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    if user is not None and not user.is_active:
        request.session.clear()
        user = None
    request.state.user = user
    return user


def require_user(request: Request, user: User | None = Depends(get_current_user)) -> User:
    if user is None:
        next_url = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise LoginRequired(next_url)
    return user


def require_roles(*roles: Role):
    def dependency(user: User = Depends(require_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail="You don't have permission to view this page.")
        return user

    return dependency


def safe_next(url: str | None) -> str:
    """Only allow redirects to our own site (prevents open-redirect attacks)."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return "/"


def client_identity(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def enforce_rate_limit(request: Request, name: str, limit: int, window_seconds: int, identity: str | None = None) -> None:
    if rate_limit_exceeded(name, identity or client_identity(request), limit, window_seconds):
        raise HTTPException(status_code=429, detail="Too many attempts. Please wait a minute and try again.")
