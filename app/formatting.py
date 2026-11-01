"""Display helpers: money and times."""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import get_settings


def rupees(paise: int) -> str:
    return f"₹{paise / 100:,.2f}"


def local_tz() -> ZoneInfo:
    return ZoneInfo(get_settings().display_timezone)


def format_dt(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(local_tz()).strftime("%a %d %b %Y, %I:%M %p")


def parse_local_datetime(value: str) -> datetime:
    """Parse an HTML datetime-local value (in the display timezone) to an aware datetime."""
    naive = datetime.fromisoformat(value)
    return naive.replace(tzinfo=local_tz())
