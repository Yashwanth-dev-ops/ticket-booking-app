"""Background job queue (RQ on Redis).

Slow or unreliable work (sending email, refunding a whole cancelled
event) does not happen inside the web request. The web app puts a job
on the queue and answers the user immediately; a separate worker
process (`python -m app.worker`) picks the job up and runs it, with
retries if it fails.
"""

import logging

from rq import Queue, Retry

from app.config import get_settings
from app.redis_client import get_redis

log = logging.getLogger(__name__)


def get_queue() -> Queue:
    settings = get_settings()
    return Queue(settings.queue_name, connection=get_redis(), is_async=not settings.queue_sync)


def enqueue(func, *args) -> None:
    get_queue().enqueue(func, *args, retry=Retry(max=3, interval=[10, 30, 60]))
    log.info("job queued", extra={"fields": {"job": func.__name__, "args": args}})
