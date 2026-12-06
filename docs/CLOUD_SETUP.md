# Thozha source setup and platform verification

This guide applies to the Thozha monorepo. The backend project is in
`openjarvis/`, the current Web workspace is in `web/`, and the Jarvis Link host
source is in `jarvis-link/host/src/`. The inherited OpenJarvis installer under
`openjarvis/deploy/windows/` defaults to a different upstream repository and
assumes a single-project directory layout. Use the scripts below for this
checkout.

The scripts create a separate development instance. They do not reconcile or
restart an existing installation, expose a public listener, provision an agent
worker, sign into a model provider, copy credentials, or grant native desktop
permissions. Source setup is not evidence of live computer-control acceptance.

## Requirements and locked installation

Use Git, Python 3.12, uv, and Node.js 22.12 or newer. The source supports other
Python versions, but 3.12 is the reproducible baseline used by these scripts and
CI. Use Rust stable for the real `openjarvis_rust` extension. Native Windows
builds also need the Visual Studio x64 C++ build tools. The extension is a
required runtime dependency of several backend security, storage, and learning
components; a Python-only install must not be called a complete backend build.

On Linux or macOS, from the monorepo root:

```sh
bash scripts/platform/thozha.sh setup --build-rust
bash scripts/platform/thozha.sh doctor
```

On Windows PowerShell:

```powershell
.\scripts\platform\thozha.ps1 setup --build-rust
.\scripts\platform\thozha.ps1 doctor
```

`setup` uses `uv sync --locked` inside `openjarvis/`, then `npm ci` and
`npm run build` inside `web/`. It installs the `dev`, `server`,
`inference-cloud`, `codex-sdk`, `framework-comparison`, `documents`, and
`voice` extras. The `voice` extra provides local Kokoro text-to-speech; its
model and English phoneme data are downloaded and cached on the first Listen
request, so first playback can take a couple of minutes on a fresh install.
`--build-rust` adds the locked `desktop-native` dependency group. It does not
install every optional inference engine or download model weights.

For a restricted environment that cannot build Rust yet, run `setup` without
`--build-rust`. This supports appropriate source/unit checks, while `doctor`
reports the missing extension and `start` refuses an incomplete runtime.
`setup --without-web` is available for a backend-only test environment.

Document extraction uses the `documents` Python extra. Image OCR also requires
a real Tesseract executable. Linux CI installs the distribution's
`tesseract-ocr` package. See
[`openjarvis/docs/getting-started/document-extraction.md`](../openjarvis/docs/getting-started/document-extraction.md)
for supported formats, limits, platform setup, and runtime availability. An
unavailable OCR executable is a capability limitation, not a successful OCR
result.

## Private configuration and model authentication

`doctor` is read-only. It reports the presence of dependencies, Web build, and
configuration, without printing credentials. It exits with code 2 if required
setup is missing. Authentication is always reported as unverified until a real
model turn is independently checked.

Configure a Web owner in an interactive terminal:

```sh
bash scripts/platform/thozha.sh configure
```

```powershell
.\scripts\platform\thozha.ps1 configure
```

