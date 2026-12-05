"""Real local image decoding plus mocked model transport; no live inference."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import struct
import threading
import zlib
from pathlib import Path

import httpx
import pytest

from openjarvis.server.document_extraction import AttachmentProcessingError
from openjarvis.server.image_attachments import prepare_model_image
from tests.server.test_thozha_web_conversations import (
    FakeEngine,
    create_conversation,
    make_client,
    wait_for_status,
)

pytest.importorskip("PIL.Image")


def image_bytes(*, format_name="PNG", size=(80, 40), transparent=False, metadata=True):
    Image = pytest.importorskip("PIL.Image")
    from PIL.PngImagePlugin import PngInfo

    output = io.BytesIO()
    mode, color = ("RGBA", (0, 20, 100, 0)) if transparent else ("RGB", (12, 110, 35))
    with Image.new(mode, size, color) as image:
        options = {}
        if metadata and format_name == "PNG":
            info = PngInfo()
            info.add_text("Comment", "PRIVATE_TEST_IMAGE_METADATA")
            options["pnginfo"] = info
        elif metadata:
            exif = Image.Exif()
            exif[274] = 6
            exif[270] = "PRIVATE_TEST_IMAGE_METADATA"
            options["exif"] = exif
        image.save(output, format=format_name, **options)
    return output.getvalue()


def no_ocr(_data, _media_type):
    raise AttachmentProcessingError("no_readable_text")


class ImageEngine(FakeEngine):
    def supports_image_input(self, *, model):
        return model == "fixture-model"


def upload(client, conversation_id, data, *, key="image-upload-key-000001"):
    return client.post(
        f"/v1/web/conversations/{conversation_id}/attachments",
        headers={
            "Content-Type": "image/png",
            "X-File-Name": "photo.png",
            "Idempotency-Key": key,
        },
        content=data,
    )


def send(
    client,
    conversation_id,
    attachment_id,
    *,
    streaming=True,
    key="image-send-key-0000001",
):
    return client.post(
        f"/v1/web/conversations/{conversation_id}/messages"
        + ("/stream" if streaming else ""),
        headers={"Idempotency-Key": key},
        json={
            "content": "Describe the uploaded image.",
            "attachment_ids": [attachment_id],
        },
    )


@pytest.mark.parametrize("format_name", ["PNG", "JPEG"])
def test_real_image_normalization_strips_metadata_and_bounds_dimensions(format_name):
    from PIL import Image

    raw = image_bytes(format_name=format_name, size=(2200, 1100))
    prepared = prepare_model_image(
        raw, "image/png" if format_name == "PNG" else "image/jpeg"
    )
    assert len(prepared.data) <= 2 * 1024 * 1024
    assert max(prepared.width, prepared.height) <= 1600
    assert "PRIVATE_TEST_IMAGE_METADATA" not in repr(prepared)
    with Image.open(io.BytesIO(prepared.data)) as image:
        assert image.size == (prepared.width, prepared.height)
        assert not image.getexif()
        assert not any(key in image.info for key in ("Comment", "exif", "icc_profile"))
        assert image.mode == "RGB"
        if format_name == "JPEG":
            assert (
                image.height > image.width
            )  # Orientation applied before stripping EXIF.


def test_transparency_uses_an_opaque_canvas():
    from PIL import Image

    prepared = prepare_model_image(image_bytes(transparent=True), "image/png")
    with Image.open(io.BytesIO(prepared.data)) as image:
        assert image.getpixel((0, 0)) == (255, 255, 255)


def test_model_scratch_uses_private_directory_and_file_then_cleans_up(monkeypatch):
    from openjarvis.security.private_files import (
        check_private_directory,
        check_private_file,
        read_private_bytes,
    )
    from openjarvis.server import image_attachments

    raw = image_bytes()
    seen = []

    def inspect(command, *, directory, **_options):
        source = Path(command[-3])
        assert directory.name == "private" and source.parent == directory
        check_private_directory(directory)
        check_private_file(source)
        assert read_private_bytes(source, max_bytes=len(raw)) == raw
        seen.append(directory)
        raise AttachmentProcessingError("document_decode_failed")

    monkeypatch.setattr(image_attachments, "_run_bounded", inspect)
    with pytest.raises(AttachmentProcessingError):
        prepare_model_image(raw, "image/png")
    assert len(seen) == 1 and not seen[0].parent.exists()


def test_decoder_refuses_malformed_mismatched_animated_and_oversized_images():
    from PIL import Image

    raw = image_bytes(metadata=False)
    oversized = bytearray(raw)
    oversized[16:24] = struct.pack(">II", 100_000, 100_000)
    oversized[29:33] = struct.pack(">I", zlib.crc32(oversized[12:29]))
    animation = io.BytesIO()
    with (
        Image.new("RGB", (10, 10), "red") as first,
        Image.new("RGB", (10, 10), "blue") as second,
    ):
        first.save(
            animation, format="PNG", save_all=True, append_images=[second], duration=20
        )
    for data, media_type, expected in (
        (b"\x89PNG\r\n\x1a\nmalformed", "image/png", "document_decode_failed"),
        (raw, "image/jpeg", "document_decode_failed"),
        (bytes(oversized), "image/png", "document_limit_exceeded"),
        (animation.getvalue(), "image/png", "image_animation_unsupported"),
    ):
        with pytest.raises(AttachmentProcessingError) as caught:
            prepare_model_image(data, media_type)
        assert caught.value.code == expected


@pytest.mark.parametrize("streaming", [False, True])
def test_nontext_photo_reaches_model_as_pixels_with_owner_binding(tmp_path, streaming):
    from PIL import Image

    engine = ImageEngine(stream_chunks=["Fixture image response"])
    client, _, store = make_client(
        tmp_path, engine=engine, attachment_text_extractor=no_ocr
    )
    # Keep the server event loop alive while the buffered background worker
    # awaits real local image preparation.
    with client:
        conversation = create_conversation(client)
        raw = image_bytes()
        posted = upload(client, conversation, raw)
        assert posted.status_code == 201
        attachment = posted.json()["attachment"]
        result = send(client, conversation, attachment["id"], streaming=streaming)
        if streaming:
            assert "event: accepted" in result.text and "event: done" in result.text
            messages, options = (
                engine.stream_inputs[0][0][0],
                engine.stream_inputs[0][1],
            )
        else:
            response_id = result.json()["response_id"]
            wait_for_status(client, conversation, response_id, "completed")
            messages, options = engine.calls[0]
        user = next(message for message in messages if message.role.value == "user")
        assert len(user.images) == 1 and options["tools"] == []
        with Image.open(io.BytesIO(base64.b64decode(user.images[0]))) as pixels:
            assert pixels.getpixel((0, 0)) == (12, 110, 35)
            assert "Comment" not in pixels.info
        saved = client.get(f"/v1/web/conversations/{conversation}").json()
        encoded_saved = json.dumps(saved)
        assert user.images[0] not in encoded_saved
        assert "PRIVATE_TEST_IMAGE_METADATA" not in encoded_saved
        event = next(
            item for item in saved["events"] if item["event_type"] == "completed"
        )
        assert event["details"]["image_context_count"] == 1
        assert event["details"]["image_context_bytes"] <= 2 * 1024 * 1024
        assert (
            client.get(
                f"/v1/web/conversations/{conversation}/attachments/{attachment['id']}"
            ).content
            == raw
        )
    bob, bob_engine, _ = make_client(tmp_path / "bob", owner="bob", store=store)
    other = create_conversation(bob)
    assert send(bob, other, attachment["id"]).status_code == 404
    assert not bob_engine.calls and not bob_engine.stream_calls
    store.close()


@pytest.mark.parametrize("streaming", [False, True])
def test_text_only_engine_refuses_nontext_image_with_durable_explanation(
    tmp_path, streaming
):
    client, engine, store = make_client(tmp_path, attachment_text_extractor=no_ocr)
    conversation = create_conversation(client)
    posted = upload(client, conversation, image_bytes())
    assert posted.status_code == 201
    result = send(
        client, conversation, posted.json()["attachment"]["id"], streaming=streaming
    )
    if streaming:
        assert "event: accepted" in result.text and "event: error" in result.text
        response_id = store.get("alice", conversation)["messages"][-1]["id"]
    else:
        response_id = result.json()["response_id"]
    response = wait_for_status(client, conversation, response_id, "failed")
    assert response["error_code"] == "image_input_unsupported"
    assert not engine.calls and not engine.stream_calls
    store.close()


def test_recent_images_have_priority_and_context_bytes_are_bounded(
    tmp_path, monkeypatch
):
    from openjarvis.server import thozha_web_conversations as conversations

    monkeypatch.setattr(conversations, "MAX_MODEL_IMAGES", 1)
    engine = ImageEngine(stream_chunks=["Fixture response"])
    client, _, store = make_client(
        tmp_path, engine=engine, attachment_text_extractor=no_ocr
    )
    conversation = create_conversation(client)
    first = upload(client, conversation, image_bytes()).json()["attachment"]["id"]
    assert send(client, conversation, first).status_code == 200
    second = upload(
        client, conversation, image_bytes(size=(20, 30)), key="image-upload-key-000002"
    ).json()["attachment"]["id"]
    assert (
        send(client, conversation, second, key="image-send-key-0000002").status_code
        == 200
    )
    messages = engine.stream_inputs[-1][0][0]
    assert sum(len(message.images or []) for message in messages) == 1
    assert "recent-image context limit" in next(
        message.content for message in messages if message.role.value == "user"
    )
    assert messages[-1].images
    monkeypatch.setattr(conversations, "MAX_MODEL_IMAGE_CONTEXT_BYTES", 1)
    result = send(client, conversation, second, key="image-send-key-0000003")
    assert "event: error" in result.text
    assert (
        store.get("alice", conversation)["messages"][-1]["error_code"]
        == "image_context_limit"
    )
    assert len(engine.stream_inputs) == 2
    store.close()


def test_preparation_failure_after_acceptance_is_terminal_and_sanitized(
    tmp_path, monkeypatch, caplog
):
    from openjarvis.server import thozha_web_conversations as conversations

    engine = ImageEngine()
    client, _, store = make_client(
        tmp_path, engine=engine, attachment_text_extractor=no_ocr
    )
    conversation = create_conversation(client)
    attachment = upload(client, conversation, image_bytes()).json()["attachment"]["id"]

    def unavailable(*_args):
        raise AttachmentProcessingError("ocr_runtime_unavailable")

    monkeypatch.setattr(conversations, "prepare_model_image", unavailable)
    result = send(client, conversation, attachment)
    assert "event: accepted" in result.text and "event: error" in result.text
    assert (
        store.get("alice", conversation)["messages"][-1]["error_code"]
        == "image_preparation_failed"
    )
    assert not engine.stream_calls
    assert "PRIVATE_TEST_IMAGE_METADATA" not in caplog.text
    store.close()


@pytest.mark.asyncio
async def test_cancelled_uploads_keep_both_slots_until_real_workers_finish(
    tmp_path, monkeypatch
):
    from openjarvis.server import thozha_web_conversations as conversations
    from openjarvis.server.image_attachments import PreparedImage

    client, _, store = make_client(tmp_path, attachment_text_extractor=no_ocr)
    conversation = create_conversation(client)
    raw = image_bytes()
    started, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    calls = 0

    def gated_normalizer(*_args):
        nonlocal calls
        with lock:
            calls += 1
            if calls == 2:
                started.set()
        if not release.wait(timeout=10):
            raise AttachmentProcessingError("ocr_timeout")
        return PreparedImage(raw, "image/png", 80, 40)

    monkeypatch.setattr(conversations, "prepare_model_image", gated_normalizer)
    transport = httpx.ASGITransport(app=client.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:

        def post(key):
            return api.post(
                f"/v1/web/conversations/{conversation}/attachments",
                headers={
                    "Content-Type": "image/png",
                    "Idempotency-Key": key,
                },
                content=raw,
            )

        requests = [
            asyncio.create_task(post(f"cancelled-image-upload-{index}"))
            for index in range(2)
        ]
        try:
            assert await asyncio.to_thread(started.wait, 3)
            for request in requests:
                request.cancel()
            results = await asyncio.gather(*requests, return_exceptions=True)
            assert all(isinstance(result, asyncio.CancelledError) for result in results)
            blocked = await post("blocked-image-upload-0001")
            assert blocked.status_code == 429
            assert calls == 2
            release.set()
            accepted = await post("after-finish-image-upload-0001")
            assert accepted.status_code == 201
            assert calls == 3
        finally:
            release.set()
            await asyncio.gather(*requests, return_exceptions=True)
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_cancelling_during_image_preparation_prevents_model_dispatch(
    tmp_path, monkeypatch, streaming
):
    from openjarvis.server import thozha_web_conversations as conversations
    from openjarvis.server.image_attachments import PreparedImage

    engine = ImageEngine(stream_chunks=["Should not run"])
    client, _, store = make_client(
        tmp_path, engine=engine, attachment_text_extractor=no_ocr
    )
    conversation = create_conversation(client)
    raw = image_bytes()
    attachment_id = upload(client, conversation, raw).json()["attachment"]["id"]
    started, release = threading.Event(), threading.Event()

    def gated_normalizer(*_args):
        started.set()
        if not release.wait(timeout=5):
            raise AttachmentProcessingError("ocr_timeout")
        return PreparedImage(raw, "image/png", 80, 40)

    monkeypatch.setattr(conversations, "prepare_model_image", gated_normalizer)
    transport = httpx.ASGITransport(app=client.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        request = asyncio.create_task(
            api.post(
                f"/v1/web/conversations/{conversation}/messages"
                + ("/stream" if streaming else ""),
                headers={"Idempotency-Key": "cancel-preparing-image-0001"},
                json={
                    "content": "Describe this image",
                    "attachment_ids": [attachment_id],
                },
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 3)
            response_id = store.get("alice", conversation)["messages"][-1]["id"]
            cancelled = await api.post(
                f"/v1/web/conversations/{conversation}/messages/{response_id}/cancel"
            )
            assert cancelled.status_code == 200
            release.set()
            result = await request
            if streaming:
                assert "event: done" in result.text
                assert '"status":"cancelled"' in result.text
            for _ in range(100):
                if (
                    store.get("alice", conversation)["messages"][-1]["status"]
                    == "cancelled"
                ):
                    break
                await asyncio.sleep(0.01)
            assert (
                store.get("alice", conversation)["messages"][-1]["status"]
                == "cancelled"
            )
            assert not engine.calls and not engine.stream_calls
        finally:
            release.set()
            await request
    store.close()
