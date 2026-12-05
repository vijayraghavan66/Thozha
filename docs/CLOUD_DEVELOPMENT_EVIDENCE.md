# Cloud development evidence — 2026-12-05

## Source and scope

Development branch: `codex/cloud-development`, created from the verified
`codex/production-integration` checkpoint
`12f64d3a0d1d9e289bf9111a0b0354e5acc30f79`. The integration head was checked
again during implementation and still matched that checkpoint. `main` was not
used as the development baseline.

Frozen backend and Web implementation commit:
`116a87eac65352ffdc8459958deeb93675af501b`. This includes the initial
`53e505746e3f12916c97b16c9d65cbcd15609439` implementation, portable artifact
publication/retention (`914c0e7`), durable cancellation and worker identity
(`864a302`), and actual bounded image inputs (`116a87e`).
Android notification and build source is committed as
`4fd11c02aad02d4a99655f84e79d609fb63c1304`, with the native recipe in
`efea747f02a5640dc8c47dfb06d5383daf4e90c9`. The final handoff commit records
documentation and evidence. The backend/Web results below apply to their
frozen source; the later Android changes have the separate results recorded here.
The delivered Git bundle and `SOURCE.json` identify the complete final head.

This is a source implementation and cloud verification milestone. It is not
evidence of authenticated model execution, an accepted SSH worker, Windows or
Mac desktop input, a physical Android device, or production reconciliation.
Three real development subagents independently implemented/reviewed the worker
and SDK boundary, native/document adapters, and platform setup/filesystem/CI
work. Those development agents are distinct from running Thozha's new child
agents through an authenticated model.

The shared Supervisor now supports bounded coding, independent test verification
that follows coding, one-app computer children, and source-pinned repository research.
See [CHILD_AGENTS.md](CHILD_AGENTS.md) for precise capabilities and limits.

## Observed environment

- Linux x86_64, Python 3.12.16, Node 24.22.3, npm 11.19.1, and host Java 21.
  Android verification uses separately provisioned official Temurin Java 17 and
  the repository Gradle 9.3.1 wrapper.
- Locked Python dependencies and `npm ci` installed successfully. The real
  PyO3 extension built with Rust 1.100.1 in 58.01 seconds using four build jobs.
  No replacement stub was used for backend extension imports.
- Real Tesseract, Pillow 12.3, and PDFium 25.13 were available for portable
  image/scanned-PDF extraction checks.
- No Docker, Podman, PowerShell, Swift, Windows desktop, macOS runtime, or
  physical Android device was attached. Official Microsoft runtime/compiler and
  Framework reference packages were subsequently provisioned to cross-compile
  the two Windows C# sources on Linux; no native executable was run.
- Official Android SDK/NDK/CMake packages were provisioned in task-local paths.
  Obtaining SDK tools does not establish a running emulator or phone.
- `bwrap --unshare-all` failed its network-namespace setup with `EPERM`.
  A limited unshare probe did not establish the required workspace isolation.
  No project tests were redirected to unrestricted supervisor-host execution.
- The host denied Unix-domain socket creation with `EPERM`, independently of
  the additional test guard. A fresh official Playwright Chromium v1255
  download still returned HTTP 403. The earlier Gradle download block was
  resolved through its official distribution; it is no longer the Android
  acceptance limitation.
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
| Localhost blocked by diagnostic guard | 9 | Run the reviewed nine-test selection separately with a literal-loopback-only Python audit policy; all nine passed in 2.16 seconds. No external npm/model/browser access was required. |
| Unix IPC unavailable in cloud host | 8 | Seven overlay IPC tests and one Web owner-mapping/overlay integration remain blocked by host `EPERM`. Their assertions were retained. |

The final frozen backend run produced **10,473 passed, 17 failed, and 117
skipped** in **135.49 seconds**, with two pytest workers (JUnit internal time
134.916 seconds). All 17 failures match the classified baseline socket
limitations: nine denied loopback tests and eight unavailable Unix IPC tests.
The separately reviewed nine loopback checks passed. There are **no additional
failing test IDs beyond those classified environment cases**. The guarded broad
run remains non-green; its exit code is 1.

The previous cloud checkpoint at `53e5057` recorded 10,389 passed, 17 failed,
and 113 skipped. An intervening follow-up produced 10,472 passed and 18 failed:
the additional packaging failure was a missing Hatch build dependency in uv's
offline cache. Installing the recorded build tools into a separate disposable
environment populated that cache without changing the backend runtime. The
exact packaging test then passed, and the full unchanged guarded suite was
rerun for the result above. No packaging assertion, fixture boundary, or network
guard was weakened. The pinned cache prerequisites are in
`scripts/cloud/build-tools-requirements.txt`.