The command prompts twice for a password of at least 12 characters and stores
only the existing backend's PBKDF2 password hash. The owner ID is `owner`.
Existing configuration is never silently replaced. The default state directory
is a checkout-specific subdirectory under `~/.local/state/ThozhaCloud/` on
Linux/macOS, or `%LOCALAPPDATA%\ThozhaCloud\` on Windows. It is outside the
checkout. POSIX permissions are owner-only; Windows uses an explicit
current-user DACL rather than assuming `chmod` protects NTFS data.

An optional `--state-dir` must be absolute, dedicated, outside the repository,
and must not traverse symlinks. Put it before the action and use the same value
for every command:

```sh
bash scripts/platform/thozha.sh --state-dir /absolute/private/thozha-dev configure
bash scripts/platform/thozha.sh --state-dir /absolute/private/thozha-dev status
```

The default model runtime is the existing `codex_sdk` adapter with
`gpt-6-luna`. The default Codex directory is a new empty `codex-home/` under the
private state directory. Complete the official Codex sign-in yourself for the
account and directory you intend this instance to use. The launcher does not
copy an existing credential, sign in automatically, or modify the shell's
global Codex environment.

If you deliberately want this instance to use an already authorized local
Codex directory directly, specify its absolute path at initial configuration:

```sh
bash scripts/platform/thozha.sh configure --codex-home /absolute/authorized/codex-directory
```

This is an explicit local configuration choice. CI never uses this option or
receives provider credentials. An `auth.json` file is preflight evidence only;
the launcher does not claim that its account is valid or that inference works.

## Start, status, and stop

```sh
bash scripts/platform/thozha.sh start
# In a second terminal:
bash scripts/platform/thozha.sh status
bash scripts/platform/thozha.sh stop
```

```powershell
.\scripts\platform\thozha.ps1 start
# In a second terminal:
.\scripts\platform\thozha.ps1 status
.\scripts\platform\thozha.ps1 stop
```

`start` stays in the foreground. Ctrl-C requests shutdown. The default API is
`http://127.0.0.1:18000`; the Web workspace is
`http://127.0.0.1:15174`. `configure --api-port ... --web-port ...` can select
different unprivileged loopback ports. Occupied ports cause refusal, not the
termination of another program. Vite uses its existing Web-route proxy
allowlist and exact configured origin.

The launcher normally allows 45 seconds for both health checks to pass. An
isolated development controller with measured slow startup can explicitly use
`start --startup-timeout-seconds 120`. Only integer values from 45 through 120
are accepted, before any runtime state or child process is created. The selected
allowance is recorded in `run.json` and `status`; older run records retain the
45-second interpretation. The deadline remains finite, and failure still stops
this launcher's owned children. This option changes only the startup health
window. It does not change model/job deadlines, expense budgets, worker quotas,
isolation, provider access or approval requirements. Confirm actual API/Web
health and model execution separately; a longer allowance is not acceptance.

Only the API process receives the private password hash. The Web process gets
the loopback upstream address. Unrelated API keys and production service
settings are removed from child environments. The backend's source path also
includes `jarvis-link/host/src`, so it does not depend on a developer's Mac
directory. Default startup uses background mode and disables companion network
listeners and native overlay IPC. Native app policy is enabled only by the
explicit option below. Existing Supervisor authorization is not relaxed.

An isolated controller that reaches its model provider through a separately
managed restricted local gateway can opt in explicitly:

```sh
bash scripts/platform/thozha.sh start --provider-proxy http://127.0.0.1:3128
```

Only canonical HTTP on literal `127.0.0.1` and an explicit port from 1024 through
65535 is accepted. Credentials, alternate hosts, paths, queries and fragments
are refused. This sets upper/lowercase HTTP(S) proxy variables only for the API
process, with a fixed loopback bypass. It does not inherit ambient proxies or
TLS overrides and does not pass the gateway to Web. The launcher neither
creates the proxy nor grants guest network access: its exact destination
allowlist, isolation and real reachability must be verified separately. Do not
use this option to replace worker network restrictions with unrestricted egress.
The run record reports only whether the option was configured.

If the managed gateway uses a reviewed private certificate authority, provide
its public certificates explicitly with `--provider-ca-certificate`:

```sh
bash scripts/platform/thozha.sh start \
  --provider-proxy http://127.0.0.1:3128 \
  --provider-ca-certificate /absolute/private/config/provider-ca.pem
```

The selected PEM must use the existing owner-private file boundary and contain
only public certificates: at most 1 MiB and 256 certificates, with at least one
CA. Private keys, other configuration, symlinks and unsafe file permissions are
rejected. Select this trust only after checking its provenance; the option does
not discover or approve a new CA. The launcher saves the exact reviewed bytes in
a digest-named private snapshot and refuses a conflicting existing snapshot.
Later edits to the input file do not change an already selected snapshot.

