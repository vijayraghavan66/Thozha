# Thozha staging reconciliation and rollback

## Cloud continuation note (2026-12-05)

The observations below were recorded by the earlier Mac integration work.
The cloud continuation did not access that production checkout, its processes,
credentials, or databases, and has not revalidated the recorded PID or dirty
file list. Current cloud source is on `codex/cloud-development`, based on
`12f64d3a0d1d9e289bf9111a0b0354e5acc30f79`. Use
[CLOUD_LOCAL_ACCEPTANCE.md](CLOUD_LOCAL_ACCEPTANCE.md) and
[CLOUD_DEVELOPMENT_EVIDENCE.md](CLOUD_DEVELOPMENT_EVIDENCE.md) for the new
synthetic migration rehearsal, child implementations, and current test results.
The earlier missing-child and broad-test statements remain historical below.

## Earlier Mac staging record

Status: preparation only; production remains unchanged.  
Development branch: `feature/native-mac-computer-control` at `966417699a9c129fa1481e33c73feacc2210efe2`.
Integration branch: `codex/production-integration` (isolated worktree at the same verified base).

## Production checkout observed read-only

- Checkout: `/Users/vijay-25589/.openjarvis/src`
- Branch: `main`, HEAD `298d8d8393560fc06aea3a82ef5bbacff57681ea`
- Git relation: 68 commits ahead of `origin/main`; 0 behind.
- Worktree is dirty. Modified files: `frontend/package-lock.json`, `frontend/package.json`, `frontend/src/lib/api.ts`, `frontend/src/lib/tts.ts`, `frontend/src/pages/SettingsPage.tsx`, `src/openjarvis/cli/ask.py`, `src/openjarvis/intelligence/model_catalog.py`, `src/openjarvis/server/agent_manager_routes.py`, `src/openjarvis/server/auth_middleware.py`, `tests/agents/test_native_openhands.py`, `tests/agents/test_native_react.py`, `tests/agents/test_orchestrator.py`, `tests/cli/test_skill_run_security.py`. Untracked paths: `docs/companion-gateway.md`, `tests/fixtures/pairing_invitation_vector.test.json`, `tests/server/test_development_scope.py`, `tests/test_pairing_canonical_vector.py`, `tests/test_supervisor_api.py`, `tests/test_supervisor_boundary.py`, `tests/test_supervisor_policy_adversarial.py`.
- Running service observed: PID 2624, command `/Users/vijay-25589/.openjarvis/src/.venv/bin/jarvis serve --host 127.0.0.1 --port 8000`.
- No deployment, production source change, production database write, configuration read, or process restart was performed. A later protected staging rehearsal used SQLite's read-only backup API; see “Latest isolated verification.”

The dirty production changes and the 68 local commits have not been reconciled with the feature branch. A deployment must not use a blanket reset, checkout, cherry-pick, or directory replacement against this tree.

## Proposed isolated staging sequence

1. Create a new staging checkout from a reviewed commit and a separate runtime root using `OPENJARVIS_HOME`; do not point staging at `~/.openjarvis` or the live checkout.
2. Reconcile the production-only commits and every dirty path in a review branch. Record whether each change is retained, ported, superseded, or intentionally left local. Do not infer that a file is disposable because it is untracked.
3. Build a staging environment from the resulting reviewed commit. Use separate ports, Web owner/session credentials, pairing identity, supervisor database, task artifacts, traces, caches, and Codex home. Do not copy production auth files or device pairing state.
4. Start only the staging service. Verify health, login/CSRF/origin protections, owner isolation, task creation, cancellation, progress SSE, approval consumption, child synthesis, artifact integrity, security regressions, and one end-to-end Web workflow.
5. Before any future production cutover, obtain explicit owner approval. Prepare a database inventory and a verified SQLite backup of every persistent database under the configured runtime root. Record file hashes, schema versions, row counts for task/conversation/approval tables, and a restore test in staging. Keep credentials and device tokens out of the backup report.
6. Cut over only during an approved maintenance window, with an identified service manager, old executable path, new executable path, runtime root, and restore owner recorded in the release plan. The current process being parented by PID 1 is not enough evidence to infer its service manager.

## Data-preservation checks for staging

- `get_config_dir()` resolves to `$OPENJARVIS_HOME`, then `$XDG_DATA_HOME/openjarvis`, then `~/.openjarvis`. Staging must set an explicit private runtime root before importing OpenJarvis modules.
- Inventory database filenames and schema versions from application configuration; do not discover them by dumping table contents.
- For each SQLite database, use SQLite’s online backup API, hash the backup, open it in a separate staging root, and compare schema version plus table row counts. Test restore by opening a disposable copy and running the normal migration path there.
- Verify staged task history, conversations, approval state, artifacts and user sessions using sanitized counts and task IDs. Never include token values or message contents in release evidence.
- Preserve the original runtime root and its owner-only permissions. Do not run migrations against it during a staging rehearsal.

## Rollback plan

