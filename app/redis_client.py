"""Redis: caching and rate limiting.

Redis is treated as optional for these two features: if it is down,
the cache acts as a miss and rate limiting lets requests through, and
the problem is logged. The site keeps working, slower and less
protected, instead of going down completely. (The job queue does
need Redis; see app/queue.py.)
"""

import json
import logging
import time
from functools import lru_cache
from typing import Any

import redis

from app.config import get_settings

log = logging.getLogger(__name__)


@lru_cache
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2)


def cache_get(key: str) -> Any | None:
    try:
        raw = get_redis().get(key)
    except redis.RedisError as exc:
        log.warning("cache read failed", extra={"fields": {"key": key, "error": str(exc)}})
        return None
    return json.loads(raw) if raw else None


def cache_set(key: str, value: Any, ttl_seconds: int) -> None:
    try:
        get_redis().set(key, json.dumps(value, default=str), ex=ttl_seconds)
    except redis.RedisError as exc:
        log.warning("cache write failed", extra={"fields": {"key": key, "error": str(exc)}})


def cache_delete(*keys: str) -> None:
    try:
        get_redis().delete(*keys)
    except redis.RedisError as exc:
        log.warning("cache delete failed", extra={"fields": {"keys": keys, "error": str(exc)}})


def rate_limit_exceeded(name: str, identity: str, limit: int, window_seconds: int) -> bool:
    """Fixed-window counter: at most `limit` hits per `window_seconds`."""
    window = int(time.time() // window_seconds)
    key = f"rl:{name}:{identity}:{window}"
    try:
        pipe = get_redis().pipeline()
        pipe.incr(key)
        pipe.expire(key, window_seconds)
        count, _ = pipe.execute()
    except redis.RedisError as exc:
        log.warning("rate limiter unavailable, allowing request", extra={"fields": {"error": str(exc)}})
        return False
    return int(count) > limit
