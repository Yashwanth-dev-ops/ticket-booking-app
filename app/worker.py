"""Background worker. Run with: python -m app.worker"""

import logging

from rq import Worker

from app.config import get_settings
from app.logging_config import setup_logging
from app.redis_client import get_redis


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_json)
    logging.getLogger(__name__).info("worker starting", extra={"fields": {"queue": settings.queue_name}})
    Worker([settings.queue_name], connection=get_redis()).work()


if __name__ == "__main__":
    main()
