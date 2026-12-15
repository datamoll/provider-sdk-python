"""Dispute screenshots: built from a file's bytes and checked before a request.

Datamoll takes up to 3 pictures per dispute, PNG, JPEG or WebP, at most 2 MiB
each, as standard base64. The type is read from the file itself, as Datamoll
does; the pixel size (each side at most 10000 px) is left to Datamoll.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping, Sequence
from typing import Any

from .models import DisputeEvidence

MAX_EVIDENCE = 3
MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp")


def image_type(data: bytes) -> str | None:
    """The picture's type from its first bytes, or None for anything else."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def dispute_evidence(data: bytes | bytearray | memoryview) -> DisputeEvidence:
    """One screenshot for `evidence`, from the picture file's bytes.

    Raises ValueError when the file is empty, larger than 2 MiB, or not a
    PNG, JPEG or WebP picture.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ValueError("dispute_evidence() takes the picture file's bytes.")
    raw = bytes(data)
    _check_picture(raw, None)
    kind = image_type(raw)
    assert kind is not None
    return {"content_type": kind, "data": base64.b64encode(raw).decode("ascii")}


def check_evidence(value: Any) -> list[DisputeEvidence] | None:
    """`evidence` as given, refused with ValueError before any request."""
    if value is None:
        return None
    if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
        value, Sequence
    ):
        raise ValueError(
            "evidence must be a list of screenshots; build each with dispute_evidence()."
        )
    if len(value) > MAX_EVIDENCE:
        raise ValueError(f"evidence takes at most {MAX_EVIDENCE} screenshots.")

    checked: list[DisputeEvidence] = []
    for position, item in enumerate(value, start=1):
        if not isinstance(item, Mapping) or set(item) != {"content_type", "data"}:
            raise ValueError(
                f"evidence[{position}] must hold exactly content_type and data; "
                "build it with dispute_evidence()."
            )
        content_type = item["content_type"]
        data = item["data"]
        # Informational for Datamoll, which reads the type from the file.
        if not isinstance(content_type, str) or not 6 <= len(content_type) <= 32:
            raise ValueError(
                f"evidence[{position}].content_type must be a picture type such as "
                "image/png (6 to 32 characters)."
            )
        if not isinstance(data, str) or not data.isascii():
            raise ValueError(f"evidence[{position}].data must be base64 text.")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(
                f"evidence[{position}].data must be standard base64, without a "
                "data: prefix or line breaks."
            ) from None
        _check_picture(raw, position)
        checked.append({"content_type": content_type, "data": data})

    return checked


def _check_picture(raw: bytes, position: int | None) -> None:
    name = "Screenshot" if position is None else f"evidence[{position}]"
    if not raw:
        raise ValueError(f"{name} is empty.")
    if len(raw) > MAX_EVIDENCE_BYTES:
        raise ValueError(f"{name} is larger than 2 MiB.")
    if image_type(raw) is None:
        raise ValueError(f"{name} is not a PNG, JPEG or WebP picture.")
