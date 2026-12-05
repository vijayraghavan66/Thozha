"""Explicit TLS trust boundaries; real in-memory TLS, no network or models."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from httpx._config import create_ssl_context
from openjarvis.security.private_files import (
    ensure_private_directory,
    write_private_bytes,
)

SPEC = importlib.util.spec_from_file_location(
    "thozha_ca_launcher", Path(__file__).resolve().parents[1] / "thozha.py"
)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


@pytest.fixture
def certificates(tmp_path):
    private = tmp_path / "private"
    state = tmp_path / "state"
    ensure_private_directory(private)
    ensure_private_directory(state)
    now = datetime.now(UTC)
    root_key = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "Disposable TLS test CA")]
    )
    root = (
        x509.CertificateBuilder()
        .subject_name(issuer)
        .issuer_name(issuer)
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(root_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "provider.test")])
        )
        .issuer_name(issuer)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("provider.test")]), critical=False
        )
        .sign(root_key, hashes.SHA256())
    )
    raw = root.public_bytes(serialization.Encoding.PEM)
    source = private / "public-ca.pem"
    write_private_bytes(source, raw)
    leaf_file, key_file = private / "server.pem", private / "server-key.pem"
    write_private_bytes(leaf_file, leaf.public_bytes(serialization.Encoding.PEM))
    write_private_bytes(
        key_file,
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(leaf_file, key_file)
    return state, source, raw, server, key_file


def handshake(context, server, hostname="provider.test"):
    """Drive a real OpenSSL handshake through memory buffers under the kernel guard."""
    incoming, outgoing, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    client = context.wrap_bio(incoming, outgoing, server_hostname=hostname)
    peer = server.wrap_bio(server_in, server_out, server_side=True)
    completed = [False, False]
    for _ in range(20):
        for index, endpoint in enumerate((client, peer)):
            if completed[index]:
                continue
            try:
                endpoint.do_handshake()
                completed[index] = True
            except ssl.SSLWantReadError:
                pass
        for origin, destination in ((outgoing, server_in), (server_out, incoming)):
            chunk = origin.read()
            if chunk:
                destination.write(chunk)
        if all(completed):
            return client.getpeercert()
    raise AssertionError("The bounded in-memory TLS handshake did not complete")


def test_explicit_snapshot_supplies_httpx_verified_tls_without_hostname_bypass(
    certificates, monkeypatch
):
    state, source, raw, server, _ = certificates
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(create_ssl_context(trust_env=False), server)
    selected = launcher.provider_ca_environment(state, source)
    assert set(selected) == {"CODEX_CA_CERTIFICATE", "SSL_CERT_FILE"}
    assert selected["CODEX_CA_CERTIFICATE"] == selected["SSL_CERT_FILE"]
    snapshot = Path(selected["SSL_CERT_FILE"])
    assert snapshot.parent == state / "provider-ca"
    assert snapshot.stem == hashlib.sha256(raw).hexdigest()
    assert snapshot.read_bytes() == raw
    monkeypatch.setenv("SSL_CERT_FILE", str(snapshot))
    context = create_ssl_context(trust_env=True)
    assert context.check_hostname is True and context.verify_mode == ssl.CERT_REQUIRED
    assert handshake(context, server)["subjectAltName"] == (("DNS", "provider.test"),)
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(context, server, "another-provider.test")


def test_source_edits_do_not_change_frozen_trust_and_existing_snapshot_is_checked(
    certificates,
):
    state, source, raw, _server, _ = certificates
    selected = launcher.provider_ca_environment(state, source)
    assert launcher.provider_ca_environment(state, source) == selected
    snapshot = Path(selected["SSL_CERT_FILE"])
    source.write_bytes(b"changed untrusted source")
    assert snapshot.read_bytes() == raw
    with pytest.raises(launcher.LauncherError):
        launcher.provider_ca_environment(state, source)
    source.write_bytes(raw)
    snapshot.write_bytes(b"changed snapshot")
    with pytest.raises(launcher.LauncherError):
        launcher.provider_ca_environment(state, source)
    assert snapshot.read_bytes() == b"changed snapshot"


@pytest.mark.parametrize(
    "kind", ["key", "mixed_key", "garbage", "too_many", "oversized", "non_ascii"]
)
def test_bad_or_secret_bearing_input_is_rejected_without_snapshot(certificates, kind):
    state, source, raw, _server, key = certificates
    values = {
        "key": key.read_bytes(),
        "mixed_key": raw + key.read_bytes(),
        "garbage": b"not a certificate",
        "too_many": raw * 257,
        "oversized": b"x" * 1_048_577,
        "non_ascii": raw + b"\xff",
    }
    source.write_bytes(values[kind])
    with pytest.raises(launcher.LauncherError) as error:
        launcher.provider_ca_environment(state, source)
    assert "BEGIN PRIVATE" not in str(error.value)
    assert not (state / "provider-ca").exists()


def test_private_source_boundaries_and_explicit_path_are_required(certificates):
    state, source, _raw, _server, _ = certificates
    with pytest.raises(launcher.LauncherError):
        launcher.provider_ca_environment(state, Path("relative.pem"))
    if os.name == "posix":
        source.chmod(0o644)
        with pytest.raises(launcher.LauncherError):
            launcher.provider_ca_environment(state, source)
        source.chmod(0o600)
    alias = source.with_name("alias.pem")
    try:
        alias.symlink_to(source)
    except OSError:
        pytest.skip("This native account cannot create a symlink")
    with pytest.raises(launcher.LauncherError):
        launcher.provider_ca_environment(state, alias)


def test_custom_ca_is_never_inherited_and_only_explicit_runtime_gets_it(
    certificates, monkeypatch
):
    state, source, raw, _server, _ = certificates
    for name in (
        "CODEX_CA_CERTIFICATE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
    ):
        monkeypatch.setenv(name, "unrelated-ambient-value")
    config = {
        "codex_home": str(state / "codex"),
        "owner_id": "test-owner",
        "password_hash": "inert-test-hash",
        "web_port": 15174,
    }
    ordinary = launcher.runtime_environment(state, config)
    assert (
        not {
            "CODEX_CA_CERTIFICATE",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "REQUESTS_CA_BUNDLE",
        }
        & ordinary.keys()
    )
    selected = launcher.runtime_environment(
        state, config, provider_ca_certificate=source
    )
    assert Path(selected["SSL_CERT_FILE"]).read_bytes() == raw
    assert "unrelated-ambient-value" not in repr(selected)
    assert not {"CODEX_CA_CERTIFICATE", "SSL_CERT_FILE"} & launcher.environment().keys()
