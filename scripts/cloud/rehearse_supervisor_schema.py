#!/usr/bin/env python3
"""Rehearse the Supervisor schema upgrade using synthetic baseline data only.

No existing runtime database is accepted as input. The baseline checkout must
be explicitly supplied, and all generated databases are removed on completion.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "openjarvis" / "src"))

BASELINE_SEED = """
import sys
from openjarvis.tasks.supervisor import SupervisorStore
store = SupervisorStore(sys.argv[1], run_recovery=False)
task = store.create_link_task(
    'Synthetic schema rehearsal task', capability_scope=['read_only'],
    idempotency_key='schema-rehearsal-task-0001', owner_actor='device:' + 'a' * 32,
)
store.start_link_task(
    task['task_id'], objective_digest=task['objective_digest'],
    objective_text_digest=task['objective_digest'], capability_scope=['read_only'],
    idempotency_key=task['idempotency_key'],
)
inert = store.create_task('Synthetic unexecuted approval')
store.transition(inert, 'RUNNING')
store.create_approval(inert, 'fixture:inert', 'fixture', {'synthetic': True},
                      'Rehearsal only; never dispatched')
store.close()
"""


def quoted(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def snapshot(connection, layout=None):
    if layout is None:
        layout = {}
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for (table,) in tables:
            layout[table] = [
                row[1]
                for row in connection.execute(f"PRAGMA table_info({quoted(table)})")
            ]
    rows = {}
    for table, columns in layout.items():
        selection = ",".join(quoted(column) for column in columns)
        values = connection.execute(
            f"SELECT {selection} FROM {quoted(table)}"
        ).fetchall()
        rows[table] = sorted(json.dumps(row, default=str) for row in values)
    return layout, rows


def main():
    from openjarvis.tasks.supervisor import SupervisorStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-root", required=True, type=Path)
    args = parser.parse_args()
    baseline = args.baseline_root.resolve(strict=True)
    source = baseline / "openjarvis" / "src"
    if not (source / "openjarvis" / "tasks" / "supervisor.py").is_file():
        parser.error("baseline must be a Thozha monorepo checkout")
    with tempfile.TemporaryDirectory(prefix="thozha-schema-rehearsal-") as directory:
        root = Path(directory)
        original = root / "baseline.db"
        migrated = root / "migrated.db"
        environment = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "SYSTEMROOT", "TMP", "TEMP", "TMPDIR", "LANG"}
        }
        environment.update(
            OPENJARVIS_HOME=str(root / "synthetic-home"),
            PYTHONPATH=str(source),
            OPENJARVIS_NO_UPDATE_CHECK="1",
        )
        subprocess.run(
            [sys.executable, "-c", BASELINE_SEED, str(original)],
            cwd=baseline,
            env=environment,
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        )
        original_hash = hashlib.sha256(original.read_bytes()).hexdigest()
        with sqlite3.connect(original.as_uri() + "?mode=ro", uri=True) as before:
            layout, before_rows = snapshot(before)
            with sqlite3.connect(migrated) as destination:
                before.backup(destination)
        store = SupervisorStore(str(migrated), run_recovery=False)
        store.close()
        with sqlite3.connect(migrated) as after:
            _, after_rows = snapshot(after, layout)
            after_layout, _ = snapshot(after)
            integrity = after.execute("PRAGMA integrity_check").fetchone()[0]
        preserved = before_rows == after_rows
        original_unchanged = (
            original_hash == hashlib.sha256(original.read_bytes()).hexdigest()
        )
        report = {
            "scope": "synthetic_baseline_supervisor_schema_upgrade",
            "original_rows_preserved": preserved,
            "original_database_unchanged": original_unchanged,
            "integrity_check": integrity,
            "original_table_row_counts": {
                table: len(rows) for table, rows in before_rows.items()
            },
            "added_tables": sorted(set(after_layout) - set(layout)),
            "recovery_executed": False,
            "production_data_used": False,
        }
        print(json.dumps(report, indent=2))
        if not preserved or not original_unchanged or integrity != "ok":
            raise SystemExit(1)


if __name__ == "__main__":
    main()
