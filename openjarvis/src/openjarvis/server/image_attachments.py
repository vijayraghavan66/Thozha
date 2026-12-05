"""Bounded image preparation for conversation model input.

The existing isolated document worker decodes pixels and re-encodes them
without metadata. Only upload bytes are accepted; URLs and host paths are not
model image inputs. This module never contacts a provider.
"""

from __future__ import annotations

import base64
import binascii
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from openjarvis.security.private_files import write_private_bytes
from openjarvis.server.document_extraction import (
    MAX_INPUT_BYTES,
    AttachmentProcessingError,
    _private_document_directory,
    _run_bounded,
)

MAX_MODEL_IMAGE_BYTES = 2 * 1024 * 1024
MAX_MODEL_IMAGES = 5
MAX_MODEL_IMAGE_CONTEXT_BYTES = 10 * 1024 * 1024
MAX_MODEL_IMAGE_EDGE = 1600
IMAGE_PREPARATION_SECONDS = 15


@dataclass(frozen=True)
class PreparedImage:
    data: bytes = field(repr=False)
    media_type: str
    width: int
    height: int


class ImageContextError(RuntimeError):
    """Stable conversation error without image bytes or decoder diagnostics."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def decode_model_image(encoded: str) -> tuple[bytes, str]:
    """Validate bounded base64 and dimensions without URLs, paths, or decoding pixels.

    Web pixels have already been fully decoded in the isolated normalizer.
    This second boundary prevents oversized or non-image SDK inputs.
    """
    if not isinstance(encoded, str) or not 1 <= len(encoded) <= 4 * (
        (MAX_MODEL_IMAGE_BYTES + 2) // 3
    ):
        raise ValueError("image_input_invalid")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("image_input_invalid") from None
    if not data or len(data) > MAX_MODEL_IMAGE_BYTES:
        raise ValueError("image_input_invalid")
    width = height = 0
    if (
        len(data) >= 33
        and data.startswith(b"\x89PNG\r\n\x1a\n")
        and data[12:16] == b"IHDR"
    ):
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        media_type = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        media_type = "image/jpeg"
        position = 2
        while position + 4 <= len(data):
            if data[position] != 0xFF:
                break
            while position < len(data) and data[position] == 0xFF:
                position += 1
            if position >= len(data):
                break
            marker = data[position]
            position += 1
            if marker in {0xD8, 0xD9, 0xDA, 0x00}:
                break
            length = int.from_bytes(data[position : position + 2], "big")
            if length < 2 or position + length > len(data):
                break
            if (
                marker
                in {
                    0xC0,
                    0xC1,
                    0xC2,
                    0xC3,
                    0xC5,
                    0xC6,
                    0xC7,
                    0xC9,
                    0xCA,
                    0xCB,
                    0xCD,
                    0xCE,
                    0xCF,
                }
                and length >= 8
            ):
                height = int.from_bytes(data[position + 3 : position + 5], "big")
                width = int.from_bytes(data[position + 5 : position + 7], "big")
                break
            position += length
    else:
        raise ValueError("image_input_invalid")
    if (
        not 1 <= width <= MAX_MODEL_IMAGE_EDGE
        or not 1 <= height <= MAX_MODEL_IMAGE_EDGE
    ):
        raise ValueError("image_input_invalid")
    return data, media_type


def prepare_model_image(data: bytes, media_type: str) -> PreparedImage:
    """Decode one PNG/JPEG in a bounded direct child and strip its metadata."""
    if media_type not in {"image/png", "image/jpeg"}:
        raise AttachmentProcessingError("unsupported_media_type")
    if not isinstance(data, bytes) or not 1 <= len(data) <= MAX_INPUT_BYTES:
        raise AttachmentProcessingError("document_limit_exceeded")
    with _private_document_directory("thozha-image-") as directory:
        source = directory / "input"
        write_private_bytes(source, data)
        code, payload = _run_bounded(
            [
                sys.executable,
                "-I",
                str(Path(__file__).with_name("thozha_document_prepare.py")),
                str(source),
                media_type,
                "model_image",
            ],
            directory=directory,
            deadline=time.monotonic() + IMAGE_PREPARATION_SECONDS,
            max_bytes=3 * 1024 * 1024,
        )
    try:
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise ValueError
        if code:
            error = result.get("error")
            if error not in {
                "ocr_runtime_unavailable",
                "document_limit_exceeded",
                "document_decode_failed",
                "image_animation_unsupported",
            }:
                error = "document_decode_failed"
            raise AttachmentProcessingError(error)
        image = base64.b64decode(result["image"], validate=True)
        width, height = result["width"], result["height"]
        kind = result["media_type"]
        if (
            not 1 <= len(image) <= MAX_MODEL_IMAGE_BYTES
            or type(width) is not int
            or type(height) is not int
            or not 1 <= width <= MAX_MODEL_IMAGE_EDGE
            or not 1 <= height <= MAX_MODEL_IMAGE_EDGE
            or kind not in {"image/png", "image/jpeg"}
            or not image.startswith(
                b"\x89PNG\r\n\x1a\n" if kind == "image/png" else b"\xff\xd8\xff"
            )
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError, binascii.Error) as exc:
        raise AttachmentProcessingError("document_decode_failed") from exc
    return PreparedImage(image, kind, width, height)
