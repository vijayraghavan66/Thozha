# Local acceptance, migration, and rollback

Use the reviewed cloud-development commit in a new checkout and the separate
instance described in [CLOUD_SETUP.md](CLOUD_SETUP.md). The Linux cloud results
in [CLOUD_DEVELOPMENT_EVIDENCE.md](CLOUD_DEVELOPMENT_EVIDENCE.md) do not establish
Windows desktop, macOS desktop, authenticated worker, phone, or production
acceptance. Keep the runtime state, pairing records, provider authentication,
and project fixtures separate from the existing production installation.

## 1. Verify the source instance

1. Record the actual commit with `git rev-parse HEAD` and confirm `git status`
   contains only expected local work. Install locked dependencies, build the
   real Rust extension, configure the separate Web owner, and complete the
   intended Codex sign-in using the source setup guide.
2. Run `doctor`, `start`, and `status`. Confirm the API and Web use the selected
   loopback ports and the intended state directory. Test `stop` and restart
   before introducing a project or native app. A reachable HTTP endpoint is
   not proof of model authentication.
3. Send one ordinary chat message and record whether the actual answer streams.
   Confirm the conversation survives refresh, a follow-up receives the right
   context, and deleting the selected conversation returns keyboard focus to
   the composer. Check offline/error recovery without creating duplicate tasks.
4. Use only disposable images/PDFs to check attachments. With the configured
   image-capable Codex adapter, submit a photo or diagram without text and
   verify the real model uses its pixels in both streamed and buffered turns.
   Check an image follow-up and a text-only engine's explicit unsupported-image
   error. Inspect extracted text, including an OCR failure case. Verify explicit microphone
   permission, editable dictation, Listen/Stop, and error states with the actual
   configured local speech engines. Record unsupported features rather than
   inferring success from a visible button.
5. Pair a real intended companion through Device Hub before relying on
   owner-to-device task mapping. Never insert a synthetic production pairing or
   copy an existing phone token to bypass this step.

## 2. Coding and independent verification

Provision the dedicated Linux worker with
[DEVELOPMENT_WORKER.md](DEVELOPMENT_WORKER.md), including the current guest
script. The new runner-completion receipt requires an upgraded guest script;
an older worker must fail rather than yield a false independent verification.
No Docker, nested virtualization, or model credential inside the worker is
assumed. The model runs through the configured host adapter; project code runs
only across the isolated worker boundary.

Create a disposable project containing `calc.py` and `tests/test_calc.py`, with
one real unittest assertion that fails for the initial implementation. Start
with explicit `--worker-config` and repeated `--workspace-file` options. Use
the normal development task UI and request the small repair.

Record the parent, coding, and verification task IDs. Confirm that the verifier
stays queued until the candidate is sealed, the original tests remain
unchanged, the verifier sees exactly the sealed source digest, and completion
contains a real nonzero test count and runner-completion receipt. Check the
artifact hash and actual resulting project files. Neither child should have
shell access, unrelated MCP tools, parent capability IDs, or direct host import
authority. See [CHILD_AGENTS.md](CHILD_AGENTS.md) for the precise supported
runner and selection limits.

Repeat using a failing suite, an expired capability, a changed host file,
cancellation during execution, and a worker restart. Confirm no successful
patch import is reported for incomplete verification, that original owner edits
are preserved, and that cleanup remains pending until confirmed. A cancellation
after an authorized action starts must retain that fact. Do not replay an
ambiguous import or native click to make a task appear successful.

While a disposable worker task is active, change only the selected profile to
a different fixture worker. Confirm that subsequent operations and cleanup
report a binding mismatch and cannot mark the original workspace cleaned. Stop
the task, restore its original profile/key/pin set, and verify cleanup against
that original worker. A legacy snapshot without a durable binding must remain
for review; changing its database fingerprint is not an acceptance procedure.

For ZIP delivery, verify task/device ownership, download checksum, and reopen
after a stopped/restarted source instance. Run the artifact/private-file tests
on each platform. The Windows cases exercise actual private DACLs, exclusive
creation, retention retry after a held file is released, and preservation of
unaccounted alternate streams. A file retained after a cleanup conflict must
stay unavailable once expired. Interrupted publication may leave a complete
ZIP that a retry can verify and reuse; a differing orphan is preserved for
owner review, never overwritten automatically.

