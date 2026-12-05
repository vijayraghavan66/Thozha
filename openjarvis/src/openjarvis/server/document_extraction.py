"""Bounded local attachment text extraction for macOS, Linux and Windows.

Documents are data: no shell, document JavaScript, macros, or external links are
executed. Portable parsing and OCR run in separate, time-limited processes, with
an allowlisted environment and no inherited provider credentials.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from openjarvis.security.private_files import (
    ensure_private_directory,
    write_private_bytes,
)

MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_TEXT_BYTES = 100_000
MAX_PAGES = 10
EXTRACTION_TIMEOUT_SECONDS = 45
_MAX_PREPARATION_BYTES = 650_000
_MEDIA_SUFFIXES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "application/pdf": ".pdf",
}
_SAFE_ERRORS = frozenset(
    {
        "document_decode_failed",
        "document_limit_exceeded",
        "no_readable_text",
        "ocr_runtime_unavailable",
        "unsupported_media_type",
    }
)


class AttachmentProcessingError(RuntimeError):
    """Safe parser failure; never includes document text or a local path."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@contextmanager
def _private_document_directory(prefix: str):
    """Create a private scratch child beneath a newly allocated temp directory.

    Only this owner-created root is canonicalized: macOS commonly supplies
    /var/folders through the system /var alias. No uploaded or caller path is
    resolved. Descendant creation uses the shared private-file boundary.
    """
    try:
        with tempfile.TemporaryDirectory(prefix=prefix) as temporary:
            directory = Path(temporary).resolve(strict=True) / "private"
            ensure_private_directory(directory)
            yield directory
    except OSError:
        raise AttachmentProcessingError("ocr_runtime_unavailable") from None


def document_extraction_status() -> dict[str, Any]:
    """Report dependency availability, not OCR accuracy or a live inference test."""
    if sys.platform == "darwin":
        available = (
            Path("/usr/bin/swift").is_file()
            and Path(__file__).with_name("thozha_document_ocr.swift").is_file()
        )
        return {
            "backend": "vision_pdfkit",
            "image_ocr": available,
            "pdf_text": available,
            "pdf_ocr": available,
            "missing_dependencies": [] if available else ["swift_vision_pdfkit"],
            "verification": "dependency_check_only",
        }
    pillow = importlib.util.find_spec("PIL") is not None
    pdfium = importlib.util.find_spec("pypdfium2") is not None
    tesseract = shutil.which("tesseract") is not None
    return {
        "backend": "tesseract_pdfium",
        "image_ocr": pillow and tesseract,
        "pdf_text": pdfium,
        "pdf_ocr": pillow and pdfium and tesseract,
        "missing_dependencies": [
            name
            for name, present in (
                ("Pillow", pillow),
                ("pypdfium2", pdfium),
                ("tesseract", tesseract),
            )
            if not present
        ],
        "verification": "dependency_check_only",
    }


def _environment(directory: Path) -> dict[str, str]:
    environment = {
        "PATH": os.defpath,
        "TMPDIR": str(directory),
        "TEMP": str(directory),
        "TMP": str(directory),
        "OMP_THREAD_LIMIT": "1",
    }
    # Windows needs its system directory to load runtime DLLs. No profile,
    # proxy, provider token, or Python module path is passed to the parsers.
    for name in ("SystemRoot", "WINDIR"):
        if name in os.environ:
            environment[name] = os.environ[name]
    return environment


