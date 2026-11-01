"""The web application. Run with: uvicorn app.main:app"""

import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import metrics
from app.config import get_settings
from app.logging_config import request_id_var, setup_logging
from app.routes import admin, auth, bookings, organizer, public, system
from app.web import LoginRequired, redirect, render

settings = get_settings()
setup_logging(settings.log_level, settings.log_json)
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("app starting", extra={"fields": {"env": settings.env}})
    yield
    log.info("app stopping")


app = FastAPI(
    title="TicketBox",
    description="Event ticket booking platform (demo money only)",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="tb_session",
    max_age=7 * 24 * 3600,
    same_site="lax",
    https_only=settings.session_cookie_secure,
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Request id, access log, metrics and security headers for every request."""
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    token = request_id_var.set(request_id)
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
    finally:
        duration = time.perf_counter() - start
        route = request.scope.get("route")
        route_path = getattr(route, "path", "unmatched")
        if route_path not in ("/metrics", "/healthz", "/static", "/media"):
            metrics.HTTP_REQUESTS.labels(request.method, route_path, str(status)).inc()
            metrics.HTTP_LATENCY.labels(request.method, route_path).observe(duration)
            log.info(
                "request",
                extra={"fields": {
                    "method": request.method,
                    "path": request.url.path,
                    "status": status,
                    "duration_ms": round(duration * 1000, 1),
                    "client": request.client.host if request.client else None,
                }},
            )
        request_id_var.reset(token)

    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: https:; style-src 'self'; script-src 'self'; "
        "frame-ancestors 'none'; form-action 'self'"
    )
    if settings.session_cookie_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", "")


@app.exception_handler(LoginRequired)
async def login_required_handler(request: Request, exc: LoginRequired):
    if _wants_json(request):
        return JSONResponse({"detail": "Login required."}, status_code=401)
    from urllib.parse import quote

    return redirect(f"/login?next={quote(exc.next_url)}")


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    if _wants_json(request):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))
    return render(request, "error.html", {"status": exc.status_code, "detail": exc.detail}, exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    if _wants_json(request):
        return JSONResponse({"detail": exc.errors()}, status_code=422)
    return render(request, "error.html", {"status": 400, "detail": "Some of the submitted data was invalid."}, 400)


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    log.exception("unhandled error", extra={"fields": {"path": request.url.path}})
    if _wants_json(request):
        return JSONResponse({"detail": "Internal server error.", "request_id": request_id_var.get()}, status_code=500)
    return render(request, "error.html", {
        "status": 500,
        "detail": f"Something went wrong on our side. Reference: {request_id_var.get()}",
    }, 500)


static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static_dir), name="static")
if settings.storage_backend == "local":
    media_dir = Path(settings.local_media_dir)
    media_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=media_dir), name="media")

app.include_router(system.router)
app.include_router(public.router)
app.include_router(auth.router)
app.include_router(bookings.router)
app.include_router(organizer.router)
app.include_router(admin.router)

__all__ = ["app", "HTTPException"]
