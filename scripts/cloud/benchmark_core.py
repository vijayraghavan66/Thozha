#!/usr/bin/env python3
"""Measure local Supervisor overhead without models, credentials, or native input.

Run with the backend virtualenv. All database/workspace data is synthetic and
temporary. Timings describe this machine, not end-to-end inference or a desktop.
"""

from __future__ import annotations

import json
import math
import platform
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "openjarvis" / "src"))
sys.path.insert(0, str(ROOT / "jarvis-link" / "host" / "src"))

from openjarvis.server.thozha_web_supervisor import _safe_event
from openjarvis.tasks.supervisor import SupervisorStore, link_task_title
from openjarvis.tasks.task_workspace import TaskWorkspace


def measured(count, call):
    samples = []
    for index in range(count):
        started = time.perf_counter_ns()
        call(index)
        samples.append((time.perf_counter_ns() - started) / 1_000_000)
    ordered = sorted(samples)
    return {
        "samples": count,
        "median_ms": round(statistics.median(samples), 4),
        "p95_ms": round(ordered[math.ceil(count * 0.95) - 1], 4),
        "maximum_ms": round(max(samples), 4),
    }


def main():
    measurements = {}
    with tempfile.TemporaryDirectory(prefix="thozha-core-benchmark-") as directory:
        root = Path(directory)
        store = SupervisorStore(str(root / "supervisor.db"), run_recovery=False)
        try:
            active = []

            def create_and_start(_):
                task = store.create_link_task(
                    "Summarize the synthetic benchmark context",
                    capability_scope=["read_only"],
                    idempotency_key="benchmark-" + uuid.uuid4().hex,
                    owner_actor="device:" + "a" * 32,
                )
                store.start_link_task(
                    task["task_id"],
                    objective_digest=task["objective_digest"],
                    objective_text_digest=task["objective_digest"],
                    capability_scope=["read_only"],
                    idempotency_key=task["idempotency_key"],
                )
                active.append(task["task_id"])

            measurements["task_create_and_claim"] = measured(100, create_and_start)
            task_id = active[0]
            measurements["durable_activity_write"] = measured(
                300,
                lambda index: store.record_event(
                    task_id, "benchmark.sample", {"sample_index": index}
                ),
            )
            measurements["activity_read_200_records"] = measured(
                200, lambda _: store.events_after(task_id, 0, 200)
            )
            events = store.events_after(task_id, 0, 200)
            measurements["activity_project_and_encode_200_records"] = measured(
                200,
                lambda _: json.dumps(
                    [_safe_event(event, task_id=task_id) for event in events]
                ),
            )
            measurements["private_analysis_workspace_create"] = measured(
                100,
                lambda _: TaskWorkspace(uuid.uuid4().hex).ensure_agent_analysis_dir(
                    root / "task-workspaces"
                ),
            )
            measurements["deterministic_conversation_title"] = measured(
                1000,
                lambda _: link_task_title("Fix the parser and verify the unit tests"),
            )
        finally:
            store.close()
    print(
        json.dumps(
            {
                "schema_version": 1,
                "scope": "synthetic_local_core_overhead",
                "platform": platform.system(),
                "architecture": platform.machine(),
                "python": platform.python_version(),
                "clock": "perf_counter_ns",
                "model_calls": 0,
                "network_requests": 0,
                "native_input_actions": 0,
                "measurements": measurements,
                "limitations": [
                    "Single-process local SQLite and filesystem microbenchmark.",
                    "No model initialization, inference, token latency, or HTTP/SSE transport measured.",
                    "No desktop, Android, real-worker startup, or cross-platform comparison measured.",
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