def _run_bounded(
    command: list[str],
    *,
    directory: Path,
    deadline: float,
    max_bytes: int,
) -> tuple[int, bytes]:
    """Run one direct child and bound both elapsed time and captured output."""
    if time.monotonic() >= deadline:
        raise AttachmentProcessingError("ocr_timeout")
    with tempfile.TemporaryFile(dir=directory) as output:
        try:
            process = subprocess.Popen(
                command,
                cwd=directory,
                env=_environment(directory),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
        except OSError as exc:
            raise AttachmentProcessingError("ocr_runtime_unavailable") from exc
        try:
            while True:
                if os.fstat(output.fileno()).st_size > max_bytes:
                    raise AttachmentProcessingError("document_limit_exceeded")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AttachmentProcessingError("ocr_timeout")
                try:
                    process.wait(timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            output.seek(0)
            data = output.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise AttachmentProcessingError("document_limit_exceeded")
            return process.returncode, data
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()


def _native_extract(path: Path, media_type: str, directory: Path) -> tuple[str, int]:
    """Keep the existing Vision/PDFKit path and its error contract."""
    swift = Path("/usr/bin/swift")
    script = Path(__file__).with_name("thozha_document_ocr.swift")
    if not swift.is_file() or not script.is_file():
        raise AttachmentProcessingError("ocr_runtime_unavailable")
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
        "TMPDIR": str(directory),
    }
    try:
        result = subprocess.run(
            [str(swift), str(script), str(path), media_type],
            cwd="/",
            env=environment,
            capture_output=True,
            timeout=EXTRACTION_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AttachmentProcessingError("ocr_timeout") from exc
    except OSError as exc:
        raise AttachmentProcessingError("ocr_runtime_unavailable") from exc
    if result.returncode != 0:
        error = result.stderr.decode("utf-8", errors="replace")[-256:]
        if "noText" in error:
            raise AttachmentProcessingError("no_readable_text")
        if any(code in error for code in ("pageLimit", "imageLimit", "outputLimit")):
            raise AttachmentProcessingError("document_limit_exceeded")
        raise AttachmentProcessingError("document_decode_failed")
    try:
        parsed = json.loads(result.stdout)
        return _checked_result(parsed["text"], parsed["page_count"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise AttachmentProcessingError("ocr_output_invalid") from exc


def _checked_result(text: Any, pages: Any) -> tuple[str, int]:
    if not isinstance(text, str) or not text.strip():
        raise AttachmentProcessingError("no_readable_text")
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise AttachmentProcessingError("document_limit_exceeded")
    if (
        isinstance(pages, bool)
        or not isinstance(pages, int)
        or not 1 <= pages <= MAX_PAGES
    ):
        raise AttachmentProcessingError("document_limit_exceeded")
    return text.strip(), pages


def _portable_extract(path: Path, media_type: str, directory: Path) -> tuple[str, int]:
    deadline = time.monotonic() + EXTRACTION_TIMEOUT_SECONDS
    script = Path(__file__).with_name("thozha_document_prepare.py")
    code, output = _run_bounded(
        [sys.executable, "-I", str(script), str(path), media_type],
        directory=directory,
        deadline=deadline,
        max_bytes=_MAX_PREPARATION_BYTES,
    )
    try:
        prepared = json.loads(output)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AttachmentProcessingError("document_decode_failed") from exc
    if not isinstance(prepared, dict):
        raise AttachmentProcessingError("ocr_output_invalid")
    if code != 0:
        error = prepared.get("error")
        safe_error = (
            error
            if isinstance(error, str) and error in _SAFE_ERRORS
            else "document_decode_failed"
        )
        raise AttachmentProcessingError(safe_error)
    pages = prepared.get("pages")
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
        raise AttachmentProcessingError("ocr_output_invalid")
    texts: list[str] = []
    for page in pages:
        if not isinstance(page, dict) or len(page) != 1:
            raise AttachmentProcessingError("ocr_output_invalid")
        if "text" in page:
            if not isinstance(page["text"], str):
                raise AttachmentProcessingError("ocr_output_invalid")
            text = page["text"].strip()
        else:
            name = page.get("image")
            if not isinstance(name, str) or not re.fullmatch(
                r"page-[0-9]{4}\.png", name
            ):
                raise AttachmentProcessingError("ocr_output_invalid")
            image = directory / name
            if (
                image.is_symlink()
                or not image.is_file()
                or image.resolve().parent != directory.resolve()
            ):
                raise AttachmentProcessingError("ocr_output_invalid")
            binary = shutil.which("tesseract")
            if not binary:
                raise AttachmentProcessingError("ocr_runtime_unavailable")
            code, output = _run_bounded(
                [
                    str(Path(binary).resolve()),
                    str(image),
                    "stdout",
                    "-l",
                    "eng",
                    "--psm",
                    "3",
                ],
                directory=directory,
                deadline=deadline,
                max_bytes=MAX_TEXT_BYTES,
            )
            if code != 0:
                # Preparation already decoded the file. A missing language pack
                # or failed OCR engine is a host capability failure, not bad text.
                raise AttachmentProcessingError("ocr_runtime_unavailable")
            text = output.decode("utf-8", errors="replace").strip()
        texts.append(text)
        if len("\n\n".join(texts).encode("utf-8")) > MAX_TEXT_BYTES:
            raise AttachmentProcessingError("document_limit_exceeded")
    return _checked_result("\n\n".join(texts), len(pages))


def extract_document_text(data: bytes, content_type: str) -> tuple[str, int]:
    """Extract local document text; portable mode needs the documents extra."""
    suffix = _MEDIA_SUFFIXES.get(content_type)
    if suffix is None:
        raise AttachmentProcessingError("unsupported_media_type")
    if not data or len(data) > MAX_INPUT_BYTES:
        raise AttachmentProcessingError("document_limit_exceeded")
    with _private_document_directory("thozha-ocr-") as directory:
        path = directory / ("input" + suffix)
        write_private_bytes(path, data)
        if sys.platform == "darwin":
            return _native_extract(path, content_type, directory)
        return _portable_extract(path, content_type, directory)
