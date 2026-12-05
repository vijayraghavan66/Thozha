"""Parametrized contract tests — verify every channel implements BaseChannel correctly.

These tests run without any credentials and verify that all channel adapters
handle graceful degradation (no crashes on missing auth, idempotent disconnect,
valid enum returns).
"""

from __future__ import annotations

import importlib
from io import StringIO
from unittest.mock import MagicMock

import pytest

import openjarvis.channels  # noqa: F401 — trigger registration
from openjarvis.channels._stubs import ChannelStatus
from openjarvis.core.registry import ChannelRegistry

# Collect channel classes at import time (before registry gets cleared).
# We store the actual class objects, not registry keys, so they survive
# the autouse _clean_registries fixture.
importlib.reload(openjarvis.channels)
_ALL_CHANNELS = [(key, ChannelRegistry.get(key)) for key in ChannelRegistry.keys()]


@pytest.fixture(params=_ALL_CHANNELS, ids=lambda x: x[0])
def channel_entry(request):
    """Parametrized fixture yielding (channel_key, channel_cls) tuples.

    Uses the class reference captured at import time — does not depend
    on the registry being populated at test time.
    """
    return request.param


def test_has_channel_id(channel_entry):
    key, channel_cls = channel_entry
    assert hasattr(channel_cls, "channel_id")
    assert isinstance(channel_cls.channel_id, str)
    assert len(channel_cls.channel_id) > 0


def test_connect_no_credentials_no_crash(channel_entry, monkeypatch, tmp_path):
    key, channel_cls = channel_entry
    ch = channel_cls()
    if key == "whatsapp_baileys":
        # This adapter bootstraps npm and starts a QR-auth bridge even without
        # credentials. Exercise the real setup/reader lifecycle while replacing
        # only its external process boundaries, never contacting npm/WhatsApp.
        from openjarvis.channels import whatsapp_baileys

        source = tmp_path / "bridge-source"
        (source / "dist").mkdir(parents=True)
        (source / "package.json").write_text('{"name":"contract-bridge"}')
        (source / "dist" / "bridge.js").write_text("// test fixture")
        ch._runtime_dir = tmp_path / "runtime"
        install = MagicMock()
        process = MagicMock()
        process.stdout = StringIO('{"type":"status","status":"disconnected"}\n')
        popen = MagicMock(return_value=process)
        monkeypatch.setattr(whatsapp_baileys, "_BRIDGE_SRC", source)
        monkeypatch.setattr(whatsapp_baileys.shutil, "which", lambda _: "/fake/node")
        monkeypatch.setattr(whatsapp_baileys.subprocess, "run", install)
        monkeypatch.setattr(whatsapp_baileys.subprocess, "Popen", popen)
        try:
            ch.connect()
            ch._reader_thread.join(timeout=2)
            install.assert_called_once_with(
                ["npm", "install", "--production"],
                cwd=str(ch._runtime_dir),
                check=True,
                capture_output=True,
            )
            popen.assert_called_once()
            assert popen.call_args.args[0] == [
                "node",
                str(ch._runtime_dir / "dist" / "bridge.js"),
                "--auth-dir",
                str(ch._runtime_dir / "auth"),
            ]
            assert ch.status() == ChannelStatus.DISCONNECTED
            assert ch.send("test", "hello") is False
        finally:
            ch.disconnect()
        process.terminate.assert_called_once()
    else:
        try:
            ch.connect()
            # Should not raise — just degrade gracefully without credentials.
        finally:
            ch.disconnect()


def test_disconnect_idempotent(channel_entry):
    key, channel_cls = channel_entry
    ch = channel_cls()
    ch.disconnect()
    ch.disconnect()  # Second call should not raise


def test_status_returns_valid_enum(channel_entry):
    key, channel_cls = channel_entry
    ch = channel_cls()
    s = ch.status()
    assert isinstance(s, ChannelStatus)


def test_list_channels_returns_list(channel_entry):
    key, channel_cls = channel_entry
    ch = channel_cls()
    result = ch.list_channels()
    assert isinstance(result, list)


def test_send_no_credentials_returns_false(channel_entry):
    key, channel_cls = channel_entry
    if key == "webchat":
        pytest.skip("WebChatChannel is in-memory and always succeeds")
    ch = channel_cls()
    result = ch.send("test", "hello")
    assert result is False


def test_on_message_accepts_handler(channel_entry):
    key, channel_cls = channel_entry
    ch = channel_cls()
    ch.on_message(lambda msg: None)
    # Should not raise
