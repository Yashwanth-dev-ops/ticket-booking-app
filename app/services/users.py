"""Registering and authenticating users."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Role, User
from app.security import DUMMY_HASH, MIN_PASSWORD_LENGTH, hash_password, needs_rehash, verify_password

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserError(Exception):
    pass


def normalize_email(email: str) -> str:
    return email.strip().lower()


def register_user(db: Session, email: str, full_name: str, password: str, role: Role = Role.CUSTOMER) -> User:
    email = normalize_email(email)
    full_name = full_name.strip()
    if not EMAIL_RE.match(email) or len(email) > 255:
        raise UserError("Please enter a valid email address.")
    if not full_name or len(full_name) > 120:
        raise UserError("Please enter your name (up to 120 characters).")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise UserError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if db.scalar(select(User.id).where(User.email == email)):
        raise UserError("An account with this email already exists.")
    user = User(email=email, full_name=full_name, password_hash=hash_password(password), role=role)
    db.add(user)
    db.commit()
    return user


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None:
        verify_password(DUMMY_HASH, password)  # same timing as a real check
        return None
    if not verify_password(user.password_hash, password) or not user.is_active:
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        db.commit()
    return user