Only the API process receives `CODEX_CA_CERTIFICATE` and `SSL_CERT_FILE`, allowing
Codex and the HTTPX research client to use the explicit trust bundle. Web does
not receive these values, and ambient CA settings remain filtered. Normal TLS
certificate and hostname checks stay enabled. Include the required public roots
in the selected bundle; HTTPX treats `SSL_CERT_FILE` as its trust source. The run
record exposes the configured flag and public bundle digest, not the PEM bytes.
This configuration does not establish a valid provider session or working model
turn. OpenAI documents the Codex setting in its
[authentication guidance](https://learn.chatgpt.com/docs/auth#custom-ca-bundles).

Runtime metadata binds each managed process to its PID, creation time,
executable, and exact argument vector. `stop` sends a private request for the
current run; it does not send a signal to an unchecked PID. A crashed manager
with a surviving child is reported for inspection rather than treating that
process as a new launch. Neither `status` nor `stop` deletes conversation,
task, pairing, or authentication data.
Validated native application executable trees are preserved during shutdown,
including applications launched by a helper. Cleanup is limited to owned
runtime processes; an unconfirmed process tree retains its run record for
inspection.

Logs are owner-private files under the chosen state directory. They can contain
application diagnostics; do not commit or publish the state directory. The
development launcher has no automatic update, rollback, scheduled-service,
database import, or production-promotion operation.

### Interactive native Windows startup

After setup, owner configuration, and the chosen Codex sign-in are complete,
run these commands in the interactive Windows owner's PowerShell session:

```powershell
& .\openjarvis\src\openjarvis\windows_control\build.ps1
$fixturePath = (Resolve-Path .\openjarvis\src\openjarvis\windows_control\build\Thozha.WindowsFixture.exe).Path
$env:THOZHA_WINDOWS_CONTROL_APPS = @{ 'org.thozha.fixture' = $fixturePath } | ConvertTo-Json -Compress
$env:THOZHA_WINDOWS_REDUCED_MOTION = '1'
.\scripts\platform\thozha.ps1 start --native-desktop
```

The build compiles the helper and disposable fixture, and runs a deterministic
helper self-test. It does not launch the fixture or exercise desktop input.
The explicit start option sets `THOZHA_BACKGROUND_ONLY=0` for this managed API
instance and passes only its configured app mapping, helper path, and reduced
motion setting. The optional `THOZHA_WINDOWS_NATIVE` must name an existing
absolute `.exe` helper; the default is the helper built above. A missing helper,
empty/malformed mapping, or invalid reduced-motion setting refuses startup.
Application IDs must map to exact local absolute executable paths; wildcards,
arguments, UNC paths, and automatic all-app authorization are unavailable.

Only the disposable fixture is configured by this example. Native operations
still pass through the owner task, exact action approvals, fresh observation,
desktop serialization, human-input interruption, and postcondition checks.
Caller-provided task IDs or approval flags are not forwarded by the launcher.
Use the same `status` and `stop` commands for either startup mode; status records
whether this run enabled the native adapter. Real UIA capture/input, DPI,
foreground ownership, and ghost-cursor acceptance must still be performed on
Windows. Compilation and startup alone do not establish those results.

macOS can use the same `start --native-desktop` option after building the
existing helper and explicitly setting `THOZHA_MAC_CONTROL_ALLOWED_APPS` to
exact comma-separated bundle IDs. `THOZHA_OPENCOMPUTER_NATIVE` may select an
existing absolute helper path. No app allowlist is inferred or enabled by
default. Linux startup currently supports background operation.

## Reproducible verification commands

Run Python commands inside `openjarvis/` after locked installation. Use
`uv run --no-sync` for verification so an accidental change of extras cannot
resynchronize the environment and remove an installed optional dependency.

```sh
uv run --no-sync pytest ../scripts/platform/tests -q
uv run --no-sync pytest tests/engine/test_codex_sdk_portable_paths.py -q
uv run --no-sync pytest tests -n 2 -q --tb=short \
  -m 'not live and not cloud and not hub and not live_channel and not live_external and not docker and not modal and not nvidia and not amd and not apple and not macos15'
```

The excluded markers declare credentials, model servers, dataset downloads,
Docker, hosted compute, or hardware that ordinary CI does not provide. This
selection is not a list of ignored defects. An unmarked failure remains a
failure. Do not waive the old 56-failure baseline: the source ledger records
later targeted repairs, and a fresh full run must establish the new result.
The Ollama-dependent skill cases are already marked `live`.

For a Linux diagnostic run that must not contact any IP network, use the
fail-closed kernel guard after installing dependencies. The packaging regression
also builds a genuine sdist and wheel in an isolated build environment, so uv's
cache must contain the declared Hatch build requirements before networking is
disabled. Seed the recorded build tools into a separate disposable environment
without changing the backend's installed runtime:

```sh
uv venv /tmp/thozha-build-tools --python 3.12
uv pip install --python /tmp/thozha-build-tools/bin/python \
  --index-url https://pypi.org/simple \
  -r ../scripts/cloud/build-tools-requirements.txt
```

Then run the unchanged network guard:

```sh
.venv/bin/python ../scripts/cloud/offline_backend.py --self-test
PYTHONPATH=src:../jarvis-link/host/src .venv/bin/python ../scripts/cloud/offline_backend.py -- \
  .venv/bin/python -m pytest tests/channels/test_channel_contract.py \
  tests/channels/test_whatsapp_baileys.py -q
```

This requires `libseccomp` and blocks IPv4/IPv6 socket creation in the entire
descendant process tree, including npm/Node subprocesses. It removes ambient
provider/proxy environment variables and refuses to run if its self-test fails.
It also blocks localhost IP sockets, so a full run under this guard can expose
environment-dependent integration failures. Record those separately; do not
weaken an assertion or count that run as localhost acceptance. Normal CI uses
the declared marker selection with mocked external boundaries and no secrets;
it is not a claim of kernel-enforced network isolation.

The nine reviewed localhost-only diagnostic fixtures can be checked separately
from the monorepo root:

```sh
openjarvis/.venv/bin/python -I scripts/cloud/reviewed_loopback_checks.py
```

This fixed-selection script allows literal loopback TCP only, rejects DNS and
program launches, clears ambient credentials, and verifies its exact collected
test IDs. It uses standard Python networking and explicitly leaves the unrelated
optional Codex engine unavailable; no real provider, browser, npm, or OpenCode
process is launched. Its CPython audit checks are not a kernel sandbox for
arbitrary code and do not weaken `offline_backend.py`. Run the ordinary CI
command on a suitable host for general transport and native Unix IPC acceptance.

Web verification from `web/`:

```sh
npm ci
npm run lint
npm run typecheck
npm test
npm run build
npx playwright install chromium
THOZHA_E2E_PYTHON=/absolute/checkout/openjarvis/.venv/bin/python npm run test:e2e -- --workers=1
```

The last line is POSIX shell syntax. On Windows, set the task-specific
`THOZHA_E2E_PYTHON` variable to the checkout's `.venv\Scripts\python.exe` in
that process before running the same npm command. The Web fixture must use the
backend interpreter; a system interpreter without `tomlkit`, FastAPI, or the
document extras is not equivalent. Build `web/dist` before preview/E2E.
Playwright starts four loopback fixture services and uses a deterministic
inert engine; passing it does not prove real Codex execution or native clicks.

## Root CI and what each lane proves

`.github/workflows/thozha-ci.yml` is the active monorepo entry point. The
inherited workflows under `openjarvis/.github/workflows/` remain upstream
reference material and are not repository-root Actions workflows. The new
workflow uses read-only repository permission, disables persisted checkout
credentials, and has no release or deployment step. The inherited macOS helper
build retains its local ad-hoc signature; CI receives no signing certificate.

| Lane | Executes | Does not establish |
| --- | --- | --- |
| Linux backend | Locked backend with real Rust extension, critical Ruff checks, source-launcher process tests, full credential-free pytest selection | Provider authentication, a provisioned sandbox worker, physical computer control |
| Web | Locked Node packages, lint/typecheck/unit/build, Chromium fixture acceptance with real OCR runtime | Real model inference or desktop input |
| Windows backend | Native Rust/helper compilation; portable core, launcher, worker profile and plan binding; current-user ACLs; parent-relative reparse refusal; bounded snapshots; journal crash/recovery tests; supervised child and cancellation tests | Real app capture/input, physical DPI/focus/ghost-overlay acceptance, authenticated model execution |
| macOS source | Swift overlay/installer tests, native helper compilation, selector tests, bounded Python private-storage/worker-plan/child/launcher compatibility selection | Displayed overlay, mouse input, permissions, focus preservation, personal apps |
| Android contracts and native packaging | Real production Kotlin contracts; pinned ARM64 JNI source build or verified exact cache; SDK 37 debug assembly, app JVM tests, existing assertion harnesses, instrumentation-source compilation and lint; optional FCM source validation without credentials | Keystore/device behavior, running TDLib on a phone, physical approval taps, or FCM delivery |

Path selection avoids rebuilding unrelated platforms for a small edit. An
unresolvable comparison, a new branch, or manual workflow dispatch runs all
lanes. Test XML and browser failure evidence are uploaded where applicable.
Development branches run through pull requests; push jobs are limited to
`main` and `codex/production-integration` to avoid duplicate expensive jobs.
A workflow definition is not a successful hosted run; record the actual run
URL and commit after GitHub executes it.

Windows task-private browser/observation/analysis storage uses the configured
OpenJarvis home and a native current-user SID/protected-DACL check. It rejects
reparse points and hard-linked private files; existing unsafe permissions are
not silently repaired. Descendants open one component at a time through
`NtCreateFile`, relative to a held parent, with mandatory `OBJ_DONT_REPARSE`.
The adapter checks exact completion and create/open disposition and never
retries without that flag. Directory handles request `FILE_TRAVERSE` and deny
deletion sharing; metadata-only handles are not treated as rename guards.
POSIX storage likewise walks ancestors through `O_DIRECTORY | O_NOFOLLOW`
descriptors and performs leaf creation through the held parent.

Project ZIP delivery uses the same private-file boundary on each platform.
The archive is created exclusively, flushed, and only then published by its
SQLite metadata transaction. It does not require POSIX `fchmod` or directory
handles on Windows. A complete archive left by an interrupted publication can
be reused only when its bytes exactly match the authorized export. An incomplete
or changed unindexed archive is preserved and reported for review, never
overwritten. Existing unsafe storage permissions are refused rather than reset.

Every download rechecks the task/device binding, private file type, size, and
checksum. Expired archives are hidden even when a process holds a file open.
Cleanup retains the metadata until the exact recorded file has been deleted or
is already missing, allowing later retries after a restart. Changed bytes,
hardlinks, reparse paths, or additional NTFS streams are preserved. Windows
cleanup uses the original held handle with `DELETE` access and
[`FILE_DISPOSITION_INFO`](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_disposition_info);
stream checks use
[`FILE_STREAM_INFO`](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_stream_info).
Native creation, reopen, expiry, sharing-conflict, and stream-preservation cases
are included in Windows CI; Linux results do not establish those native results.

Windows project snapshots, bounded artifact reads, process locks, and approved
imports now have a native implementation. **Project workspaces are restricted
to local NTFS.** ReFS and other filesystems return
`WORKSPACE_FILESYSTEM_UNSUPPORTED`; the journal deliberately does not treat a
64-bit legacy file index as a unique ReFS identity. UNC paths, mapped drive
aliases, reparse points, hardlinks, special file attributes and alternate data
streams are refused. Regular project files keep their current-owner DACL and
integrity policy; an unrepresentable policy is a refusal, not a permission reset.

Windows import uses **journaled replacement, with a brief interval in which the
target name is absent**. It is not an uninterrupted atomic replacement. After
the supervisor commits its import intent, a private immutable journal binds
the exact patch, parent/file identities, hashes, lengths and original access
policy. The original handle is renamed to a unique backup; the staged handle
is renamed into the vacant target. Both operations use a held destination
directory and `ReplaceIfExists=False`. A disposable preflight proves that the
required guarded rename works before moving the original. No blind
`ReplaceFileW`, overwrite rename, or zeroed POSIX-flag fallback exists.

Any concurrent new target remains untouched. Recovery verifies the recorded
objects and restores the original with no-replace renames; a changed object
keeps the backup and an explicit recovery conflict. The native journal survives
until the supervisor's durable `IMPORTED` commit or verified rollback. Committed
cleanup never reopens or overwrites the live target. A process crash before a
native journal is created can leave an unreferenced private stage; automatic
cleanup never guesses which unknown sibling file it may delete. Multi-file
imports are recoverable, not a filesystem-wide atomic transaction.

These Windows paths are implemented and covered by real native test cases in
the Windows CI lane. **They have not been executed on Windows in this Linux
workspace.** Native acceptance covers ordinary NTFS reads and ACLs, both sides
of each import/rollback rename, concurrent target insertion, changed backup
and identity conflicts, interprocess locks, and held-parent junction conversion.
Linux collection skips those cases; a skip is not native acceptance. Relevant
API contracts are Microsoft's [OBJECT_ATTRIBUTES](https://learn.microsoft.com/en-us/windows/win32/api/ntdef/ns-ntdef-_object_attributes),
[FILE_RENAME_INFO](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_rename_info),
and [file identity limitations](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/ns-fileapi-by_handle_file_information).

## Android source build and packaging

The app targets SDK 37, uses AGP 9.1.1 and Gradle 9.3.1, and compiles with Java
17. Its ordinary `preBuild` refuses a missing
`app/src/main/jniLibs/arm64-v8a/libtdjni.so`. The checked-in Java bindings must
match the native TDLib revision; a nonempty but incompatible library is not a
valid substitute. The Sherpa AAR is already tracked. No model weights or
Firebase project configuration are required by the default build.

The pinned Linux build recipe is
[ANDROID_TDLIB_BUILD.md](ANDROID_TDLIB_BUILD.md). Install its official SDK/NDK/
CMake and host prerequisites, then build and independently verify the real
native input from the repository root:

```sh
python3 scripts/cloud/build_android_tdlib.py \
  --sdk-root "$ANDROID_SDK_ROOT" \
  --work-dir /absolute/disposable/thozha-tdlib-build --jobs 2
python3 scripts/cloud/build_android_tdlib.py \
  --sdk-root "$ANDROID_SDK_ROOT" \
  --work-dir /absolute/disposable/thozha-tdlib-build --verify-existing
```

The recipe pins TDLib to the revision embedded in the tracked Java API and uses
OpenSSL 3.5.10. It verifies source hashes, the OpenSSL release signature and
expected primary fingerprint, exact generated Java bindings, AArch64/JNI
output, and a completed build manifest. Native binaries and toolchain caches
are generated outside version control. A cache hit must match the recipe,
bindings, target and actual binary bytes. Missing or stale provenance is a
failure, not permission to bypass `preBuild`.

The independent JVM project compiles selected production source files in place,
including the Link runtime, with no Android stubs or copied logic. It runs the
JUnit goal/notification cases and executable development, task-notification,
server-profile and Link protocol assertion harnesses:

```sh
bash android-companion/gradlew --no-daemon --max-workers=2 \
  -p scripts/cloud/android-contracts check
python3 -m unittest discover -s scripts/cloud/tests -p test_build_android_tdlib.py -v
python3 scripts/cloud/android_artifacts.py
```

The inventory still prints `apk_built: false` because it checks prerequisites,
not Gradle's outcome. Once genuine inputs pass verification, run the normal app
tasks from `android-companion/`:

```sh
bash gradlew --no-daemon --max-workers=2 \
  :app:assembleDebug :app:testDebugUnitTest :app:lintDebug \
  :app:verifyLocalAi :app:verifyVoicePolicy \
  :app:verifyPairingInvitationProtocol :app:verifyServerProfiles \
  :app:verifyTaskEventWssProtocol :app:verifyDebugTaskPayload \
  :app:verifyTaskNotifications :app:compileDebugAndroidTestKotlin
bash gradlew --no-daemon --max-workers=2 \
  :app:compileDebugKotlin -PthozhaValidateFcmSources=true
```

The second command only compiles the optional messaging source against the real
Firebase SDK. Without an actual local Firebase configuration,
`FCM_CONFIGURED` and the messaging service remain disabled. It neither creates
a Firebase project nor proves push delivery. Normal push use requires explicit
owner configuration and consent; see
[NOTIFICATIONS.md](../android-companion/NOTIFICATIONS.md).

CI runs the inexpensive contract and recipe tests first, installs the pinned
SDK toolchain, and builds JNI on an exact cache miss. Every restored output is
verified before packaging; there are no broad cache fallback prefixes. Missing
other required inputs explicitly fail the job. Its native build uses two jobs
and a bounded workflow timeout. APK/test/lint/native-provenance evidence is
uploaded after actual tasks, while the normal packaging guard remains enabled.
A zero-test JUnit task is not a substitute for the executable assertion
harnesses. Compiling instrumentation sources does not execute device tests.

The cloud session's current build/test outcomes are recorded separately in
[CLOUD_DEVELOPMENT_EVIDENCE.md](CLOUD_DEVELOPMENT_EVIDENCE.md). A debug APK uses
`com.jarvis.companion.debug`; it is not a release signed with Vijay's existing
installation identity. Preserve the installed companion's signer and data
when accepting an update. Native source compilation, JVM tests, lint and APK
assembly do not establish Android Keystore, microphone, TDLib startup,
notification delivery, pairing or physical approval behavior.

## Worker and secret-free handoff

The source launcher accepts a worker only through an explicit startup option.
It strips ambient worker settings, validates the chosen private version 1
profile, and publishes exactly the source files selected on that command line
as one development workspace preset. Configuration validation does not connect
to SSH, stage files, create a task, authorize an operation, or prove isolation.
The Supervisor remains the approval authority.

The current version 1 SSH profile, fixed guest layout, required systemd
restrictions, immutable verifier snapshot, and live acceptance checks are
documented in [`DEVELOPMENT_WORKER.md`](DEVELOPMENT_WORKER.md). This launcher
does not provision that guest or automatically enable its configuration. After
the independently provisioned worker passes those checks, start the separate
instance with its private profile and explicit relative files:

```sh
bash scripts/platform/thozha.sh start \
  --worker-config /absolute/private/worker.json \
  --workspace-file calc.py --workspace-file tests/test_calc.py
```

```powershell
.\scripts\platform\thozha.ps1 start `
  --worker-config C:\Private\ThozhaWorker\worker.json `
  --workspace-file calc.py --workspace-file tests/test_calc.py
```

The profile's `workspace_root` is the local project root. Files are relative to
that root; hidden paths, traversal, duplicates, and unbounded selections are
refused. Include the existing tests and any selected imports/fixtures they need.
The preset is called **Selected development workspace** in the Web workspace.
Use the normal owner/device pairing and development task flow to request a
change. This option also supplies the same fixed selection to companion
development requests; it does not permit the phone to choose an arbitrary
host filesystem path. A completed profile check is recorded as
`worker_profile_loaded`, not as verified worker execution. The option may be
combined with `--native-desktop` when both capabilities have been configured.

See [CHILD_AGENTS.md](CHILD_AGENTS.md) for the coding/verifier handoff and
[CLOUD_LOCAL_ACCEPTANCE.md](CLOUD_LOCAL_ACCEPTANCE.md) for migration, platform,
pairing, and rollback procedures.

The original remote worker configuration uses exactly three fields:
`identity_file`, `known_hosts_file`, and `workspace_root`. The template
[`legacy-worker-config.example.json`](../scripts/cloud/legacy-worker-config.example.json)
contains paths only and is intentionally not a usable credential. The original
adapter pins its loopback SSH endpoint, guest worker executable, and workspace
root. Changing placeholder paths alone does not provision an isolated worker
or make that transport cross-platform. Use the current adapter's complete
version 1 configuration and verified preflight for a separately provisioned
worker; do not widen a legacy endpoint or drop host-key verification merely to
make a test pass.

For any supported worker handoff, record its runtime/toolchain versions,
immutable source commit, allowed workspace, command allowlist, network policy,
process cleanup behavior, UID/container isolation, and test results. Keep SSH
keys, provider tokens, real pairing records, device secrets, and production
databases out of the repository and CI artifacts. Verify rejected path
traversal, unauthorized commands, cross-owner tasks, cancellation, timeout,
and descendant cleanup before enabling real code execution. The presence of
`bwrap`, Docker, SSH, or a VM process by itself is not evidence of isolation.

[`environment.example`](../scripts/cloud/environment.example) documents only
non-secret test variables. It is not automatically sourced by the launcher and
must not be presented as a configured live worker.
