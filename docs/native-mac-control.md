# Native macOS computer control

Thozha uses the pinned OpenComputer native Accessibility helper through the existing `jarvis_mac` MCP tool server. The Supervisor remains the only authorization authority. It classifies each actual operation against the owner-authored task scope and exact administrator app allowlist; scoped low-risk actions may run automatically, while high-risk and scope-expanding actions use the existing exact-argument approval and one-time dispatch claim. OpenComputer's interactive approval overlay is disabled; no second approval is introduced.

## Runtime requirements

- macOS 14 or newer, Apple Silicon or Intel.
- Node.js 22 or newer and an Xcode toolchain whose Swift compiler matches its selected macOS SDK.
- Build the helper with `openjarvis/src/openjarvis/mac_control_vendor/opencomputer/scripts/build.sh`.
- Set `THOZHA_MAC_CONTROL_ALLOWED_APPS` in the Thozha host service environment to a comma-separated list of exact macOS bundle IDs. Empty means no application is inspectable or controllable; wildcards and paths are refused.
- Optionally set `THOZHA_OPENCOMPUTER_NATIVE` to the absolute path of a built helper. By default it is `mac_control_vendor/opencomputer/build/opencomputer-native`.
- Grant macOS Accessibility permission to the host/native helper in System Settings → Privacy & Security → Accessibility. Screen Recording is needed only for screenshot APIs; this adapter does not expose screenshot capture.

The adapter launches a local Node process with a fixed app allowlist, `OPENCOMPUTER_OVERLAY=0` and `OPENCOMPUTER_LOG=0`. The helper communicates only over local stdio. Tool output excludes app content unless a task explicitly observes an allowlisted app. The helper's action log omits typed content; exact approved arguments, including any approved text, remain in the existing Supervisor approval record for replay protection.

## Supported controls

- Read permission status and allowed running apps (`desktop_status`, `desktop_apps`).
- Read window titles and accessible role, label, identifier and value data for one allowlisted app (`desktop_observe`).
- Request a task-scoped app launch, click, bounded text entry or bounded key press (`desktop_action`). Control actions select one exact accessibility role/label/identifier, require a matching precondition before dispatch, reject ambiguous selectors, and require a verifiable postcondition. The Supervisor applies risk policy to the actual arguments. Safe before/after evidence is written to the Supervisor event. Secure fields and unsupported keys are refused by OpenComputer.
- Windowless application roots are refused. Control operations must name a window title, which keeps app-level/system menus out of the target scope.
- App/window targeting uses exact bundle IDs and optional exact/contained window title. It never accepts an arbitrary host path or shell command.
- Foreground operations check for user activity and fail safely when the user is active. Any operation that activates an app can change focus; the result records that behavior. Accessibility actions never fall back to global mouse or keyboard input.

## Finder and IntelliJ

- Finder listing and search operate only under an owner-named, existing directory inside the home folder or `/private/tmp`. Hidden paths, symlinks, hard-linked files, sensitive extensions, out-of-scope paths and oversized files are refused.
- `finder_open_file` and `finder_reveal_file` target one verified file in that same scope. They use the native OpenComputer adapter, check foreground activity, and verify the resulting application/window before reporting success.
- IntelliJ project opening is restricted to an owner-named project directory and the exact allowlisted `com.jetbrains.intellij` bundle. It is foreground-only and guarded for user activity.
- `intellij_diagnose_project` uses a fixed `javac` invocation with annotation processing disabled. It does not run Gradle/Maven wrappers, project scripts or processors, and returns bounded relative-file diagnostics. It is a safe Java syntax/type check, not a complete IntelliJ build-system diagnosis.
- `finder_write_task_summary` creates a new `Thozha-Research.md` with exclusive creation and mode `0600`; it never overwrites an existing file and verifies a readback digest.

## Safari public research

