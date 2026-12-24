"""Images stored under a name derived from their own hash."""

import hashlib

from app import db

MAX_BYTES = 5 * 1024 * 1024
# Embeddable in documents, validated by content-type *and* magic bytes.
_SIGNATURES = {
    "image/png": (b"\x89PNG\r\n\x1a\n", ".png"),
    "image/jpeg": (b"\xff\xd8\xff", ".jpg"),
    "image/gif": (b"GIF8", ".gif"),
}


def image_extension(content_type: str | None, data: bytes) -> str | None:
    """The extension when content-type and magic bytes agree, otherwise None."""
    signature = _SIGNATURES.get(content_type or "")
    if signature is not None and data.startswith(signature[0]):
        return signature[1]
    if content_type == "image/webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def is_stored_image(name: str, data: bytes) -> bool:
    """Whether `data` is exactly the image this server would keep under `name`."""
    if len(data) > MAX_BYTES:
        return False
    for content_type in [*_SIGNATURES, "image/webp"]:
        extension = image_extension(content_type, data)
        if extension:
            return name == hashlib.sha256(data).hexdigest()[:32] + extension
    return False


def store(name: str, data: bytes) -> None:
    folder = db.data_dir() / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if not path.exists():
        path.write_bytes(data)
