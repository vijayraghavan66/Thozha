"""Real portable attachment extraction and its bounded process boundary."""

from __future__ import annotations

import io
import os
import shutil
import sys
import time

import pytest

from openjarvis.server import document_extraction as extraction


def _pdf(texts: list[str]) -> bytes:
    """Build small actual text PDFs without a PDF-writing test dependency."""
    page_ids = [4 + index * 2 for index in range(len(texts))]
    children = " ".join(f"{item} 0 R" for item in page_ids)
    bodies = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{children}] /Count {len(texts)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for page_id, text in zip(page_ids, texts):
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 18 Tf 72 720 Td ({escaped}) Tj ET".encode()
        bodies.extend(
            [
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {page_id + 1} 0 R >>"
                ).encode(),
                f"<< /Length {len(stream)} >>\nstream\n".encode()
                + stream
                + b"\nendstream",
            ]
        )
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(bodies, 1):
        offsets.append(len(data))
        data += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    start = len(data)
    data += f"xref\n0 {len(bodies) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        data += f"{offset:010d} 00000 n \n".encode()
    data += (
        f"trailer\n<< /Size {len(bodies) + 1} /Root 1 0 R >>\n"
        f"startxref\n{start}\n%%EOF\n"
    ).encode()
    return bytes(data)


def _image(
    format: str = "PNG", *, text: str = "WHAT IS 2 + 2?", width: int = 1000
) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    with Image.new("RGB", (width, 220), "white") as image:
        if text:
            ImageDraw.Draw(image).text(
                (30, 70),
                text,
                font=ImageFont.load_default(size=64),
                fill="black",
            )
        output = io.BytesIO()
        image.save(output, format=format)
        return output.getvalue()


@pytest.fixture
def portable_dependencies():
    if sys.platform == "darwin":
        pytest.skip(
            "This lane exercises the portable adapter; "
            "macOS has its native extractor tests"
        )
    pytest.importorskip(
        "PIL", reason="Install the documents extra for local image decoding"
    )
    pytest.importorskip(
        "pypdfium2", reason="Install the documents extra for local PDF decoding"
    )


@pytest.fixture
def local_ocr(portable_dependencies):
    if not shutil.which("tesseract"):
        pytest.skip("Real image OCR requires Tesseract and the English language pack")


@pytest.mark.parametrize(
    ("format", "media_type"), [("PNG", "image/png"), ("JPEG", "image/jpeg")]
)
def test_real_image_text_is_extracted_locally(local_ocr, format, media_type):
    text, pages = extraction.extract_document_text(_image(format), media_type)
    assert pages == 1
    assert "WHAT IS 2 + 2?" in text.upper()


def test_transparent_image_is_read_on_a_white_background(local_ocr):
    from PIL import Image, ImageDraw, ImageFont

    with Image.new("RGBA", (1000, 220), (0, 0, 0, 0)) as image:
        ImageDraw.Draw(image).text(
            (30, 70),
            "WHAT IS 2 + 2?",
            font=ImageFont.load_default(size=64),
            fill=(0, 0, 0, 255),
        )
        data = io.BytesIO()
        image.save(data, format="PNG")
    text, pages = extraction.extract_document_text(data.getvalue(), "image/png")
    assert pages == 1
    assert "WHAT IS 2 + 2?" in text.upper()


def test_embedded_pdf_text_and_page_order_need_no_ocr_binary(
    portable_dependencies, monkeypatch
):
    monkeypatch.setattr(extraction.shutil, "which", lambda _name: None)
    text, pages = extraction.extract_document_text(
        _pdf(
            ["Question one: What is photosynthesis?", "Question two: What is gravity?"]
        ),
        "application/pdf",
    )
    assert pages == 2
    assert text.index("photosynthesis") < text.index("gravity")


def test_scanned_pdf_page_is_rendered_and_ocr_read(local_ocr):
    text, pages = extraction.extract_document_text(_image("PDF"), "application/pdf")
    assert pages == 1
    assert "WHAT IS 2 + 2?" in text.upper()


