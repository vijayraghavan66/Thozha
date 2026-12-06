"""Isolated portable parser used only by document_extraction.py.

This helper never spawns a child or evaluates document actions. It extracts
embedded PDF text or writes bounded, normalized page images for the parent's
separately supervised Tesseract process.
"""

from __future__ import annotations

import base64
import errno
import io
import json
import math
import os
import sys
import warnings
from contextlib import closing
from pathlib import Path

MAX_PAGES = 10
MAX_PIXELS = 25_000_000
MAX_TEXT_BYTES = 100_000
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_PREPARED_BYTES = 64 * 1024 * 1024


class PreparationError(Exception):
    pass


def _image_modules():
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise PreparationError("ocr_runtime_unavailable") from exc
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    return Image, ImageOps


def _save_image(image, directory: Path, index: int) -> dict[str, str]:
    if image.width < 1 or image.height < 1 or image.width * image.height > MAX_PIXELS:
        raise PreparationError("document_limit_exceeded")
    path = directory / f"page-{index:04d}.png"
    Image, _ = _image_modules()
    with image.convert("RGBA") as rgba, Image.new("RGB", image.size, "white") as rgb:
        with rgba.getchannel("A") as alpha:
            rgb.paste(rgba, mask=alpha)
        rgb.save(path, format="PNG")
    os.chmod(path, 0o600)
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise PreparationError("document_limit_exceeded")
    if (
        sum(item.stat().st_size for item in directory.glob("page-*.png"))
        > MAX_PREPARED_BYTES
    ):
        raise PreparationError("document_limit_exceeded")
    return {"image": path.name}


def _prepare_image(path: Path, media_type: str) -> list[dict[str, str]]:
    Image, ImageOps = _image_modules()
    expected_format = {"image/png": "PNG", "image/jpeg": "JPEG"}[media_type]
    try:
        with Image.open(path) as image:
            if image.format != expected_format:
                raise PreparationError("document_decode_failed")
            if (
                image.width > 10_000
                or image.height > 10_000
                or image.width * image.height > MAX_PIXELS
            ):
                raise PreparationError("document_limit_exceeded")
            with ImageOps.exif_transpose(image) as oriented:
                return [_save_image(oriented, path.parent, 1)]
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise PreparationError("document_limit_exceeded") from exc


def _prepare_model_image(path: Path, media_type: str) -> dict:
    Image, ImageOps = _image_modules()
    expected = {"image/png": "PNG", "image/jpeg": "JPEG"}.get(media_type)
    if expected is None:
        raise PreparationError("unsupported_media_type")
    try:
        with Image.open(path) as image:
            if image.format != expected:
                raise PreparationError("document_decode_failed")
            if (
                image.width > 10_000
                or image.height > 10_000
                or image.width * image.height > MAX_PIXELS
                or image.width < 1
                or image.height < 1
            ):
                raise PreparationError("document_limit_exceeded")
            if getattr(image, "n_frames", 1) != 1:
                raise PreparationError("image_animation_unsupported")
            image.load()
            with ImageOps.exif_transpose(image) as oriented:
                oriented.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                with (
                    oriented.convert("RGBA") as rgba,
                    Image.new("RGB", oriented.size, "white") as clean,
                ):
                    with rgba.getchannel("A") as alpha:
                        clean.paste(rgba, mask=alpha)
                    # A fresh pixel canvas carries no EXIF, GPS, ICC, comments,
                    # embedded text, thumbnails, or source-file actions.
                    for format_name, quality in (
                        ("PNG", None),
                        ("JPEG", 85),
                        ("JPEG", 65),
                    ):
                        output = io.BytesIO()
                        options = {} if quality is None else {"quality": quality}
                        clean.save(output, format=format_name, **options)
                        encoded = output.getvalue()
                        if len(encoded) <= 2 * 1024 * 1024:
                            return {
                                "image": base64.b64encode(encoded).decode("ascii"),
                                "media_type": "image/png"
                                if format_name == "PNG"
                                else "image/jpeg",
                                "width": clean.width,
                                "height": clean.height,
                            }
                    raise PreparationError("document_limit_exceeded")
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise PreparationError("document_limit_exceeded") from exc


def _prepare_pdf(path: Path) -> list[dict[str, str]]:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise PreparationError("ocr_runtime_unavailable") from exc
    pages: list[dict[str, str]] = []
    text_bytes = 0
    # No form environment is initialized: PDF actions/JavaScript are not run.
    with pdfium.PdfDocument(path) as document:
        if not 1 <= len(document) <= MAX_PAGES:
            raise PreparationError("document_limit_exceeded")
        for index in range(len(document)):
            with closing(document[index]) as page:
                with closing(page.get_textpage()) as text_page:
                    count = text_page.count_chars()
                    if count > MAX_TEXT_BYTES:
                        raise PreparationError("document_limit_exceeded")
                    text = (
                        text_page.get_text_range(index=0, count=count).strip()
                        if count
                        else ""
                    )
                if text:
                    text_bytes += len(text.encode("utf-8")) + 2
                    if text_bytes > MAX_TEXT_BYTES:
                        raise PreparationError("document_limit_exceeded")
                    pages.append({"text": text})
                    continue
                _image_modules()
                width, height = page.get_size()
                if not all(
                    math.isfinite(value) and value > 0 for value in (width, height)
                ):
                    raise PreparationError("document_decode_failed")
                scale = min(2.0, 5000 / max(width, height))
                if math.ceil(width * scale) * math.ceil(height * scale) > MAX_PIXELS:
                    raise PreparationError("document_limit_exceeded")
                bitmap = page.render(scale=scale, may_draw_forms=False)
                try:
                    with bitmap.to_pil() as image:
                        pages.append(_save_image(image, path.parent, index + 1))
                finally:
                    bitmap.close()
    return pages


def main() -> None:
    # Resource limits are an extra Unix guard; byte/pixel/page/deadline limits
    # also apply on Windows, where the resource module is unavailable.
    if sys.platform != "win32":
        try:
            import resource

            resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
            resource.setrlimit(
                resource.RLIMIT_FSIZE, (MAX_PREPARED_BYTES, MAX_PREPARED_BYTES)
            )
        except (ImportError, OSError, ValueError):
            pass
    try:
        if len(sys.argv) not in {3, 4}:
            raise PreparationError("unsupported_media_type")
        path, media_type = Path(sys.argv[1]), sys.argv[2]
        if len(sys.argv) == 4:
            if sys.argv[3] != "model_image":
                raise PreparationError("unsupported_media_type")
            output = _prepare_model_image(path, media_type)
        elif media_type == "application/pdf":
            pages = _prepare_pdf(path)
            output = {"pages": pages}
        elif media_type in {"image/png", "image/jpeg"}:
            pages = _prepare_image(path, media_type)
            output = {"pages": pages}
        else:
            raise PreparationError("unsupported_media_type")
        status = 0
    except PreparationError as exc:
        output, status = {"error": str(exc)}, 1
    except MemoryError:
        output, status = {"error": "document_limit_exceeded"}, 1
    except OSError as exc:
        code = (
            "document_limit_exceeded"
            if exc.errno == errno.EFBIG
            else "document_decode_failed"
        )
        output, status = {"error": code}, 1
    except Exception:
        output, status = {"error": "document_decode_failed"}, 1
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8"))
    raise SystemExit(status)


if __name__ == "__main__":
    main()
