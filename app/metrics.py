"""Prometheus metrics, exposed at /metrics.

Note: these counters live in the memory of one process. If you run
several uvicorn workers, each has its own numbers; Prometheus
"multiprocess mode" is needed then. That's a deliberate learning point
for the observability month.
"""

from prometheus_client import Counter, Histogram

HTTP_REQUESTS = Counter(
    "http_requests_total", "HTTP requests handled", ["method", "route", "status"]
)
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds",
    "Time spent handling HTTP requests",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
SEAT_HOLDS = Counter("seat_holds_total", "Seat hold attempts", ["result"])
BOOKINGS_CONFIRMED = Counter("bookings_confirmed_total", "Bookings paid and confirmed")
PAYMENTS = Counter("payments_total", "Payment attempts", ["result"])
JOBS = Counter("background_jobs_total", "Background jobs finished", ["job", "result"])