The skips include native Windows handle, ACL, journal, process, artifact and
reparse cases, plus genuine macOS checks. They remain collected for platform
lanes. Root-wide critical Ruff checks and diff checks pass. Every remaining
failure ID, historical counts, and current machine-readable results are in
[cloud-test-summary.json](evidence/cloud-test-summary.json).

Current focused selections overlap the broad suite; do not sum them as unique
coverage:

| Selection | Observed result |
| --- | --- |
| Worker fingerprint, child authority, cancellation and recovery | 191 passed, 6 platform skips |
| Task runner worker binding | 16 passed, 77 deselected |
| Web cancellation | 2 passed, 29 deselected |
| Private files and artifact publication/retention | 27 passed, 32 platform skips |
| Web/companion artifact routes | 5 passed, 30 deselected |
| Image decoding, OCR/document extraction and real SDK input objects | 73 passed, 2 macOS skips |

These augment the first checkpoint's worker/SDK/repository/broker tests,
launcher/plan binding and goal-cancellation regression coverage. New tests
exercise worker configuration/key/pin drift, legacy unbound schemas, interrupted
cancel intent, publication recovery, expiry retry, image preparation failures,
stream cancellation and background processing-slot retention. Independent
review covered the artifact/file changes and Android notification origin,
routing and freshness corrections.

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
| Web unit tests | **75 passed across 20 files**, Vitest 4.98 seconds (command 5.491 seconds) |
| ESLint | Passed |
| TypeScript checking | Passed |
| Production Web build | Passed; Vite build **2.78 seconds**, full command 10.504 seconds |
| Fresh Playwright acceptance | **Blocked**: official Chromium download returned HTTP 403; no browser was available locally |
| Historical 48 Playwright passes | Inherited checkpoint evidence only; not a fresh result for this branch |
| Portable images/documents | Real PNG/JPEG decoding, transparent-image OCR, scanned-PDF OCR, embedded PDF text and SDK image-input checks passed; current combined selection 73 passed with 2 macOS skips |

The Web design was preserved. Supervisor events project actual child state,
identities, and bounded source/verification evidence; parent synthesis remains
tool-disabled. Existing ordinary-chat streaming, persistence, deterministic
titles, memory, voice UI, cancellation, and approvals retain their source tests.
Non-fatal jsdom canvas and upstream build annotation warnings remain.

Photos and diagrams without OCR text are now accepted after real PNG/JPEG
validation. A capable Codex engine receives real SDK `ImageInput` objects along
with text in both buffered and streaming paths. Normalization applies EXIF
orientation, flattens transparency onto white, strips metadata, and accepts only
static frames. Context is bounded to five recent distinct images, each at most
1600 pixels on an edge and 2 MiB, with a 10 MiB aggregate limit. Existing input
pixel/size quotas, conversation ownership, checksums and idempotency remain.
Text-only engines use available extracted text or return an explicit
`image_input_unsupported` error; PDF input remains text-only.

Image preparation runs inside the durable streaming failure/cancellation
boundary. A cancelled request retains its parser/normalizer slot until the
actual worker thread exits. Preparation and context-limit errors are persisted
and shown accessibly; event/error payloads contain no image bytes. Tests use
real decoding and the installed SDK's input types, but no authenticated vision
model was called. Unit/build results do not establish interpretation accuracy,
microphone/audio acceptance, or a fresh browser run. The new photo browser
acceptance cases are authored and remain unexecuted because of the CDN block.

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
- **Cancellation:** cancelled parents fence descendants and atomically persist
  cleanup intent with cancellation; startup backfills the older crash gap.
  Worker cleanup is confirmed only after remote stop/cleanup succeeds against
  the original worker binding. A new snapshot with durable proof that it never
  contacted a worker may close locally with `remote_cleanup_performed=false`.
  Synchronous inference retains its slot until the actual call returns; threads
  are not forcibly killed or prematurely counted as reclaimed resources.
- **Worker identity:** every remote operation, verification and cleanup checks
  the task's original versioned worker fingerprint. It covers the normalized
  endpoint, user, host/guest paths, architecture/isolation markers and the
  digests of SSH key and host-pin bytes. Only the aggregate digest is persisted.
  A changed endpoint, key or host pin cannot act on or confirm cleanup of an
  earlier task. Restoring the original configuration allows a safe retry.
  Legacy unbound staged snapshots are retained for review, never adopted.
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
  Windows API tests must run on Windows; Linux fixtures and C# compilation do
  not establish native Windows filesystem safety.
