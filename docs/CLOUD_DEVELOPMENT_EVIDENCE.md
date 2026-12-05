# Cloud development evidence — 2026-12-05

## Source and scope

Development branch: `codex/cloud-development`, created from the verified
`codex/production-integration` checkpoint
`12f64d3a0d1d9e289bf9111a0b0354e5acc30f79`. The integration head was checked
again during implementation and still matched that checkpoint. `main` was not
used as the development baseline.

Validated source implementation commit:
`53e505746e3f12916c97b16c9d65cbcd15609439`. A subsequent documentation-only
commit records the final evidence and capability matrix.

This is a source implementation and cloud verification milestone. It is not
evidence of authenticated model execution, an accepted SSH worker, Windows or
Mac desktop input, a physical Android device, or production reconciliation.
Three real development subagents independently implemented/reviewed the worker
and SDK boundary, native/document adapters, and platform setup/filesystem/CI
work. Those development agents are distinct from running Thozha's new child
agents through an authenticated model.

The shared Supervisor now supports bounded coding, dependent independent test
verification, one-app computer children, and source-pinned repository research.
See [CHILD_AGENTS.md](CHILD_AGENTS.md) for precise capabilities and limits.

## Observed environment

- Linux x86_64, Python 3.12.16, Node 24.22.3, npm 11.19.1, and Java 21.
- Locked Python dependencies and `npm ci` installed successfully. The real
  PyO3 extension built with Rust 1.100.1 in 58.01 seconds using four build jobs.
  No replacement stub was used for backend extension imports.
- Real Tesseract, Pillow 12.3, and PDFium 25.13 were available for portable
  image/scanned-PDF extraction checks.
- No Docker, Podman, PowerShell, .NET compiler, Swift, adb, Windows desktop,
  macOS runtime, or physical Android device was attached.
- `bwrap --unshare-all` failed its network-namespace setup with `EPERM`.
  A limited unshare probe did not establish the required workspace isolation.
  No project tests were redirected to unrestricted supervisor-host execution.
- The host denied Unix-domain socket creation with `EPERM`, independently of
  the additional test guard. Chromium download from the official Playwright
  CDN returned HTTP 403. The official Gradle distribution was unreachable.
- No production database, device token, model authentication, or personal
  browser profile was imported.

## Baseline and final regression

The untouched starting commit was tested in a separate checkout with the real
Rust extension and the same selected backend markers. It produced **10,059
passed, 28 failed, 76 skipped, and 71 deselected** in **240.33 seconds**.
The console wall time includes reporting/finalization; the JUnit suite's
internal time was 173.378 seconds.

An initial broad run encountered an unexpected npm registry request. Automatic
approval review rejected that network action. The channel test/setup handling
was corrected, and subsequent broad cloud runs used
`scripts/cloud/offline_backend.py`. Its inherited libseccomp policy denies
non-Unix socket creation, closes inherited descriptors above stdio, and removes
provider/proxy credentials. Its parent and exec-child self-test passed. This
also deliberately blocks localhost; it does not replace normal loopback
integration acceptance.

| Baseline failure category | Count | Resolution or boundary |
| --- | ---: | --- |
| Product defects | 7 | Handle Baileys setup failures; apply the `/tmp` to `/private/tmp` alias only on Darwin; bind plan approval/import to the approved workspace. Five failures came from the platform-alias defect. |
| Stale/incomplete fixtures | 3 | Correct the configured-Python fixture and explicitly mock connector HTTP/DNS dependencies. |
| Genuine macOS-only runtime check | 1 | Mark the native system-information subprocess test for its required platform; retain it for macOS acceptance. |
| Localhost blocked by diagnostic guard | 9 | Run the reviewed nine-test selection separately with a literal-loopback-only Python audit policy; all nine passed in 2.12 seconds. No external npm/model/browser access was required. |
| Unix IPC unavailable in cloud host | 8 | Seven overlay IPC tests and one Web owner-mapping/overlay integration remain blocked by host `EPERM`. Their assertions were retained. |

The final frozen source run produced **10,389 passed, 17 failed, and 113
skipped** in **119.99 seconds**, with two pytest workers. All 17 failures
match the classified baseline socket limitations: nine denied loopback tests
and eight unavailable Unix IPC tests. The separately reviewed nine loopback
checks passed. There are **no additional failing test IDs beyond those
classified environment cases**. The guarded broad run remains non-green;
passing targeted loopback checks do not make its exit code zero.

The increased skips include actual Windows-only handle, ACL, journal, process,
and reparse cases plus the explicit macOS system-facts check. They remain
collected for their platform lanes. The final run followed correction of two
new-fixture assumptions: explicit binding of the authoritative isolated
Supervisor store, and the added guest-workspace cleanup status field. Existing
assertions were retained. Root-wide critical Ruff checks and diff checks pass.

Machine-readable counts and every remaining failure ID are in
[cloud-test-summary.json](evidence/cloud-test-summary.json).