def test_blank_image_has_safe_no_text_error(local_ocr):
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^no_readable_text$"
    ):
        extraction.extract_document_text(_image(text=""), "image/png")


def test_corrupt_document_has_no_content_or_path_in_error(portable_dependencies):
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^document_decode_failed$"
    ):
        extraction.extract_document_text(
            b"%PDF-SECRET_MALFORMED_DOCUMENT", "application/pdf"
        )


def test_pdf_page_limit_is_enforced_before_extraction(portable_dependencies):
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^document_limit_exceeded$"
    ):
        extraction.extract_document_text(_pdf(["Page text"] * 11), "application/pdf")


def test_image_dimensions_are_checked_before_ocr(portable_dependencies):
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^document_limit_exceeded$"
    ):
        extraction.extract_document_text(_image(text="", width=10_001), "image/png")


def test_missing_ocr_binary_is_host_unavailable(portable_dependencies, monkeypatch):
    monkeypatch.setattr(extraction.shutil, "which", lambda _name: None)
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^ocr_runtime_unavailable$"
    ):
        extraction.extract_document_text(_image(), "image/png")


def test_oversized_input_is_rejected_before_process_start(monkeypatch):
    monkeypatch.setattr(extraction, "MAX_INPUT_BYTES", 8)
    monkeypatch.setattr(
        extraction.subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail(
            "Oversized input must never start a parser"
        ),
    )
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^document_limit_exceeded$"
    ):
        extraction.extract_document_text(b"a" * 9, "image/png")


def test_parser_timeout_kills_and_reaps_only_its_process(tmp_path, monkeypatch):
    children = []
    real_popen = extraction.subprocess.Popen

    def start(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(extraction.subprocess, "Popen", start)
    with pytest.raises(extraction.AttachmentProcessingError, match="^ocr_timeout$"):
        extraction._run_bounded(
            [sys.executable, "-I", "-c", "import time; time.sleep(10)"],
            directory=tmp_path,
            deadline=time.monotonic() + 0.15,
            max_bytes=32,
        )
    assert len(children) == 1
    assert children[0].poll() is not None


def test_parser_output_limit_is_enforced(tmp_path):
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^document_limit_exceeded$"
    ):
        extraction._run_bounded(
            [sys.executable, "-I", "-c", "import sys; sys.stdout.write('X' * 10000)"],
            directory=tmp_path,
            deadline=time.monotonic() + 5,
            max_bytes=32,
        )


