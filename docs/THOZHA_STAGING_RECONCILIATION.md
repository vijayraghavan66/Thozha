# Thozha staging reconciliation and rollback

Status: preparation only; production remains unchanged.  
Development branch: `feature/native-mac-computer-control`  
Current development checkpoint: `1eecd3eca5f87349898b6153b1370c21753577ae`

## Production checkout observed read-only

- Checkout: `/Users/vijay-25589/.openjarvis/src`
- Branch: `main`, HEAD `298d8d8393560fc06aea3a82ef5bbacff57681ea`
- Git relation: 68 commits ahead of `origin/main`; 0 behind.
- Worktree is dirty. Modified files: `frontend/package-lock.json`, `frontend/package.json`, `frontend/src/lib/api.ts`, `frontend/src/lib/tts.ts`, `frontend/src/pages/SettingsPage.tsx`, `src/openjarvis/cli/ask.py`, `src/openjarvis/intelligence/model_catalog.py`, `src/openjarvis/server/agent_manager_routes.py`, `src/openjarvis/server/auth_middleware.py`, `tests/agents/test_native_openhands.py`, `tests/agents/test_native_react.py`, `tests/agents/test_orchestrator.py`, `tests/cli/test_skill_run_security.py`. Untracked paths: `docs/companion-gateway.md`, `tests/fixtures/pairing_invitation_vector.test.json`, `tests/server/test_development_scope.py`, `tests/test_pairing_canonical_vector.py`, `tests/test_supervisor_api.py`, `tests/test_supervisor_boundary.py`, `tests/test_supervisor_policy_adversarial.py`.
- Running service observed: PID 2624, command `/Users/vijay-25589/.openjarvis/src/.venv/bin/jarvis serve --host 127.0.0.1 --port 8000`.
- No deployment, source change, database operation, configuration read, or process restart was performed.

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