Focused tests cover owner/grant tampering, immutable tests, candidate sealing,
dependency ordering, quotas, interrupted delegation, approval/cancellation
races, missing receipts, cross-app refusal, source provenance, private files,
process ownership, and document extraction. The final worker/SDK/repository/
broker aggregate passed **268 tests with 8 platform skips** in 3.12 seconds.
The launcher and plan binding selection passed **26 tests** in 0.18 seconds,
including preservation of configured GUI app subtrees during instance stop.
Focused counts overlap the broad suite; do not sum them as unique coverage.

### Reproduce the guarded cloud backend run

From `openjarvis/`, after the locked dependencies and real extension are installed:

```sh
PYTHONPATH=src:../jarvis-link/host/src \
  .venv/bin/python ../scripts/cloud/offline_backend.py -- \
  .venv/bin/python -m pytest tests -n 2 -q --tb=short \
  -m 'not live and not cloud and not hub and not live_channel and not live_external and not docker and not modal and not nvidia and not amd and not apple and not macos15' \
  --junitxml=/tmp/thozha-cloud-backend.xml
```

The untouched baseline was executed serially with `-n 0` after observing
unstable parallel collection IDs. A separately discovered duplicate-named SDK
test was renamed so its existing assertions actually collect and run.
On a normal hosted/local runner, use the ordinary credential-free command in
[CLOUD_SETUP.md](CLOUD_SETUP.md); loopback/Unix IPC assertions should execute
rather than be excluded.

## Web and document checks

| Check | Observed result |
| --- | --- |
| Web unit tests | **70 passed across 19 files**, final run 5.13 seconds |
| ESLint | Passed |
| TypeScript checking | Passed |
| Production Web build | Passed in **3.05 seconds** |
| Fresh Playwright acceptance | **Blocked**: official Chromium download returned HTTP 403; no browser was available locally |
| Historical 48 Playwright passes | Inherited checkpoint evidence only; not a fresh result for this branch |
| Portable extraction | Real PNG/JPEG/transparent-image OCR, scanned-PDF OCR, and embedded PDF text passed in Linux; focused extraction suite 44 passed with 2 existing Mac-only skips |

The Web design was preserved. Supervisor events now project actual child state,
identities, and bounded source/verification evidence. Parent synthesis remains
tool-disabled. Attachments use portable resource-bounded extraction rather than
a Mac-only script path. Existing ordinary-chat streaming, persistence,
deterministic titles, memory, voice UI, cancellation, and approvals retain their
source tests. Unit/build results do not establish microphone/audio acceptance,
general image understanding, or a fresh browser run. Non-fatal jsdom canvas
and upstream build annotation warnings remain.

## Security and recovery findings

- **Execution boundary:** coding uses an administrator-provisioned Linux worker
  over pinned SSH. Both children require task namespace isolation; the verifier
  additionally requires read-only source and matching before/after manifests.
  Missing configuration/isolation/source bytes fail closed. No host fallback
  exists. The cloud session did not provision that worker.
- **Test receipt integrity:** printed unittest-looking output and early exit do
  not prove a test run. The fixed isolated-Python harness emits bounded
  completion data through a separate inherited pipe after the runner returns.
  Zero/all-skipped tests, missing completion, timeout, source changes, or
  mismatched digests cannot pass verification. This is not cryptographic
  attestation against deliberately introspective hostile Python in the same
  interpreter.
- **Child authority:** exact task, owner, role, parent, source, and shared
  capability bindings are checked. Children cannot mint approvals, select host
  paths, expose parent capability IDs, import host patches, invoke a shell,
  install packages, or delegate grandchildren. Selected test files are immutable.
- **Native scope:** the computer child inherits one authorized app. Cross-app
  approvals are refused before dispatch. Helper configuration, app discovery,
  and frontmost observations are scoped/redacted as well as actions. Coordinate
  dispatch remains verification-required; prose cannot make it verified.
- **Cancellation:** cancelled parents fence descendants and preserve evidence
  that an action may already have started. Worker cleanup is confirmed only
  after remote stop/cleanup succeeds. Synchronous inference keeps its worker
  slot until the call returns; threads are not forcibly killed or prematurely
  counted as reclaimed resources.
- **Goal scheduling:** root-wide static checks found a pre-existing missing
  `LeaseLost` import. The real exception is now bound, with a real-store test
  proving cancellation during planning prevents execution, preserves the
  cancelled result, and allows the next due goal to continue. The focused goal
  selection passed 28 tests in 1.54 seconds.
- **Windows process ownership:** cleanup checks registered owner, creation time,
  executable, argv, and descendant relation. Configured GUI apps are preserved.
  Unknown identity, failed termination, or a lost in-memory registry remains
  pending rather than adopting arbitrary PIDs after restart.
- **Privacy:** private task/state/configuration files use POSIX ownership/modes
  or current-user Windows DACLs, with symlink/reparse and hardlink checks.
  Windows API tests must run on Windows; Linux fixtures do not establish native
  Windows filesystem safety.