## 3. Windows: ASUS TUF F15

The target is Vijay's Windows 11 ASUS TUF F15 with a 10th-generation i5, 32 GB
RAM, and a GTX 1650 Ti with 4 GB VRAM. No performance or local-model capacity
claim has been measured on it. The default configured Codex integration does
not depend on loading a model into that GPU.

Use PowerShell setup/lifecycle commands in [CLOUD_SETUP.md](CLOUD_SETUP.md),
then follow the exact fixture build, allowlist, and native startup procedure in
[windows-computer-control.md](../openjarvis/docs/getting-started/windows-computer-control.md).
The helper runs with the normal user token. Do not elevate it or weaken UAC to
make a protected application controllable.

For the disposable fixture, record each observed result independently:

- UIA observation identifies the intended window and unique target; password
  controls and unrelated applications are excluded from model-visible data.
- A single approved selector click changes the counter once and its separate
  counter-label postcondition verifies the change.
- The ghost cursor and target highlight are visible with normal and reduced
  motion. Check click-through behavior so the overlay does not intercept input.
- Bounded typing, scrolling, key input, and configured-app activation affect
  only the intended foreground fixture. Human pointer/keyboard activity and
  Escape interrupt the operation without replaying it.
- Cancellation fences the parent and child; runtime helpers stop or report
  pending cleanup. An explicitly launched owner app is not indiscriminately
  killed as if it were a disposable runtime helper.
- Move the fixture across each real display and DPI scale, including a monitor
  with negative coordinates if present. Check capture/target/input alignment.
  Screen capture refusal or a blank capture is not a successful observation.

Record the native build/self-test output separately from these physical
observations. File snapshot, ACL, journal recovery, and process ownership tests
must run on Windows as well; Linux protocol tests cannot establish those APIs.

## 4. macOS compatibility

Build the existing vendored helper and use an isolated state root and exact
fixture bundle ID. Grant Accessibility and screen permissions only through
the normal owner-controlled macOS settings. Repeat the disposable counter test
with a fresh state and a postcondition on the counter label, not its button.
The earlier integration ledger records one visible click whose task failed its
postcondition; it is not acceptance of the new child path.

Check real overlay visibility, target highlighting, input interruption, focus
preservation, multiple monitors, and cancellation. Keep personal Safari/Chrome
profiles out of fixture acceptance. Repeat model/worker tests against the new
checkout without restarting or modifying the divergent production service.

## 5. Android: Vivo V2514

Use the existing companion protocol and application. A fresh source checkout
requires the real pinned `arm64-v8a/libtdjni.so`, whose build and interface checks
are documented in [ANDROID_TDLIB_BUILD.md](ANDROID_TDLIB_BUILD.md). The native
binary is generated rather than committed. Keep the ordinary packaging guard
enabled. Pure JVM contracts, app assembly/JVM/lint, optional FCM source
compilation and physical-device acceptance are separate results; consult the
current [evidence ledger](CLOUD_DEVELOPMENT_EVIDENCE.md) for which actually ran.

On the Vivo device, record the actual Android version, APK package ID, version,
hash, and signer. Preserve the existing signing identity and app data when
updating an installed companion; do not uninstall or clear data to hide a
migration problem. Build and verify the normal Android tasks documented in
[android-companion/README.md](../android-companion/README.md).

For initial testing use the supported USB route and an explicitly chosen
loopback port, or the separately configured private HTTPS gateway. Do not
expose the raw backend on a public interface. The source launcher keeps the
Wi-Fi gateway disabled by default.

1. Create the signed short-lived invitation in the owner UI, scan it on the
   phone, and compare the device identity/fingerprint before approving pairing.
   Scanning alone must not grant a credential. Check expiry and replay refusal.
2. Submit an inert fixture task. Review the exact operation, target, and digest
   on the phone; approve once. Verify one decision, one consumption, and at most
   one dispatch. Do not use a purchase, message, deletion, or personal app as
   the approval fixture.
3. Reject a second task and cancel a third. Confirm rejected operations never
   dispatch and cancelled tasks/children remain cancelled after reconnection.
4. Disconnect and reconnect the transport, background the app, turn the display
   off, and restart it. Verify retained pairing/history, accurate reachability,
   and actual notification delivery under the device's configured permissions
   and battery settings. Confirm that terminal REJECTED, EXPIRED,
   INDETERMINATE and NEEDS_REVIEW states retain their actual meaning.