- **Artifact delivery:** ZIPs are exclusively created in private storage and
  fully flushed before a SQLite row publishes them. Recovery reuses an
  unindexed archive only when its exact bytes match the authorized export.
  Changed/partial orphans are preserved. Retrieval checks owner task/device,
  canonical filename, type, size and checksum. Expired rows are hidden even
  after deletion fails; retaining those rows permits a later cleanup retry.
  Windows deletion uses the original exclusive handle and refuses unexpected
  NTFS streams; POSIX deletion rechecks the held file/name identity.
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

The script is `scripts/cloud/rehearse_supervisor_schema.py`; its fresh result
at `116a87e` is
[cloud-migration-rehearsal.json](evidence/cloud-migration-rehearsal.json).
Separate worker-profile regression cases construct both older workspace schema
shapes, verify migration to versioned binding columns without losing records,
and prove that unbound staged work cannot contact a newly configured worker.
The Supervisor rehearsal itself does not test that separate workspace schema.
These are synthetic upgrades, not migration/restoration of Vijay's unavailable
production state. Backup, restore, reconciliation, and
rollback procedures are in [CLOUD_LOCAL_ACCEPTANCE.md](CLOUD_LOCAL_ACCEPTANCE.md).

## Measured performance

Synthetic Linux measurements used temporary local SQLite/filesystem state,
zero model calls, zero network requests, and zero native input actions.

| Operation | Samples | Median | p95 |
| --- | ---: | ---: | ---: |
| Create and claim task | 100 | 0.3018 ms | 0.4033 ms |
| Write durable activity event | 300 | 0.0202 ms | 0.0434 ms |
| Read 200 activity records | 200 | 0.3984 ms | 0.5007 ms |
| Project/JSON-encode 200 activity records | 200 | 0.3226 ms | 0.3932 ms |
| Create private analysis workspace | 100 | 0.0623 ms | 0.1022 ms |
| Generate deterministic conversation title | 1,000 | 0.0089 ms | 0.0092 ms |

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

The standalone Android JVM project compiles selected real production sources,
including the Link runtime, without Android stubs or copied logic. Its final
focused run passed **25 JUnit tests** (15 notification, seven goal-parser and
three goal-presentation tests), with no failures, errors or skips, in a
23-second Gradle invocation. Separate executable harnesses passed the real
Link protocol checks, including identity-change/no-ACK and retained-origin
recovery; 16 development assertions; 13 task-notification assertions; and the
existing server-profile checks. These harness counts are distinct from JUnit
counts and are not added to the backend test total.

Notification taps now preserve an opaque source/profile-bound exact task or
approval through cold start, `onNewIntent`, and rotation. Missing recent-list
records have bounded authenticated exact lookups; later task progress cannot
be hidden by a stale lookup snapshot. Stale/foreign targets do not switch a
profile, trigger a decision, or open an unrelated approval prompt. Original
Link origins survive re-enrollment and history eviction, and in-flight receives
from a replaced identity cannot persist or ACK. Terminal task states retain
their actual meaning and notification selection uses the latest lifecycle state.
Cloud push is default-off; token registration is fenced by captured profile,
token and consent, while push payloads only trigger authenticated pending and
unexpired approval retrieval. See
[NOTIFICATIONS.md](../android-companion/NOTIFICATIONS.md) for the source contract.

The real ARM64 TDLib JNI dependency built successfully from the exact revision
in the tracked Java API and supported OpenSSL 3.5.10, after verifying the
release checksum and signature. The two-job build completed in **768.91
seconds**. Strict generated/checked-in Java comparisons, AArch64 ELF64 format,
defined `JNI_OnLoad`, five native registration names and 16 KiB LOAD alignment
checks passed. The output is **20,519,392 bytes**, SHA-256
`f34988fbc0bde9c962ad968de4575f1b024058b56fa5937a664ef812f401ba9b`.
An earlier discontinued OpenSSL 1.1.1 attempt was stopped before JNI completion
and contributed no app dependency.

The actual build used task-local orchestration with separately provisioned
sources, tools and signature verification. Independent review matched its native
commands and flags to the new repository recipe. The repository recipe's strict
binding/ELF checks and `--verify-existing` CLI passed on the actual output; its
fresh build path has not itself run end to end. This distinction is retained in
[cloud-android-native-build.json](evidence/cloud-android-native-build.json),
along with sources, hashes, signing authority, tool versions and build origin.
The source/cache validator passed nine offline unit tests. The pinned source
recipe and exact cache verification flow are in
[ANDROID_TDLIB_BUILD.md](ANDROID_TDLIB_BUILD.md). The ordinary native packaging
guard stays enabled, and generated native binaries are excluded from Git.

