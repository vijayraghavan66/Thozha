"""Deterministic feasibility rules; a model's confidence grants no authority."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

SERVICE = {
    "id": "python-api-bugfix-v1",
    "name": "Small, reproducible Python/API bug fixes",
    "currency": "INR",
    "weekly_target_minor": 200_000,
    "minimum_profit_minor": 50_000,
    "max_files": 24,
    "max_file_bytes": 65_536,
    "max_total_bytes": 262_144,
    "max_duration_seconds": 1800,
    "max_test_seconds": 120,
    "max_repair_attempts": 2,
    "max_writes": 8,
    "max_test_runs": 4,
    "max_estimated_minutes": 120,
    "minimum_hourly_profit_minor": 25_000,
    "test_command": "unittest-tests",
    "dependencies": ["Python standard library"],
    "limitations": [
        "Only Python standard-library code and isolated API business logic are supported initially.",
        "Existing tests/test_*.py and explicit acceptance criteria are required; discovery count must match exactly.",
        "No live APIs, customer credentials, package installation, production deployment, databases or unrestricted shell.",
        "No JavaScript, Java, frontend, security testing or requests outside this validated service.",
        "Only owner-authorized customer files are copied; each attempt gets a private task workspace.",
        "Confirmed records use owner-verified evidence; provider reconciliation is not automatically connected.",
        "INR quotes only; foreign-currency conversion needs a separately reviewed implementation.",
        "Live execution requires the authenticated Codex runtime and the approved isolated Linux worker.",
    ],
}


def assess(opportunity: dict, *, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    reasons = []
    if opportunity["language"].lower() != "python":
        reasons.append("Only Python is supported by this execution profile.")
    if opportunity["dependencies"] and any(
        dep.lower() not in {"stdlib", "python standard library", "standard library"}
        for dep in opportunity["dependencies"]
    ):
        reasons.append("Third-party dependencies have no approved isolated installation path.")
    if opportunity["file_count"] > SERVICE["max_files"] or opportunity["total_bytes"] > SERVICE["max_total_bytes"]:
        reasons.append("The selected project exceeds the service size limit.")
    if not opportunity["rights_confirmed"] or not opportunity["confidentiality_confirmed"]:
        reasons.append("Customer authorization and confidentiality boundaries need owner review.")
    if opportunity["estimated_minutes"] > SERVICE["max_estimated_minutes"]:
        reasons.append("Estimated effort exceeds two hours.")
    margin = opportunity["budget_minor"] - opportunity["expense_budget_minor"]
    if opportunity["estimated_expenses_minor"] > opportunity["expense_budget_minor"]:
        reasons.append("Estimated expenses exceed the expense budget.")
    if margin < SERVICE["minimum_profit_minor"]:
        reasons.append("Budget leaves less than INR 500 after the expense budget.")
    if margin * 60 < opportunity["estimated_minutes"] * SERVICE["minimum_hourly_profit_minor"]:
        reasons.append("Estimated hourly profit is below INR 250.")
    deadline = datetime.fromisoformat(opportunity["deadline_at"])
    if deadline < now + timedelta(hours=24):
        reasons.append("At least 24 hours are required for implementation, review and delivery.")
    # Rank compatibility/effort/margin only. No demographic or customer profiling.
    score = max(0, min(100, 70 + min(20, margin // 10_000) - opportunity["estimated_minutes"] // 12))
    if reasons:
        score = min(score, 30)
    return {"eligible": not reasons, "score": score, "reasons": reasons,
            "forecast_profit_minor": opportunity["budget_minor"] - opportunity["estimated_expenses_minor"]}