5. Open notifications while the app is stopped, already open, and after screen
   rotation. Confirm the exact task/approval appears even when absent from the
   recent list; later task progress must replace an older fetched snapshot.
   A tap navigates to review and must not approve, reject, cancel, switch server,
   or open an unrelated approval automatically. Expired and wrong-profile
   notifications must show a blocked/stale route. Test a Link identity change
   while an old receive is in flight; it must not persist or acknowledge the
   old message as if it belonged to the replacement identity.
6. Cloud push is an explicit default-off preference. If using it, provide the
   intended Firebase configuration locally and deliberately enable the app's
   preference and Android notification permission. Check token rotation,
   profile switching during registration, independent server/relay retries,
   and delivery while backgrounded. A data message is only a pointer: the app
   must retrieve a pending, unexpired approval from the captured authenticated
   server before displaying it. Validate denial of permission and disabled-push
   behavior as well. Source compilation without Firebase configuration does
   not prove push delivery. Record a failed notification as a failure.
7. Revoke the disposable pairing and verify further access is refused. Remove
   only the test forwarding/fixtures after acceptance.

## 6. Schema migration rehearsal

The Supervisor adds `development_child_grants`, `development_child_writes`,
and `development_child_deliveries` through its existing schema initialization.
It does not rewrite historical prompts or automatically replay interrupted
actions. Normal runtime recovery remains separate from a schema-only check.

Workspace initialization also adds `worker_binding_version` and
`worker_profile_sha256` to `workspace_task_snapshots`. Existing rows migrate as
version 0/unbound because their original transport identity is unknown. Their
source bytes and historical records are retained. They cannot adopt the current
worker configuration or claim remote cleanup; inspect them against the original
worker before any later cutover. New version 1 rows bind before the first remote
operation. The migration and refusal cases are executable in
`tests/tasks/test_worker_profile_binding.py`; they use synthetic old-schema data.

The reproducible synthetic rehearsal uses a separate checkout at the starting
commit and accepts no existing runtime database as input:

```sh
git worktree add --detach ../Thozha-schema-baseline 12f64d3a0d1d9e289bf9111a0b0354e5acc30f79
openjarvis/.venv/bin/python scripts/cloud/rehearse_supervisor_schema.py \
  --baseline-root ../Thozha-schema-baseline
```

On Windows invoke the same script with `openjarvis\.venv\Scripts\python.exe`.
It creates synthetic baseline tasks and an unexecuted approval, uses SQLite's
online backup API, opens only the copy with the new schema and recovery disabled,
compares every original row/column, and runs `PRAGMA integrity_check`. The
temporary databases are deleted. The cloud result is stored in
[cloud-migration-rehearsal.json](evidence/cloud-migration-rehearsal.json).

Before a future production migration, separately inventory the configured
Supervisor, conversation, memory, session, capability, artifact, and companion
databases. Use SQLite online backups or a cleanly stopped service; copying only
the main `.db` file while a WAL is active is not a consistent backup procedure.
Keep backup directories owner-private, record hashes and sanitized table counts,
and test restoration into a disposable state root. Never publish tokens,
password hashes, conversation text, or raw database files as CI evidence.

## 7. Reconciliation and rollback

The Mac checkout's local commits and dirty/untracked paths are unavailable in
this cloud session. The earlier inventory in
[THOZHA_STAGING_RECONCILIATION.md](THOZHA_STAGING_RECONCILIATION.md) is historical;
re-inspect it before deciding what to retain or port. Do not reset, replace,
merge, or deploy over that tree based only on this branch.

For an explicitly authorized later cutover, record the exact old/new commits,
service manager, executable paths, ports, state roots, and verified backup set.
Drain or cancel tasks and confirm process/worker cleanup before switching the
service. If health, ownership, migration, or recovery checks fail, stop the new
instance and restore the recorded code/configuration plus the matching verified
pre-upgrade database set. Keep post-upgrade state for investigation; do not
replay its approvals or patch journal through older code. Confirm login, task
history, pairing, and artifact access before accepting the rollback.

This branch prepares source and acceptance procedures. It does not authorize or
perform a production merge, deployment, reconciliation, or service restart.