The normal Android app gate completed successfully in **308 seconds**, with
**69 tasks executed** using Java 17, Gradle 9.3.1, AGP 9.1.1, platform
`android-37.0`, Build Tools 36.0.0 and two Gradle workers. It ran actual
`:app:assembleDebug`, **60 JUnit tests across 11 suites** (zero failures,
errors or skips), seven selected executable harnesses, lint and instrumentation
source compilation. The harnesses include seven local-AI lifecycle cases with
a fake backend, 29 voice-policy assertions, 13 task-notification assertions,
and pairing/profile/WSS/UTF-8 payload checks. The standalone 25 JUnit cases
overlap these 60; the two runs do not represent 85 unique tests.

Lint completed with **zero errors, 111 warnings and five hints**. The most
common categories were UseKtx (51), SetTextI18n (28) and UnusedResources (8).
No blanket suppression or disabled lint check was added. Three new
notification-intent instrumentation cases compiled; no emulator/device tests
ran. The separate optional FCM source compile passed against real Firebase
Messaging 26.0.2 in **51 seconds**, with no Firebase project configuration.
Existing token APIs emit deprecation warnings but still compile without
suppression. The default APK bytes remained unchanged afterward.

The identified debug APK is **95,239,828 bytes**, package
`com.jarvis.companion.debug`, version **0.1.4 / code 5**, minimum API **26**,
target **37**, and **arm64-v8a only**. Its SHA-256 is
`c74cebff6ad62e10a1ef01bc1947cc484260717dcc509d532ae90b49eb8590ec`.
`apksigner` verification passed for its debug signature; public signer
certificate SHA-256 is
`160957345dd0dbab4d87690fee79308951ba78a40149f294f74f7ed0d0f91091`.
The APK's actual DEX has `FCM_CONFIGURED=false` and its messaging service is
disabled. Its packaged TDLib bytes exactly match the verified native output;
SDK `zipalign -c -P 16 -v 4` passes. APK ZIP-entry alignment and the TDLib ELF
alignment do not establish runtime acceptance on a 16 KiB device.

Full invocations, suite counts, warning categories, artifact metadata and
remaining device boundaries are in
[cloud-android-app-build.json](evidence/cloud-android-app-build.json).
The APK was neither installed nor launched, and its signer was not compared
with any installed companion. Preserve the existing signer and app data when
accepting an update. Actual Keystore behavior, TDLib initialization, microphone,
notification permissions/delivery, pairing and approval/rejection/cancellation
remain physical-device acceptance.

Remote publication is **blocked**. A Git push dry run failed because this
session has no GitHub write credential; the connected GitHub repository
metadata independently reports `pull=true`, `push=false`. The remote still has
no `codex/cloud-development` branch. No pull request was created and no hosted
workflow ran for this source commit. The handoff includes a Git bundle, a
format-patch series, and a prepared draft PR description targeting
`codex/production-integration`. Publishing requires a write-enabled local
GitHub session; no credentials were requested or imported into this environment.

Both unchanged Windows C# sources cross-compiled successfully on Linux using
Microsoft's Roslyn 4.12.0, explicit C# 5, x64 and the official .NET Framework
4.0 reference assemblies. `WindowsControl.cs` completed in 1.686 seconds and
`WindowsFixture.cs` in 1.544 seconds, both exit 0 with no diagnostics. Package,
source, manifest, reference and output hashes, exact flags and reproduction
commands are recorded in
[cloud-windows-source-compile.json](evidence/cloud-windows-source-compile.json).
The cross-compiled executables were not published or executed. `build.ps1`,
the helper self-test, handle/DACL/journal/process tests, and macOS Swift/native
builds still need their platform runners. Real UIA,
PrintWindow, SendInput, visible click-through ghost/target overlay, mixed DPI,
human interruption, and physical Vivo V2514 pairing/approval/notification need
local acceptance. A blank/protected Windows capture is not a valid observation;
the helper has no desktop-capture fallback. Confirmed process cleanup is not
action-success evidence.

The Mac production checkout is divergent and dirty according to inherited
history. Its local-only commits/files were unavailable here. No production
reconciliation, merge into `main`, deployment, service restart, or database
cutover was performed.