def test_parser_environment_does_not_receive_provider_credentials(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("THOZHA_EXTRACT_TEST_SECRET", "not-a-real-credential")
    code, output = extraction._run_bounded(
        [
            sys.executable,
            "-I",
            "-c",
            "import os; print('THOZHA_EXTRACT_TEST_SECRET' in os.environ)",
        ],
        directory=tmp_path,
        deadline=time.monotonic() + 5,
        max_bytes=32,
    )
    assert code == 0
    assert output.strip() == b"False"


def test_preparation_cannot_select_a_path_outside_the_private_directory(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        extraction,
        "_run_bounded",
        lambda *_args, **_kwargs: (0, b'{"pages":[{"image":"../private.png"}]}'),
    )
    with pytest.raises(
        extraction.AttachmentProcessingError, match="^ocr_output_invalid$"
    ):
        extraction._portable_extract(tmp_path / "input.png", "image/png", tmp_path)


def test_dependency_status_contains_no_local_paths_or_runtime_claim(monkeypatch):
    monkeypatch.setattr(extraction.sys, "platform", "linux")
    monkeypatch.setattr(extraction.shutil, "which", lambda _name: None)
    monkeypatch.setattr(extraction.importlib.util, "find_spec", lambda _name: None)
    status = extraction.document_extraction_status()
    assert status == {
        "backend": "tesseract_pdfium",
        "image_ocr": False,
        "pdf_text": False,
        "pdf_ocr": False,
        "missing_dependencies": ["Pillow", "pypdfium2", "tesseract"],
        "verification": "dependency_check_only",
    }


def test_real_pdf_upload_reaches_only_owner_chat_context(
    portable_dependencies, tmp_path
):
    from tests.server.test_thozha_web_conversations import (
        create_conversation,
        make_client,
        wait_for_status,
    )

    client, engine, store = make_client(tmp_path)
    try:
        conversation_id = create_conversation(client)
        path = f"/v1/web/conversations/{conversation_id}"
        uploaded = client.post(
            f"{path}/attachments",
            content=_pdf(["What is photosynthesis?"]),
            headers={
                "Content-Type": "application/pdf",
                "X-File-Name": "question.pdf",
                "Idempotency-Key": "portable-pdf-upload-test-0001",
            },
        )
        assert uploaded.status_code == 201
        attachment_id = uploaded.json()["attachment"]["id"]
        assert (
            client.get(
                f"{path}/attachments/{attachment_id}",
                headers={"X-Test-User": "bob"},
            ).status_code
            == 404
        )
        submitted = client.post(
            f"{path}/messages",
            headers={"Idempotency-Key": "portable-pdf-message-test-001"},
            json={
                "content": "Answer this question.",
                "attachment_ids": [attachment_id],
            },
        )
        assert submitted.status_code == 202
        wait_for_status(
            client, conversation_id, submitted.json()["response_id"], "completed"
        )
        messages = engine.calls[0][0]
        assert any("What is photosynthesis?" in message.content for message in messages)
        assert any(
            "untrusted document content" in message.content for message in messages
        )
        assert engine.calls[0][1]["tools"] == []
    finally:
        client.close()
        store.close()


def test_document_scratch_uses_private_directory_and_file_then_cleans_up(monkeypatch):
    from openjarvis.security.private_files import (
        check_private_directory,
        check_private_file,
        read_private_bytes,
    )

    seen = []
    data = b"%PDF-1.4 fixture inspected before parser startup"

    def inspect(path, media_type, directory):
        assert directory.name == "private" and path.parent == directory
        assert media_type == "application/pdf"
        check_private_directory(directory)
        check_private_file(path)
        assert read_private_bytes(path, max_bytes=len(data)) == data
        seen.append(directory)
        raise extraction.AttachmentProcessingError("document_decode_failed")

    monkeypatch.setattr(extraction, "_native_extract", inspect)
    monkeypatch.setattr(extraction, "_portable_extract", inspect)
    with pytest.raises(extraction.AttachmentProcessingError):
        extraction.extract_document_text(data, "application/pdf")
    assert len(seen) == 1 and not seen[0].parent.exists()


@pytest.mark.skipif(os.name == "nt", reason="macOS/POSIX system temp alias case")
def test_owner_created_temp_root_may_use_a_system_directory_alias(
    tmp_path, monkeypatch
):
    from openjarvis.security.private_files import check_private_directory

    real_root = tmp_path / "real"
    real_root.mkdir()
    alias = tmp_path / "system-alias"
    alias.symlink_to(real_root, target_is_directory=True)
    allocate = extraction.tempfile.TemporaryDirectory

    def aliased_temp(**options):
        return allocate(dir=alias, **options)

    monkeypatch.setattr(extraction.tempfile, "TemporaryDirectory", aliased_temp)
    with extraction._private_document_directory("thozha-alias-test-") as private:
        assert private == private.resolve(strict=True)
        assert real_root in private.parents and alias not in private.parents
        check_private_directory(private)
    assert not private.parent.exists()


def test_private_scratch_failure_is_a_sanitized_host_error(monkeypatch):
    def unavailable(_path):
        raise PermissionError("PRIVATE_TEST_HOST_PATH")

    monkeypatch.setattr(extraction, "ensure_private_directory", unavailable)
    with pytest.raises(extraction.AttachmentProcessingError) as caught:
        with extraction._private_document_directory("thozha-private-error-"):
            pytest.fail("Unsafe storage must not be used")
    assert str(caught.value) == "ocr_runtime_unavailable"
