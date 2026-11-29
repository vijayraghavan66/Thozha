# Native macOS computer control

Thozha uses the pinned OpenComputer native Accessibility helper through the existing `jarvis_mac` MCP tool server. The Android/Thozha Supervisor remains the only approval authority: every `desktop_action` request is a stored, exact-argument `mcp:jarvis_mac:desktop_action` approval, consumed once by the existing dispatch claim. OpenComputer's interactive approval overlay is disabled; no second approval is introduced.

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
- Request one approved launch, click, bounded text entry or bounded key press (`desktop_action`). Control actions select one exact accessibility role/label/identifier, require a matching precondition before dispatch, reject ambiguous selectors, and require a verifiable postcondition. Safe before/after evidence is written to the Supervisor event. Secure fields and unsupported keys are refused by OpenComputer.
- Windowless application roots are refused. Control operations must name a window title, which keeps app-level/system menus out of the target scope.
- App/window targeting uses exact bundle IDs and optional exact/contained window title. It never accepts an arbitrary host path or shell command.
- OpenComputer avoids raising windows and stealing foreground focus. A control may be focused through its Accessibility action. Thozha does not force an app/window to the foreground; the user may bring the test app forward.

## Disposable native fixture

Build (but do not launch) the fixture with:

```sh
DEVELOPER_DIR=/Applications/Xcode-26.6.0.app/Contents/Developer \
  bash openjarvis/tests/native_mac_fixture/build.sh
```

The fixture bundle is `com.thozha.fixture`. Its only mutation is incrementing a counter. Configure that exact bundle ID for a test backend, then launch the fixture only when ready to test. The feature branch does not configure production service environments or modify a phone pairing.

The live macOS read-only fixture check is verified. A native mutation remains an acceptance gate until the pending Supervisor card is approved from the real Thozha companion UI and the counter's postcondition is observed. Do not consume that approval from a test script or direct API call.

## Upstream

OpenComputer source is pinned to commit `1008f179b54fd6d7ba13937d91f401624ebf9079` and distributed under MIT. The upstream notice and license are in `openjarvis/src/openjarvis/mac_control_vendor/opencomputer/{UPSTREAM.md,LICENSE}`. Upstream has no runtime npm package dependencies; it uses Node built-ins and native macOS frameworks. Preserve the license/notice in source and binary redistributions.