- **Durability:** grants, write receipts, dependencies, candidate hashes, verifier
  receipts, and delivery state are durable. Unpublished orphan delegation fails
  on recovery. Ambiguous delivery is not automatically replayed. Host edits
  must match the original snapshot before patch import.

Windows project I/O is restricted to local NTFS with held parent handles,
mandatory no-reparse relative opens, and a private journal. ReFS is refused
rather than treating its legacy 64-bit file index as unique. Import uses two
no-replace handle renames, retaining the original backup until durable commit.
There is a brief absent-target interval; this is recoverable replacement, not
an uninterrupted atomic file switch or an atomic multi-file transaction.
Concurrent owner targets remain untouched. Interrupted or conflicting recovery
keeps its evidence/backups for review, and committed cleanup does not reopen or
overwrite the live target. Actual Windows crash/interference/ACL/reparse tests
are included in CI but were not executable on this Linux host.

## Schema migration rehearsal

The synthetic rehearsal passed: all original rows/columns were preserved,
SQLite integrity was `ok`, and the original baseline database remained
unchanged. The new schema adds `development_child_grants`,
`development_child_writes`, and `development_child_deliveries`.
The fixture contained two tasks, one Link run, ten events, and one pending
unexecuted approval. Recovery was disabled and no production data was used.

The script is `scripts/cloud/rehearse_supervisor_schema.py`; the result is
[cloud-migration-rehearsal.json](evidence/cloud-migration-rehearsal.json).
This proves a synthetic baseline-schema upgrade, not migration/restoration of
Vijay's unavailable production state. Backup, restore, reconciliation, and
rollback procedures are in [CLOUD_LOCAL_ACCEPTANCE.md](CLOUD_LOCAL_ACCEPTANCE.md).

## Measured performance

Synthetic Linux measurements used temporary local SQLite/filesystem state,
zero model calls, zero network requests, and zero native input actions.

| Operation | Samples | Median | p95 |
| --- | ---: | ---: | ---: |
| Create and claim task | 100 | 0.4559 ms | 0.8306 ms |
| Write durable activity event | 300 | 0.0225 ms | 0.0670 ms |
| Read 200 activity records | 200 | 0.4063 ms | 0.5779 ms |
| Project/JSON-encode 200 activity records | 200 | 0.3219 ms | 0.4282 ms |
| Create private analysis workspace | 100 | 0.0633 ms | 0.0911 ms |
| Generate deterministic conversation title | 1,000 | 0.0088 ms | 0.0093 ms |

These are local overhead measurements, not comparative optimization claims.
Model initialization, time to first token, HTTP/SSE latency, remote worker
startup, GPU capacity, concurrency throughput, and real Mac/Windows/phone
performance were not measured. Ordinary chat still avoids mandatory delegation;
titles and existing deterministic commands need no extra model invocation.
Do not attribute synthetic event serialization time to user-visible latency.

See [cloud-core-benchmark.json](evidence/cloud-core-benchmark.json) and
`scripts/cloud/benchmark_core.py` for samples, maxima, and reproduction.

## CI and platform acceptance

The root workflow selects changed components, uses bounded job timeouts and
cancels superseded runs. It contains Linux backend/static/security checks,
Web lint/type/unit/build/Playwright, Windows runtime/helper checks, macOS
compatibility/native builds, and Android production-contract tests. It has no
deployment job or provider credentials. PR checks and integration pushes avoid
duplicate development-branch push jobs.

The Android APK/unit/lint lane is conditional on real native inputs, including
the missing `arm64-v8a/libtdjni.so`. Missing inputs produce an explicit blocked
packaging summary; they are not replaced with a fake binary. JVM contract tests
remain separate. Gradle download was blocked locally; no fresh Android
compilation or JVM execution is claimed in this environment.

Remote publication is **blocked**. A Git push dry run failed because this
session has no GitHub write credential; the connected GitHub repository
metadata independently reports `pull=true`, `push=false`. The remote still has
no `codex/cloud-development` branch. No pull request was created and no hosted
workflow ran for this source commit. The handoff includes a Git bundle, a
format-patch series, and a prepared draft PR description targeting
`codex/production-integration`. Publishing requires a write-enabled local
GitHub session; no credentials were requested or imported into this environment.

Windows helper compilation/headless checks, handle/DACL/journal/process tests,
and macOS Swift/native builds still need their platform runners. Real UIA,
PrintWindow, SendInput, visible click-through ghost/target overlay, mixed DPI,
human interruption, and physical Vivo V2514 pairing/approval/notification need
local acceptance. A blank/protected Windows capture is not a valid observation;
the helper has no desktop-capture fallback. Confirmed process cleanup is not
action-success evidence.

The Mac production checkout is divergent and dirty according to inherited
history. Its local-only commits/files were unavailable here. No production
reconciliation, merge into `main`, deployment, service restart, or database
cutover was performed.
