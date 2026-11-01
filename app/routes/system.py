"""Health checks, metrics and a small read-only JSON API."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Event, EventStatus, utcnow
from app.redis_client import get_redis
from app.services.events import list_published_events

router = APIRouter()


@router.get("/healthz", include_in_schema=False)
def healthz():
    """Liveness: the process is up. Doesn't check dependencies on purpose,
    so a database outage doesn't make the orchestrator restart every app instance."""
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
def readyz(db: Session = Depends(get_db)):
    """Readiness: can this instance serve traffic right now?"""
    checks = {}
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {exc.__class__.__name__}"
    try:
        get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = f"error: {exc.__class__.__name__}"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "unavailable", "checks": checks}, status_code=200 if ok else 503)


@router.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.get("/api/v1/events")
def api_events(q: str = "", city: str = "", page: int = 1, db: Session = Depends(get_db)):
    return list_published_events(db, q, city, page)


@router.get("/api/v1/events/{event_id}")
def api_event(event_id: int, db: Session = Depends(get_db)):
    event = db.get(Event, event_id)
    if event is None or event.status == EventStatus.DRAFT:
        raise HTTPException(404, "Event not found.")
    now = utcnow()
    return {
        "id": event.id,
        "title": event.title,
        "description": event.description,
        "venue": event.venue,
        "city": event.city,
        "starts_at": event.starts_at.isoformat(),
        "status": event.status,
        "seats": [
            {"id": s.id, "label": s.label, "price_paise": s.price_paise, "available": s.is_free(now)}
            for s in event.seats
        ],
    }
