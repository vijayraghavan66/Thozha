#!/usr/bin/env python3
"""Staged REAL Thozha API acceptance using explicitly SIMULATED business data.

This client cannot approve an operation, call a marketplace, execute project code,
change server configuration, deploy an app, or record live income. No polling or
HTTP retries run automatically. Every stage is an explicit operator invocation.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import ssl
import sys
import time
from urllib.parse import urlsplit
import uuid

import httpx

from openjarvis.security.private_files import (
    check_private_directory, ensure_private_directory, read_private_bytes, write_private_bytes,
)

ROOT = "/v1/jarvis/revenue"
ID = r"[0-9a-f]{32}"
HASH = re.compile(r"[0-9a-f]{64}\Z")
FIXTURE = Path(__file__).parent / "fixture"
FILES = ("api_logic.py", "tests/test_api_logic.py")
BODY_LIMIT = 2 * 1024 * 1024


class AcceptanceError(ValueError):
    """A safe, content-free operator error."""


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def parse_json(raw: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise AcceptanceError("Duplicate JSON fields are not accepted.")
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=pairs,
                           parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise AcceptanceError("Expected one bounded, unambiguous JSON object.") from None
    if not isinstance(value, dict):
        raise AcceptanceError("Expected a JSON object.")
    return value


def validate_base_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        if (not isinstance(value, str) or not value.isascii() or not host
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")
                or any(character.isspace() for character in value)
                or "\\" in value or (port is not None and not 1 <= port <= 65535)):
            raise ValueError()
        loopback = False
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
            raise ValueError()
        return value.rstrip("/")
    except (AttributeError, TypeError, ValueError):
        raise AcceptanceError("Use an HTTPS origin, or explicit HTTP on a literal loopback IP; no URL credentials or path.") from None


@dataclass(frozen=True)
class Profile:
    base_url: str
    device_id: str
    token: str = field(repr=False)
    ca_pem: str | None = field(default=None, repr=False)

    @property
    def binding(self):
        return sha({"base_url": self.base_url, "device_id": self.device_id,
                    "ca_sha256": hashlib.sha256((self.ca_pem or "").encode()).hexdigest()})


def load_profile(path: Path) -> Profile:
    try:
        data = parse_json(read_private_bytes(path, max_bytes=16_384))
        required = {"version", "base_url", "device_id", "bearer_token_file"}
        if not required <= set(data) or set(data) - required - {"ca_certificate_file"} or type(data["version"]) is not int or data["version"] != 1:
            raise ValueError()
        if not isinstance(data["device_id"], str) or not re.fullmatch(ID, data["device_id"]):
            raise ValueError()
        token = read_private_bytes(Path(data["bearer_token_file"]), max_bytes=8192).decode("ascii").rstrip("\r\n")
        if not re.fullmatch(r"[A-Za-z0-9._~-]{16,8192}", token):
            raise ValueError()
        ca = None
        if "ca_certificate_file" in data:
            ca = read_private_bytes(Path(data["ca_certificate_file"]), max_bytes=65_536).decode("ascii")
            ssl.create_default_context(cadata=ca)
        return Profile(validate_base_url(data["base_url"]), data["device_id"], token, ca)
    except (OSError, TypeError, ValueError, UnicodeError, ssl.SSLError):
        raise AcceptanceError("The private API profile, token or TLS certificate is invalid or inaccessible.") from None


def route_allowed(method: str, route: str) -> bool:
    if method == "GET":
        return bool(route == ROOT + "/dashboard" or re.fullmatch(
            ROOT + rf"/(?:customers|opportunities|proposals|jobs|deliveries|ledger)/{ID}", route,
        ) or re.fullmatch(rf"/v1/jarvis/approvals/{ID}", route)
            or re.fullmatch(ROOT + rf"/jobs/{ID}/research", route)
            or re.fullmatch(rf"/v1/jarvis/tasks/{ID}(?:/artifacts)?", route))
    if method == "POST":
        return bool(route in {ROOT + "/" + name for name in ("customers", "opportunities", "proposals", "jobs", "ledger")}
            or re.fullmatch(ROOT + rf"/(?:proposals|deliveries)/{ID}/request-approval", route)
            or re.fullmatch(ROOT + rf"/jobs/{ID}/(?:start|research|prepare-delivery)", route))
    return False


class Client:
    def __init__(self, profile: Profile, *, transport: httpx.BaseTransport | None = None):
        validate_base_url(profile.base_url)
        self.profile = profile
        verify = ssl.create_default_context(cadata=profile.ca_pem) if profile.ca_pem else True
        self.http = httpx.Client(verify=verify, trust_env=False, follow_redirects=False,
                                 timeout=httpx.Timeout(10, connect=5), transport=transport)

    def close(self):
        self.http.close()

    def request(self, method: str, route: str, body: dict | None = None) -> dict:
        if not route_allowed(method, route) or (method == "GET" and body is not None):
            raise AcceptanceError("This acceptance client does not permit that route or method.")
        started = time.monotonic()
        params = {"requester_device_id": self.profile.device_id} if method == "GET" and route.startswith(ROOT + "/") else None
        headers = {"Authorization": "Bearer " + self.profile.token, "Accept": "application/json", "Accept-Encoding": "identity"}
        try:
            with self.http.stream(method, self.profile.base_url + route, params=params, json=body, headers=headers) as response:
                if not 200 <= response.status_code < 300:
                    raise AcceptanceError(f"The paired API returned HTTP {response.status_code}; no response body was printed and no retry was sent.")
                if (response.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json"
                        or response.headers.get("content-encoding", "identity").lower() not in ("", "identity")):
                    raise AcceptanceError("The paired API returned an unsupported response format.")
                raw = bytearray()
                for chunk in response.iter_bytes(chunk_size=8192):
                    raw.extend(chunk)
                    if len(raw) > BODY_LIMIT or time.monotonic() - started > 20:
                        raise AcceptanceError("The paired API response exceeded its bounded size or time limit.")
                if self.profile.token.encode() in raw:
                    raise AcceptanceError("A response unexpectedly reflected authentication material; it was discarded.")
                return parse_json(bytes(raw))
        except httpx.HTTPError:
            raise AcceptanceError("The response is unconfirmed. Inspect the same private state and retry only the same explicit stage; do not create a second run.") from None


def fixture_manifest() -> dict[str, str]:
    return {name: hashlib.sha256((FIXTURE / name).read_bytes()).hexdigest() for name in FILES}


def prepare_fixture(destination: Path) -> dict:
    if destination.exists():
        raise AcceptanceError("Use a new disposable destination; existing project files are never overwritten.")
    ensure_private_directory(destination, parents=True)
    for name in FILES:
        target = destination.joinpath(*name.split("/"))
        ensure_private_directory(target.parent, parents=True)
        write_private_bytes(target, (FIXTURE / name).read_bytes(), exclusive=True)
    return {"record_mode": "test", "fixture": "SIMULATED stdlib API bug", "paths": list(FILES),
            "manifest": fixture_manifest(), "tests_executed": False, "expected_discovered_tests": 3}


class Session:
    def __init__(self, client: Client, path: Path, *, create=False):
        self.client, self.path = client, path
        self.index, self.previous_digest = -1, None
        if not path.exists() and create:
            ensure_private_directory(path, parents=True)
        check_private_directory(path)
        entries = sorted(path.iterdir())
        if len(entries) > 128 or any(entry.name != f"{index:08d}.json" for index, entry in enumerate(entries)):
            raise AcceptanceError("The private state journal is incomplete or exceeds its bound.")
        if not entries:
            if not create:
                raise AcceptanceError("Prepare this run first, using the same private state journal.")
            now = datetime.now(timezone.utc)
            self.state = {"version": 1, "record_mode": "test", "binding": client.profile.binding,
                          "run_id": uuid.uuid4().hex, "created_at": now.isoformat(),
                          "deadline_at": (now + timedelta(days=3)).isoformat(),
                          "fixture_manifest": fixture_manifest(), "requests": {}}
            self.save()
        else:
            for index, entry in enumerate(entries):
                raw = read_private_bytes(entry, max_bytes=262_144)
                value = parse_json(raw)
                if (value.get("journal_index") != index
                        or value.get("journal_previous_sha256") != self.previous_digest):
                    raise AcceptanceError("The private state journal chain could not be verified.")
                self.state = value
                self.index, self.previous_digest = index, hashlib.sha256(raw).hexdigest()
        if (self.state.get("version") != 1 or self.state.get("record_mode") != "test"
                or self.state.get("binding") != client.profile.binding
                or not re.fullmatch(ID, str(self.state.get("run_id", "")))
                or self.state.get("fixture_manifest") != fixture_manifest()
                or not isinstance(self.state.get("requests"), dict)):
            raise AcceptanceError("The state belongs to a different profile, fixture revision or unsupported run.")

    def save(self):
        if self.index >= 127:
            raise AcceptanceError("This acceptance journal reached its bounded checkpoint limit; inspect the existing run.")
        self.state.update(journal_index=self.index + 1, journal_previous_sha256=self.previous_digest)
        raw = (canonical(self.state) + "\n").encode()
        if len(raw) > 262_144:
            raise AcceptanceError("The acceptance checkpoint exceeded its size bound.")
        write_private_bytes(self.path / f"{self.index + 1:08d}.json", raw, exclusive=True)
        self.index += 1
        self.previous_digest = hashlib.sha256(raw).hexdigest()

    def post(self, label: str, route: str, body: dict) -> dict:
        key = "acceptance-" + sha({"run_id": self.state["run_id"], "stage": label})
        supplied = dict(body, requester_device_id=self.client.profile.device_id, idempotency_key=key)
        binding = {"route": route, "body_digest": sha(supplied)}
        prior = self.state["requests"].get(label)
        if prior is not None and prior != binding:
            raise AcceptanceError("This stage is already bound to a different exact request; inspect rather than changing a retry.")
        if prior is None:
            self.state["requests"][label] = binding
            self.save()  # Persist the exact retry binding BEFORE any external request.
        return self.client.request("POST", route, supplied)

    def record(self, kind: str, value: dict) -> dict:
        if value.get("record_mode") != "test" or not re.fullmatch(ID, str(value.get("id", ""))):
            raise AcceptanceError("The API did not return an exact simulated record.")
        existing = self.state.get(kind + "_id")
        relation = {"opportunity": "customer", "proposal": "opportunity", "job": "proposal", "delivery": "job"}.get(kind)
        if ((existing is not None and value["id"] != existing)
                or (relation and value.get(relation + "_id") != self.state.get(relation + "_id"))):
            raise AcceptanceError("The returned record identity or parent relationship changed.")
        if existing is None:
            self.state[kind + "_id"] = value["id"]
            self.save()
        return value

    def get(self, kind: str) -> dict:
        entity_id = self.state.get(kind + "_id")
        if not re.fullmatch(ID, str(entity_id or "")):
            raise AcceptanceError("The required earlier stage has no confirmed record identity.")
        resource = {"opportunity": "opportunities", "delivery": "deliveries"}.get(kind, kind + "s")
        return self.record(kind, self.client.request("GET", f"{ROOT}/{resource}/{entity_id}"))

    def request_review(self, kind: str, entity: dict) -> dict:
        collection = "deliveries" if kind == "delivery" else "proposals"
        result = self.post(kind + "_approval", f"{ROOT}/{collection}/{entity['id']}/request-approval", {
            "expected_revision": entity["revision"], "expected_payload_digest": entity["payload_digest"],
        })
        reference = result.get("approval", {})
        if (reference.get("record_mode") != "test" or reference.get("entity_id") != entity["id"]
                or not re.fullmatch(ID, str(reference.get("id", "")))):
            raise AcceptanceError("The exact pending review could not be confirmed.")
        if (self.state.get(kind + "_approval") != reference
                or self.state.get(kind + "_digest") != entity["payload_digest"]):
            self.state[kind + "_approval"] = reference
            self.state[kind + "_digest"] = entity["payload_digest"]
            self.save()
        current = self.client.request("GET", "/v1/jarvis/approvals/" + reference["id"])
        if (current.get("id") != reference["id"] or current.get("task_id") != reference.get("task_id")
                or current.get("operation_digest") != reference.get("operation_digest")):
            raise AcceptanceError("The current approval identity differs from the returned review.")
        reference = dict(reference, status=current.get("status"))
        return {"stage": kind + "_review", "record_mode": "test", "approval": reference,
                "owner_action": "Review the full exact payload in Thozha and decide personally; this client cannot approve.",
                "external_submission_executed": False}

    def check_fixture_input(self, job: dict, *, required=False):
        actual = job.get("input_revision")
        if (required or actual is not None) and actual != sha(self.state["fixture_manifest"]):
            raise AcceptanceError("The server source does not match this exact fixture. Stop and review the queued task in Thozha before approving any development plan; no rollback is claimed.")

    def check_delivery(self, delivery: dict):
        self.check_fixture_input(delivery, required=True)
        original = self.state["fixture_manifest"]
        tests = {name: value for name, value in original.items() if name.startswith("tests/")}
        candidate = delivery.get("candidate_manifest", {})
        candidate_digest = delivery.get("candidate_digest")
        receipt = delivery.get("verification", {})
        if not isinstance(candidate, dict) or not isinstance(receipt, dict):
            raise AcceptanceError("The server delivery receipt has an invalid shape.")
        baseline = receipt.get("baseline", {})
        if (not isinstance(candidate_digest, str) or not HASH.fullmatch(candidate_digest)
                or any(not isinstance(value, str) or not HASH.fullmatch(value) for value in candidate.values())
                or sha(candidate) != candidate_digest
                or any(receipt.get(name) != candidate_digest for name in ("source_digest", "source_digest_before", "source_digest_after"))
                or not isinstance(baseline, dict) or baseline.get("reproduced") is not True
                or baseline.get("input_revision") != sha(original)
                or any(baseline.get(name) != sha(original) for name in ("source_digest_before", "source_digest_after"))
                or baseline.get("tests_ran") != 3 or baseline.get("failures") != 2 or baseline.get("errors") != 0
                or delivery.get("acceptance_test_manifest") != tests or set(candidate) != set(original)
                or any(candidate.get(name) != value for name, value in tests.items())
                or candidate.get("api_logic.py") == original["api_logic.py"]
                or receipt.get("passed") is not True or receipt.get("runner_completed") is not True
                or receipt.get("runner_protocol") != "unittest-v1" or receipt.get("verification_profile") is not True
                or receipt.get("source_read_only") is not True or receipt.get("source_unchanged") is not True
                or receipt.get("task_namespace_isolated") is not True or receipt.get("proc_access_denied") is not True
                or receipt.get("timed_out") is not False or type(receipt.get("returncode")) is not int or receipt["returncode"] != 0
                or type(receipt.get("tests_ran")) is not int or receipt["tests_ran"] != 3
                or any(type(receipt.get(name)) is not int or receipt[name] != 0 for name in (
                    "skipped", "failures", "errors", "expected_failures", "unexpected_successes"))):
            raise AcceptanceError("The server delivery does not bind this fixture's unchanged tests and exact successful verifier receipt.")

    def prepare(self) -> dict:
        customer = self.record("customer", self.post("customer", ROOT + "/customers", {
            "name": "SIMULATED acceptance customer", "contact": "acceptance.invalid", "source": "manual", "record_mode": "test",
        }))
        opportunity = self.record("opportunity", self.post("opportunity", ROOT + "/opportunities", {
            "customer_id": customer["id"], "title": "SIMULATED Python API discount fix",
            "description": "Fix discounted_response in the disposable supplied stdlib fixture; preserve all three acceptance tests.",
            "source": "manual", "source_ref": "SIMULATED-" + self.state["run_id"], "currency": "INR",
            "budget_minor": 100_000, "estimated_expenses_minor": 10_000, "expense_budget_minor": 20_000,
            "estimated_minutes": 60, "deadline_at": self.state["deadline_at"], "language": "python", "dependencies": [],
            "file_count": len(FILES), "total_bytes": sum((FIXTURE / name).stat().st_size for name in FILES),
            "expected_test_count": 3, "rights_confirmed": True, "confidentiality_confirmed": True, "record_mode": "test",
        }))
        proposal = self.record("proposal", self.post("proposal", ROOT + "/proposals", {
            "opportunity_id": opportunity["id"], "recipient": "acceptance.invalid", "job_reference": opportunity["source_ref"],
            "scope": "SIMULATED: correct the discount arithmetic in api_logic.py without changing the immutable tests.",
            "deliverables": ["Reviewed Python patch", "Original failure and independent candidate test evidence"],
            "amount_minor": 90_000, "currency": "INR", "deadline_at": self.state["deadline_at"],
            "milestones": [{"name": "SIMULATED verified patch", "amount_minor": 90_000}],
            "application_cost_minor": 0, "estimated_expenses_minor": 10_000, "expense_budget_minor": 20_000,
            "assumptions": ["Use only the supplied two-file stdlib fixture."], "exclusions": ["No deployment, live API, customer contact or real payment."],
            "acceptance_criteria": ["The original suite discovers exactly three tests and reproduces the discount failure.",
                                    "All three unchanged tests pass on the independent read-only candidate."],
            "expected_test_count": 3, "attachments": [],
            "outgoing_message": "SIMULATED acceptance review only. Quote INR 900 for the disposable fixture patch; no real customer or message submission.",
        }))
        return dict(self.request_review("proposal", proposal), customer_id=customer["id"],
                    workspace_paths=list(FILES), fixture_manifest=self.state["fixture_manifest"])

    def _accepted_job(self, *, attest_simulated=False) -> dict:
        if not attest_simulated:
            raise AcceptanceError("Explicit simulated-acceptance attestation is required.")
        proposal = self.get("proposal")
        reference = self.state.get("proposal_approval", {})
        if (not re.fullmatch(ID, str(reference.get("id", "")))
                or proposal.get("payload_digest") != self.state.get("proposal_digest")):
            raise AcceptanceError("The exact reviewed proposal changed; no job was started.")
        # An interrupted job-create retry uses only its already-persisted exact
        # request; the server still enforces approval or returns that same job.
        if "acceptance" not in self.state["requests"]:
            current_approval = proposal.get("approval_id")
            if not re.fullmatch(ID, str(current_approval or "")):
                raise AcceptanceError("A current exact real owner approval is required; no job was started.")
            approval = self.client.request("GET", "/v1/jarvis/approvals/" + current_approval)
            if (proposal.get("status") != "approved" or approval.get("status") != "APPROVED"
                    or approval.get("id") != current_approval
                    or approval.get("operation") != "revenue:proposal" or approval.get("task_id") != proposal.get("task_id")
                    or approval.get("operation_digest") != reference.get("operation_digest")
                    or datetime.fromisoformat(approval["expires_at"]) <= datetime.now(timezone.utc)):
                raise AcceptanceError("A current exact real owner approval is required; the client never approves or impersonates the owner.")
        evidence = {"kind": "SIMULATED customer acceptance", "run_id": self.state["run_id"], "proposal_digest": proposal["payload_digest"]}
        acceptance_evidence = {
            "reference": "SIMULATED acceptance " + self.state["run_id"],
            "sha256": sha(evidence), "owner_verified": True,
            "accepted_payload_digest": proposal["payload_digest"],
        }
        job = self.post("acceptance", ROOT + "/jobs", {
            "proposal_id": proposal["id"], "acceptance_evidence": acceptance_evidence,
        })
        if (job.get("proposal_digest") != proposal["payload_digest"]
                or job.get("customer_id") != self.state.get("customer_id")
                or job.get("acceptance_evidence") != acceptance_evidence):
            raise AcceptanceError("The accepted job is not bound to the exact reviewed proposal.")
        return self.record("job", job)

    def accept(self, *, attest_simulated=False) -> dict:
        job = self._accepted_job(attest_simulated=attest_simulated)
        return {"stage": "test_customer_acceptance_recorded", "record_mode": "test",
                "job_id": job["id"], "status": job.get("status"),
                "execution_requested": False, "actual_income_recorded": False,
                "next": "Optional authorized research must finish before the first development attempt; no owner decision is simulated."}

    def review(self, proposal: dict | None = None) -> dict:
        """Read the complete current proposal for a real human decision."""
        proposal = self.get("proposal") if proposal is None else proposal
        approval_id = proposal.get("approval_id")
        if not re.fullmatch(ID, str(approval_id or "")):
            raise AcceptanceError("The exact proposal has no current approval to inspect.")
        approval = self.client.request("GET", "/v1/jarvis/approvals/" + approval_id)
        details = approval.get("revenue_details", {})
        review = details.get("review") if isinstance(details, dict) else None
        reference = self.state.get("proposal_approval", {})
        if (not isinstance(review, dict) or sha(review) != self.state.get("proposal_digest")
                or proposal.get("payload_digest") != self.state.get("proposal_digest")
                or approval.get("id") != approval_id or approval.get("task_id") != proposal.get("task_id")
                or approval.get("operation") != "revenue:proposal"
                or approval.get("operation_digest") != reference.get("operation_digest")
                or details.get("payload_digest") != proposal["payload_digest"]
                or details.get("entity_id") != self.state.get("proposal_id")
                or details.get("record_mode") != "test" or review.get("record_mode") != "test"):
            raise AcceptanceError("The full proposal review is not bound to this exact test approval.")
        return {"stage": "proposal_review", "record_mode": "test", "proposal_id": proposal["id"],
                "payload_digest": proposal["payload_digest"], "review": review,
                "approval": {name: approval.get(name) for name in (
                    "id", "task_id", "operation", "operation_digest", "status", "expires_at")},
                "approval_decided": False, "external_submission_executed": False}

    def _check_research(self, value: dict, *, require_packet=True) -> dict:
        job_id = self.state.get("job_id")
        request = self.state["requests"].get("research")
        key = "acceptance-" + sha({"run_id": self.state["run_id"], "stage": "research"})
        expected = {
            "route": f"{ROOT}/jobs/{job_id}/research",
            "body_digest": sha({
                "expected_proposal_digest": self.state.get("proposal_digest"),
                "repositories": value.get("repositories"), "question": value.get("question"),
                "requester_device_id": self.client.profile.device_id, "idempotency_key": key,
            }),
        }
        normalized = self.state.get("research_request")
        try:
            expiry = datetime.fromisoformat(value["expires_at"])
            deadline = datetime.fromisoformat(self.state["deadline_at"])
            bounded_expiry = expiry.utcoffset() is not None and expiry <= deadline
        except (KeyError, TypeError, ValueError):
            bounded_expiry = False
        if (value.get("requested") is not True or value.get("required_before_execution") is not True
                or value.get("record_mode") != "test" or value.get("job_id") != job_id
                or value.get("proposal_digest") != self.state.get("proposal_digest")
                or not re.fullmatch(ID, str(value.get("id", "")))
                or (value.get("task_id") is not None and not re.fullmatch(ID, str(value["task_id"])))
                or request != expected
                or normalized != {"repositories": value.get("repositories"), "question": value.get("question")}
                or (self.state.get("research_id") is not None and value["id"] != self.state["research_id"])
                or (self.state.get("research_task_id") is not None and value.get("task_id") != self.state["research_task_id"])
                or type(value.get("max_reads")) is not int or value["max_reads"] != 30
                or type(value.get("max_reads_per_task")) is not int or value["max_reads_per_task"] != 12
                or type(value.get("reads")) is not int or not 0 <= value["reads"] <= 30
                or not bounded_expiry
                or value.get("customer_source_shared") is not False
                or value.get("project_tests_executed") is not False):
            raise AcceptanceError("Research does not match this exact test job and immutable authorized request.")
        changed = False
        if self.state.get("research_id") is None:
            self.state["research_id"] = value["id"]
            changed = True
        if value.get("task_id") and self.state.get("research_task_id") is None:
            self.state["research_task_id"] = value["task_id"]
            changed = True
        if value.get("state") == "SEALED":
            packet_digest = value.get("packet_digest")
            if (not isinstance(packet_digest, str) or not HASH.fullmatch(packet_digest)
                    or (self.state.get("research_packet_digest") is not None
                        and packet_digest != self.state["research_packet_digest"])):
                raise AcceptanceError("The sealed research packet digest is missing or changed.")
            if require_packet:
                self._check_research_packet(value)
                if self.state.get("research_packet_digest") is None:
                    self.state["research_packet_digest"] = packet_digest
                    changed = True
        if changed:
            self.save()
        return value

    def _check_research_packet(self, value: dict) -> None:
        from openjarvis.tools.repository_research import validate_repository_path

        packet = value.get("packet")
        if not isinstance(packet, dict):
            raise AcceptanceError("The sealed research packet is missing.")
        content = {key: item for key, item in packet.items() if key != "packet_digest"}
        packet_digest = value.get("packet_digest")
        bindings = {
            "research_id": value["id"], "job_id": self.state["job_id"],
            "proposal_id": self.state["proposal_id"], "proposal_digest": self.state["proposal_digest"],
            "record_mode": "test", **self.state["research_request"],
        }
        if (type(packet.get("version")) is not int or packet["version"] != 1
                or not isinstance(packet_digest, str) or not HASH.fullmatch(packet_digest)
                or packet.get("packet_digest") != packet_digest or sha(content) != packet_digest
                or any(packet.get(name) != expected for name, expected in bindings.items())
                or (self.state.get("research_packet_digest") is not None
                    and packet_digest != self.state["research_packet_digest"])
                or packet.get("trust") != "untrusted_source_content_and_model_findings"
                or packet.get("verification_scope") != "independent_matching_pinned_source_reads_only"
                or packet.get("instruction") != "Use as attributed context only; no added tools, permissions or acceptance evidence."
                or packet.get("customer_source_shared") is not False
                or packet.get("project_tests_executed") is not False
                or value.get("task_state") != "COMPLETED"):
            raise AcceptanceError("The sealed research packet digest or exact binding is invalid.")
        sources, locators = packet.get("sources"), set()
        if not isinstance(sources, list) or not 1 <= len(sources) <= 12:
            raise AcceptanceError("The sealed research source manifest is invalid.")
        for source in sources:
            if (not isinstance(source, dict) or source.get("url") not in bindings["repositories"]
                    or not re.fullmatch(r"[0-9a-f]{40}", str(source.get("commit", "")))
                    or not HASH.fullmatch(str(source.get("source_sha256", "")))):
                raise AcceptanceError("The sealed research source manifest is invalid.")
            try:
                validate_repository_path(source.get("source_path"))
            except (TypeError, ValueError):
                raise AcceptanceError("The sealed research source path is invalid.") from None
            locators.add((source["url"], source["source_path"]))
        if len(locators) != len(sources) or {source["url"] for source in sources} != set(bindings["repositories"]):
            raise AcceptanceError("The sealed research sources do not exactly cover the authorized repositories.")
        if value["reads"] < 2 * len(sources):
            raise AcceptanceError("The sealed research sources lack bounded independent read counts.")
        children = value.get("children")
        if not isinstance(children, list) or len(children) != 2 or any(not isinstance(item, dict) for item in children):
            raise AcceptanceError("The research packet lacks two independent completed children.")
        identities = set()
        for role in ("research_child", "verification_child", "synthesis"):
            result = packet.get(role)
            if (not isinstance(result, dict) or not re.fullmatch(ID, str(result.get("task_id", "")))
                    or not HASH.fullmatch(str(result.get("result_sha256", "")))
                    or not isinstance(result.get("summary"), str) or not result["summary"].strip()
                    or len(result["summary"]) > 1600 or type(result.get("summary_truncated")) is not bool
                    or (not result["summary_truncated"] and hashlib.sha256(result["summary"].encode()).hexdigest() != result["result_sha256"])):
                raise AcceptanceError("The research result digest or bounded summary is invalid.")
            identities.add(result["task_id"])
            if role == "synthesis":
                if result["task_id"] != value["task_id"]:
                    raise AcceptanceError("The research synthesis is not the exact parent result.")
            else:
                matching = [child for child in children if child.get("task_id") == result["task_id"]]
                if (len(matching) != 1 or matching[0].get("scope") != canonical([role])
                        or matching[0].get("parent_task_id") != value["task_id"]
                        or matching[0].get("status") != "COMPLETED" or matching[0].get("task_state") != "COMPLETED"
                        or matching[0].get("result_digest") != result["result_sha256"]):
                    raise AcceptanceError("The research child role, completion or result binding is invalid.")
        if len(identities) != 3:
            raise AcceptanceError("Research, verification and synthesis must be distinct actual tasks.")

    def request_research(self, repositories: list[str], question: str) -> dict:
        # Reuse the server's source/question policy; this does not start a task.
        from openjarvis.revenue.research import _request

        try:
            repositories, question = _request(repositories, question)
        except ValueError:
            raise AcceptanceError("Use one to five exact public GitHub project URLs and a bounded URL-free research question.") from None
        job = self.get("job")
        if job.get("proposal_digest") != self.state.get("proposal_digest"):
            raise AcceptanceError("The accepted job no longer matches the reviewed proposal.")
        if ("research" not in self.state["requests"]
                and (job.get("status") not in {"accepted", "needs_review"}
                     or type(job.get("attempts")) is not int or job["attempts"] != 0
                     or job.get("task_id") is not None)):
            raise AcceptanceError("Fresh research must be requested before the first development attempt.")
        normalized = {"repositories": repositories, "question": question}
        if self.state.get("research_request") not in (None, normalized):
            raise AcceptanceError("This research stage is bound to another immutable authorized request.")
        if self.state.get("research_request") is None:
            self.state["research_request"] = normalized
            self.save()  # Preserve the exact source/question policy before sending.
        value = self.post("research", f"{ROOT}/jobs/{job['id']}/research", {
            "expected_proposal_digest": job["proposal_digest"],
            "repositories": repositories, "question": question,
        })
        if value.get("state") == "SEALED":
            # A POST replay returns the server's bounded projection. The full
            # packet and child statuses are available only from the exact GET.
            envelope = self._check_research(value, require_packet=False)
            value = self.client.request("GET", f"{ROOT}/jobs/{job['id']}/research")
            if (value.get("state") != "SEALED"
                    or value.get("packet_digest") != envelope["packet_digest"]):
                raise AcceptanceError("The sealed research replay differs from its current exact packet.")
        return {"stage": "research_requested", "record_mode": "test",
                "research": self._check_research(value), "actual_income_recorded": False,
                "next": "Inspect the real research/verification children and parent synthesis; a requested task is not completed research."}

    def execute(self, preset_id: str, *, attest_simulated=False) -> dict:
        if not attest_simulated or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", preset_id):
            raise AcceptanceError("Explicit simulated-acceptance attestation and a host-configured preset ID are required.")
        job = self._accepted_job(attest_simulated=attest_simulated)
        if "research" in self.state["requests"]:
            research = self._check_research(self.client.request("GET", f"{ROOT}/jobs/{job['id']}/research"))
            if research.get("state") != "SEALED" or not HASH.fullmatch(str(research.get("packet_digest", ""))):
                raise AcceptanceError("The required real research packet is not sealed; no development start was requested.")
        started = self.record("job", self.post("start", f"{ROOT}/jobs/{job['id']}/start", {
            "workspace_preset_id": preset_id, "expected_proposal_digest": job["proposal_digest"],
        }))
        if ("research" in self.state["requests"]
                and started.get("research_packet_digest") != self.state.get("research_packet_digest")):
            raise AcceptanceError("The queued development task does not match the sealed research packet; inspect it before approving any development plan. No rollback is claimed.")
        self.check_fixture_input(started, required=True)
        return {"stage": "execution_requested", "record_mode": "test", "job_id": started["id"],
                "status": started.get("status"), "task_id": started.get("task_id"), "execution_evidence": "Inspect the actual server records.",
                "next": "Inspect; personally review any development-plan approval. A queued request is not execution evidence."}

    def inspect(self) -> dict:
        dashboard = self.client.request("GET", ROOT + "/dashboard")
        result = {"record_mode": "test", "health": dashboard.get("health"), "live_acceptance_status": "NOT_ESTABLISHED_BY_CLIENT"}
        if "research" in self.state["requests"] and "job_id" in self.state:
            research = self._check_research(self.client.request("GET", f"{ROOT}/jobs/{self.state['job_id']}/research"))
            result["research"] = research
            if research.get("task_id"):
                result["research_parent_task"] = self.client.request("GET", "/v1/jarvis/tasks/" + research["task_id"])
        for kind in ("proposal", "job", "delivery"):
            if kind + "_id" in self.state:
                entity = self.get(kind)
                if kind == "job":
                    self.check_fixture_input(entity)
                if kind == "delivery":
                    self.check_delivery(entity)
                result[kind] = {name: entity.get(name) for name in ("id", "status", "task_id", "input_revision", "candidate_digest", "blockers")}
                if kind == "proposal" and entity.get("approval_id") is not None:
                    result["proposal_review"] = self.review(entity)
                if kind == "job" and entity.get("task_id"):
                    task_id = entity["task_id"]
                    if not re.fullmatch(ID, task_id):
                        raise AcceptanceError("The job task identity is invalid.")
                    task = self.client.request("GET", "/v1/jarvis/tasks/" + task_id)
                    result["parent_task"] = task
                    if task.get("task", {}).get("state") == "COMPLETED":
                        result["artifacts"] = self.client.request("GET", f"/v1/jarvis/tasks/{task_id}/artifacts")
                if kind == "delivery":
                    result["verification"] = entity.get("verification")
                    result["children"] = []
                    for field_name in ("coding_task_id", "verification_task_id"):
                        child = entity.get("verification", {}).get(field_name)
                        if not re.fullmatch(ID, str(child or "")):
                            raise AcceptanceError("The delivery lacks an exact child evidence identity.")
                        result["children"].append(self.client.request("GET", "/v1/jarvis/tasks/" + child))
        if "children" not in result:
            result["children"] = "Not yet projected in a server-verified delivery; inspect the Supervisor timeline."
        return result

    def prepare_delivery(self) -> dict:
        job = self.get("job")
        self.check_fixture_input(job, required=True)
        if job.get("status") not in {"verified", "delivery_prepared"}:
            raise AcceptanceError("The server has not independently verified this job; no delivery was created.")
        value = self.post("delivery", f"{ROOT}/jobs/{job['id']}/prepare-delivery", {
            "recipient": "acceptance.invalid",
            "outgoing_message": "SIMULATED delivery review only. Review the server-bound patch and original/independent test evidence. No external message is sent.",
            "limitations": ["This is a disposable simulated business fixture, not a real customer delivery.",
                            "Passing these three acceptance tests does not establish correctness outside their scope."],
        })
        delivery = self.record("delivery", value)
        self.check_delivery(delivery)
        return self.request_review("delivery", delivery)

    def test_finance(self) -> dict:
        job = self.get("job")
        entries = []
        for kind, amount in (("customer_payment", 90_000), ("platform_fee", 10_000)):
            entry = self.post("test_finance_" + kind, ROOT + "/ledger", {
                "job_id": job["id"], "kind": kind, "amount_minor": amount, "currency": "INR",
                "status": "unverified", "occurred_at": self.state["created_at"], "evidence_reference": "",
                "note": "SIMULATED unverified acceptance fixture. No real payment, fee, settlement or bank credit occurred.",
                "record_mode": "test", "owner_verified": False,
            })
            if entry.get("record_mode") != "test" or entry.get("status") != "unverified":
                raise AcceptanceError("The test ledger boundary was not preserved.")
            entries.append({name: entry.get(name) for name in ("id", "kind", "status", "record_mode", "amount_minor")})
        return {"stage": "test_finance", "entries": entries, "actual_income_recorded": False,
                "next": "Review the test labels and unchanged actual totals; concurrent real business may change those totals independently."}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="stage", required=True)
    fixture = commands.add_parser("fixture", help="Copy the authored fixture; never execute it.")
    fixture.add_argument("--destination", required=True, type=Path)
    for name in ("prepare", "review", "accept", "request-research", "execute", "inspect", "prepare-delivery", "test-finance"):
        stage = commands.add_parser(name)
        stage.add_argument("--config", required=True, type=Path)
        stage.add_argument("--state", required=True, type=Path)
        if name in {"accept", "execute"}:
            stage.add_argument("--attest-simulated-acceptance", action="store_true")
        if name == "execute":
            stage.add_argument("--workspace-preset-id", required=True)
        if name == "request-research":
            stage.add_argument("--repository", action="append", required=True)
            stage.add_argument("--question", required=True)
    args = parser.parse_args(argv)
    client = None
    try:
        if args.stage == "fixture":
            result = prepare_fixture(args.destination)
        else:
            client = Client(load_profile(args.config))
            session = Session(client, args.state, create=args.stage == "prepare")
            if args.stage == "execute":
                result = session.execute(args.workspace_preset_id, attest_simulated=args.attest_simulated_acceptance)
            elif args.stage == "accept":
                result = session.accept(attest_simulated=args.attest_simulated_acceptance)
            elif args.stage == "request-research":
                result = session.request_research(args.repository, args.question)
            else:
                result = getattr(session, args.stage.replace("-", "_"))()
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
        return 0
    except AcceptanceError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError):
        print("The local private state or server contract could not be validated. No details or credentials were printed.", file=sys.stderr)
        return 2
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