1. Stop accepting new requests only after an approved cutover begins; record the final task IDs and allow active tasks to reach a safe terminal state.
2. If health, authentication, task ownership, task recovery, or database checks fail, switch the service back to the recorded prior executable and prior launch configuration.
3. Restore a database only when the new version changed its schema or data and the rollback rehearsal proves that restore path. Otherwise keep the runtime root intact and roll back code only.
4. Verify the prior service health, authentication, active pairing count, recent task state counts, and Telegram route with read-only checks.
5. Preserve both the failed release and the backup for investigation; do not delete state to make the rollback appear clean.

## Blockers before a production plan can be approved

- The 68-commit divergence and listed dirty/untracked changes need owner-approved reconciliation.
- The production service manager and exact runtime database inventory have not been inspected, to avoid touching live state.
- The current feature branch still lacks separate coding, verification, and computer child roles, and real native overlay display acceptance has not been done.
- The latest broad safe backend run has 56 failures that reproduce on the clean development baseline; these need a separately scoped product/test-maintenance pass before release qualification.

No production release is ready from this checkpoint.

## Latest isolated verification (2026-12-05)

- Production was re-inspected read-only. It remains at `298d8d8393560fc06aea3a82ef5bbacff57681ea`, 68 commits ahead of `origin/main`, with 13 modified tracked files and 7 untracked files. The `jarvis serve` process remains PID 2624 listening on loopback port 8000. None of its state was changed.
- The Thozha feature branch and OpenJarvis production checkout cannot resolve one another's commit IDs locally and use different Git remotes. Reconciliation must be source-level and reviewed; direct merge/cherry-pick assumptions are unsafe. A separate `codex/production-integration` worktree was created from verified Thozha commit `96641769`.
- A disposable owner-only staging directory received SQLite online backups of `supervisor.db`, `thozha_web_conversations.db`, `thozha_web_memory.db`, `thozha_web_sessions.db`, and `artifact_store.sqlite3`. The Thozha constructors initialized only those staging copies; all original table row counts were preserved and all five passed `PRAGMA integrity_check`. The Supervisor schema added three tables. Staging copies were deleted after rehearsal; production database and WAL files were unchanged. The artifact store's normal retention cleanup was frozen for this schema-only rehearsal so expired records would not obscure migration row-preservation results.
- Web dependencies were absent in the new worktree. After `npm ci` and `npm run build`, Vitest passed **70/70** (2.49s) and Playwright passed **48/48** (180.8s, one worker). The four fixture servers listened on ports 45837–45838 and 45933–45934 and were shut down by Playwright. The build generated the previously absent `web/dist`. This proves the clean-worktree setup once dependencies and build output exist; it does not establish the cause of every earlier preview startup stall.
- The Playwright fixture reported frame interval p95 around **16.7–16.8 ms**, max **83.4 ms** in its UI walk-through; this is test-browser data, not native desktop performance.
- The broad backend baseline remains **9,999 passed, 56 failed, 96 skipped, 72 deselected** at both the verified current revision and clean baseline `f6197ed7`. The full failing test names/areas are not yet grouped into security-versus-environment classifications, so they remain a release-readiness blocker rather than being dismissed as harmless.

These checks validate database schemas and Web fixture execution only. They do not validate full production startup, provider authentication, remote pairing, Android approval, real task recovery, or production cutover.

## Post-audit regression work

- The full CI-safe backend lane before the fixes above completed with **10,037 passed, 61 failed, 103 skipped, and 33 deselected** in 12m28s. The same 61 failing node IDs were run against clean baseline `f6197ed7`: **60 failed and one passed**. The only current-only failure was a stale identity-label expectation (`Codex Link · read-only`); the current context-only label (`Codex Analysis · task context`) is now used by the backend and Web fixtures.
- Triage found no demonstrated secret disclosure in the failing redaction tests: several used placeholder text such as `REDACTED_AWS_ACCESS_KEY`, which cannot match credential-format scanners. Fixtures now use generated, nonfunctional format-valid values. Generic agent tests had impersonated reviewed built-in tools from test modules; those tests now use the real safe in-tree Calculator/Think implementations, while generic code execution remains approval-gated.
- Fixed Safari task cancellation ordering so an already-cancelled request exits before OpenComputer status observation. Corrected the canonical `agent_list` capability to match its task-scoped `agent:spawn` declaration; default-deny route tests verify owner data is not disclosed. HTTP MCP transport mocks now include a real integer status code, and confirmation assertions match the exact-operation prompt.
- Focused regressions spanning API routes, tool confirmations, secret scanning/redaction, Safari, MCP HTTP transport, speech error handling, agent runtimes, and the OpenHands code-execution boundary passed **342/342** in 60.96s. Web Vitest passed **70/70**, and Web TypeScript typecheck passed.
- The complete one-worker Web Playwright suite passed **48/48** after these changes in **202.1s**. Fixture-browser frame p95 ranged about **16.7–16.8 ms**, with a max of **233.3 ms** during the reduced-motion walkthrough under current machine load. This is fixture-browser data only.

The safe backend failures not covered by the focused correction suite have not been remeasured as a complete suite after edits. Do not infer that all 60 baseline failures are resolved. The remaining exact failed cases still need a post-fix subset run and the Codex interpreter-path cases need an integration-local Python environment before classification.
