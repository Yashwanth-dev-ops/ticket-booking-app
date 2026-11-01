"""Admin commands. Run with: python -m app.cli <command>

  create-admin           create (or promote) an admin account
  release-expired-holds  free seats from unpaid bookings (schedule this every minute)
  seed-demo              fill a development database with demo events and users
"""

import argparse
import getpass
import os
import sys
from datetime import timedelta

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.logging_config import setup_logging
from app.models import Event, EventStatus, Role, User, utcnow
from app.security import hash_password
from app.services.bookings import release_expired_holds
from app.services.events import bump_events_version, parse_seat_layout, replace_seats
from app.services.users import UserError, normalize_email, register_user


def create_admin(args: argparse.Namespace) -> int:
    password = os.environ.get("TB_ADMIN_PASSWORD") or getpass.getpass("Admin password: ")
    with SessionLocal() as db:
        existing = db.scalar(select(User).where(User.email == normalize_email(args.email)))
        if existing:
            existing.role = Role.ADMIN
            existing.password_hash = hash_password(password)
            db.commit()
            print(f"Updated {existing.email}: role=admin, password reset")
            return 0
        try:
            user = register_user(db, args.email, args.name, password, role=Role.ADMIN)
        except UserError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Created admin {user.email}")
    return 0


def release_holds(_args: argparse.Namespace) -> int:
    with SessionLocal() as db:
        total = 0
        while True:
            n = release_expired_holds(db)
            total += n
            if n < 500:
                break
    print(f"Released {total} expired hold(s)")
    return 0


DEMO_EVENTS = [
    ("Arijit Live in Concert", "Gachibowli Stadium", "Hyderabad", 20, "PLATINUM 2 12 4500\nGOLD 5 16 2500\nSILVER 8 20 1200"),
    ("Stand-up Night: Laugh Riot", "Shilpakala Vedika", "Hyderabad", 9, "FRONT 3 10 999\nBACK 6 12 599"),
    ("Tech Summit 2027: Cloud & AI", "Bangalore International Exhibition Centre", "Bengaluru", 45, "VIP 2 10 7999\nREGULAR 10 20 2999"),
    ("Vizag Beach Music Festival", "RK Beach Grounds", "Visakhapatnam", 30, "FANPIT 4 20 1999\nGENERAL 10 25 699"),
]


def seed_demo(_args: argparse.Namespace) -> int:
    if get_settings().is_production:
        print("Refusing to seed demo data in production.", file=sys.stderr)
        return 1
    password = "demo-password-123"
    with SessionLocal() as db:
        accounts = {}
        for email, name, role in [
            ("admin@demo.local", "Demo Admin", Role.ADMIN),
            ("organizer@demo.local", "Demo Organizer", Role.ORGANIZER),
            ("customer@demo.local", "Demo Customer", Role.CUSTOMER),
        ]:
            user = db.scalar(select(User).where(User.email == email))
            if user is None:
                user = User(email=email, full_name=name, password_hash=hash_password(password), role=role)
                db.add(user)
                db.flush()
            accounts[role] = user
        for title, venue, city, days, layout in DEMO_EVENTS:
            if db.scalar(select(Event.id).where(Event.title == title)):
                continue
            event = Event(
                organizer_id=accounts[Role.ORGANIZER].id, title=title, venue=venue, city=city,
                description=f"{title} at {venue}, {city}. This is demo data.",
                starts_at=(utcnow() + timedelta(days=days)).replace(hour=13, minute=30, second=0, microsecond=0),
                status=EventStatus.DRAFT,
            )
            db.add(event)
            db.flush()
            replace_seats(db, event, parse_seat_layout(layout))
            event.status = EventStatus.PUBLISHED
        db.commit()
    bump_events_version()
    print("Demo data ready. Log in with any of these (password: demo-password-123):")
    print("  admin@demo.local, organizer@demo.local, customer@demo.local")
    return 0


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    setup_logging(settings.log_level, json_logs=False)
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create-admin", help="create or promote an admin account")
    p.add_argument("--email", required=True)
    p.add_argument("--name", default="Administrator")
    p.set_defaults(func=create_admin)
    sub.add_parser("release-expired-holds", help="free seats from unpaid, expired holds").set_defaults(func=release_holds)
    sub.add_parser("seed-demo", help="create demo users and events (not in production)").set_defaults(func=seed_demo)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