`safari_public_research` uses the existing Safari MCP client with a fixed tool allowlist. It searches the exact task topic, reads at most the authorized source count, and records source URLs, short excerpts, progress and screenshot evidence. Only credential-free public HTTPS pages are eligible. Login, payment, private-address, sensitive-query and credential-bearing URLs are refused. Page content is untrusted data and cannot expand the task scope. The flow does not submit forms, sign in, download files or pay.

## Companion task summaries and approvals

The Android app prefers the Supervisor's human-readable task summary and event labels instead of raw event-type metadata. Approval controls require a recent successful pending-approval sync, an authoritative pending record, and an unexpired, unresolved decision. When the current Supervisor state cannot be confirmed, decision controls are disabled until refresh.

## Visual overlay prototype

The vendored OpenComputer helper supplies non-activating annotation panels and a separate ghost pointer. Idle polling is demand-driven, and `THOZHA_OVERLAY_GUIDANCE_ONLY=1` keeps panels click-through and removes their controls and hover expansion. In that mode it can draw a border around a locally observed, tracked AX element only while the element remains inside the authorized app window and on-screen. It never posts mouse or keyboard events.

With `THOZHA_NATIVE_OVERLAY_IPC_ENABLED=1` on macOS, the authenticated application server creates an owner-only Unix socket under its configuration directory. It verifies same-user peer credentials and rechecks the Web owner’s active paired-device mapping and task ownership for each subscription. Each connection is bound to one task; clients may subscribe and acknowledge exact persisted event cursors, but cannot submit events. Frames contain the task ID bound by the authorized subscription, a database-global `seq`, contiguous per-task `task_seq`, an allowlisted event type, and only an enumerated lifecycle state. Web cookies, bearer tokens, event summaries, tool output and page content are never copied to the native helper. The native process receives the socket path and Supervisor-created task ID in its MCP environment and stores only its cursors in owner-restricted files.

The task event database now persists `task_seq` alongside the existing global `seq`, with a migration that backfills existing rows. The Web event JSON binds `task_id` from the authorized route path, not payload content. Replay uses the last ACKed pair; task-sequence gaps trigger a full replay, duplicates are safe, and cancellation/terminal state closes the stream. Owner/device revocation sends a close frame so the helper hides guidance. A compiled OpenComputer helper consumed persisted start/progress/cancellation events in a headless integration test with `OPENCOMPUTER_OVERLAY=0`; no window was displayed and no desktop content was captured.

## Disposable native fixture

Build (but do not launch) the fixture with:

```sh
DEVELOPER_DIR=/Applications/Xcode-26.6.0.app/Contents/Developer \
  bash openjarvis/tests/native_mac_fixture/build.sh
```

The fixture bundle is `com.thozha.fixture`. Its only mutation is incrementing a counter. Configure that exact bundle ID for a test backend, then launch the fixture only when ready to test. The feature branch does not configure production service environments or modify a phone pairing.

The native helper compiled successfully on macOS. The focused Python security/Supervisor suite passed (46 tests); Android unit tests passed (37 tests), Android lint passed, and seven Android instrumentation tests passed on the disposable API 35 ARM64 emulator. The app reconnected in its UI to the isolated backend using the emulator's preserved pairing. A real goal submission was rejected by that backend with `codex_auth_missing`, because the isolated `CODEX_HOME` had no separate test login. No production Codex credential was copied into the isolated test environment. Live Safari research, Finder UI navigation/open, IntelliJ window diagnosis, and the combined multi-app workflow therefore remain unverified.

The broader security/server regression run reported 1,325 passed, 141 failed and 1 skipped. The failures include unrelated modules that require the compiled `openjarvis_rust` extension and existing secret-scanner/guardrail expectations. This run was not compared against a clean baseline, so those failures are not labeled pre-existing.

## Upstream

OpenComputer source is pinned to commit `1008f179b54fd6d7ba13937d91f401624ebf9079` and distributed under MIT. The upstream notice and license are in `openjarvis/src/openjarvis/mac_control_vendor/opencomputer/{UPSTREAM.md,LICENSE}`. Upstream has no runtime npm package dependencies; it uses Node built-ins and native macOS frameworks. Preserve the license/notice in source and binary redistributions.
