"""File storage for event posters.

Two backends with the same interface:
- local: files on disk, served by the app at /media (development, single server)
- s3:    an S3 bucket, served through short-lived signed URLs (production)

Uploaded files are checked with Pillow, so only real images get in,
whatever their file name claims.
"""

import io
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from PIL import Image, UnidentifiedImageError

from app.config import get_settings

ALLOWED_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
CONTENT_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
MAX_PIXELS = 25_000_000


class InvalidUpload(ValueError):
    pass


class Storage(Protocol):
    def save(self, key: str, data: bytes, content_type: str) -> None: ...
    def url(self, key: str) -> str: ...
    def delete(self, key: str) -> None: ...


class LocalStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise InvalidUpload("invalid storage key")
        return path

    def save(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def url(self, key: str) -> str:
        return f"/media/{key}"

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class S3Storage:
    def __init__(self, bucket: str, region: str) -> None:
        import boto3

        # No keys here on purpose: boto3 picks up credentials from the
        # environment, ~/.aws, or (best) the server's IAM role.
        self.client = boto3.client("s3", region_name=region)
        self.bucket = bucket

    def save(self, key: str, data: bytes, content_type: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def url(self, key: str) -> str:
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=3600
        )

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


@lru_cache
def get_storage() -> Storage:
    settings = get_settings()
    if settings.storage_backend == "s3":
        if not settings.s3_bucket:
            raise RuntimeError("TB_S3_BUCKET must be set when TB_STORAGE_BACKEND=s3")
        return S3Storage(settings.s3_bucket, settings.s3_region)
    return LocalStorage(settings.local_media_dir)


def validate_image(data: bytes) -> str:
    """Return the file extension if `data` is an allowed image, else raise."""
    if not data:
        raise InvalidUpload("The file is empty.")
    if len(data) > get_settings().max_poster_bytes:
        raise InvalidUpload("The image is too large (maximum 5 MB).")
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            width, height = img.size
            img.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise InvalidUpload("That file is not a valid image.") from None
    if fmt not in ALLOWED_FORMATS:
        raise InvalidUpload("Only JPEG, PNG and WebP images are allowed.")
    if width * height > MAX_PIXELS:
        raise InvalidUpload("The image dimensions are too large.")
    return ALLOWED_FORMATS[fmt]


def store_poster(event_id: int, data: bytes) -> str:
    ext = validate_image(data)
    key = f"posters/{event_id}/{uuid.uuid4().hex}.{ext}"
    get_storage().save(key, data, CONTENT_TYPES[ext])
    return key
