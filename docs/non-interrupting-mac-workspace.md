# Task-scoped, non-interrupting Mac workspace prototype

## Live session and OS boundary

Measured on this host: macOS 27.2 (build 26B123), Apple M5, 16 GiB RAM, one built-in 3024×1964 Retina display. The OpenComputer status helper reports Accessibility and Screen Recording permission as already granted. No permission, display, user, sharing, or security settings were changed.

Mission Control Spaces organize windows and switching Spaces changes the desktop being shown; they do not create an independent HID session. The `kCGWindowWorkspace` key that used to identify a window's Space is deprecated and documented as no longer supported. The prototype therefore records that Space state is unverified and does not claim full isolation. See Apple's [Spaces guide](https://support.apple.com/guide/mac-help/mh14112/27/mac/27) and [`kCGWindowWorkspace` reference](https://developer.apple.com/documentation/coregraphics/kcgwindowworkspace).

Accessibility is an app-mediated request: `AXUIElementPerformAction` asks the target control to perform its exposed action, and an app may reject or fail to answer. It does not provide a universal guarantee that every app will avoid activation. The helper checks for permission and the foreground target, observes activation/focus changes, and treats any such change as a failed non-interrupting result. See Apple's [`AXUIElementPerformAction`](https://developer.apple.com/documentation/applicationservices/1462091-axuielementperformaction).

## Scope model

- The persistent Supervisor task ID derives a stable task workspace ID, native session ID, and browser session ID. IDs are recorded in Supervisor events; model-supplied host paths are not accepted.
- Development tasks continue to use the existing `WorkspaceRegistry` immutable snapshot, supervisor authorization, and isolated Linux ARM64 VM flow. The prototype does not add a competing supervisor or a host-side development workspace.
- Browser tasks use a private `0700` profile under the task workspace. Browser launch still requires the existing exact Supervisor approval. Credential-bearing URLs and non-HTTP(S) schemes are refused.
- Native actions require the existing exact `desktop_action` approval and exact bundle/window/selector/precondition/postcondition. `interactionMode=non_interrupting` adds a second exact app allowlist, and permits only a direct `AXPress` on a button. It sends no mouse or keyboard events.

## Compatibility matrix

| Operation | Shared-session behavior | Prototype decision |
| --- | --- | --- |
| Read an allowlisted app's Accessibility tree | Does not request focus; app support and permissions vary | Background-safe for explicit app/window scope; audited |
| Direct `AXPress` on an approved background button | No global pointer/key event; target app could still activate itself | Allowed only when the approved window and button are present in the live Accessibility tree, with two allowlists, exact Supervisor approval, target-not-foreground and recent-input guards, and before/after verification; hidden or unavailable windows fail closed |
| Set a value, focus a control, type text, or press a key | Can alter target focus or send keys into a focused element | Foreground-only; refused in background mode |
| Coordinate click, scroll by pointer, drag | Requires global pointer behavior or screen geometry | Unsupported in background mode |
| Launch the exact configured background-safe test bundle | `activates=false` can leave the process hidden or its window outside the current Space | The prototype verifies the process launch and focus invariants, but it does not treat launch as proof that the window is inspectable or operable. Any follow-up AX action requires a fresh observation and fails closed without a live window |
| Browser research | Default Chrome profile would share tabs/cookies; separate task profile avoids that | Per-task isolated profile; activation and Space behavior still measured per run |
| Active Space verification | Supported public per-window Space identifier is unavailable on this OS | Unverified; no full-isolation claim |

The native result records target state snapshots, `frontmostUnchanged`, `keyboardFocusUnchanged`, input channel, and `spaceStateVerified=false`. If the app activates or focus changes, the result is not reported as a verified background action. Focus restoration is an emergency recovery path and itself counts as interference.

## Later isolation options and measured resource context

- **Another macOS user:** gives a separate account and permission set, but Fast User Switching changes which GUI session owns the physical input. Remote access would need an approved service/configuration, which was not enabled.
- **Another display:** a second physical or virtual display remains in the same logged-in GUI session; it does not create independent keyboard/mouse focus.
- **Graphical macOS VM:** Apple Virtualization supports macOS guests on Apple silicon and a guest graphics device. The restore image provides version-specific minimum CPU and memory requirements. No VM was downloaded or started. On this 16 GiB host, even a 4 GiB guest allocation would reserve 25% of physical RAM before host overhead; actual GUI-session use needs a benchmark before adoption. See Apple's [macOS virtualization guide](https://developer.apple.com/documentation/virtualization/virtualize-macos-on-a-mac) and [graphics API](https://developer.apple.com/documentation/virtualization/graphics).

At measurement time, macOS reported 29% system-wide free memory. Existing QEMU process RSS readings were about 516 MiB for an already-running Android AVD and 13 MiB for the existing ARM64 VM process; these are process RSS readings, not guest memory limits or a benchmark of a graphical macOS VM. Both guests were left untouched. No virtual display, macOS guest, separate user, or sharing service was created.

## Acceptance state

The isolated Android companion paired with the isolated backend. It displayed real Supervisor approval cards; taps on Approve once and Reject were recorded against exact operation digests. An approved launch of the configured fixture completed in 574–648 ms and recorded `frontmost_unchanged=true`, `keyboard_focus_unchanged=true`, and `space_state_verified=false`.

The desktop action acceptance is **not passed**. On macOS 27.2, the launched fixture process was running, inactive, and unhidden, but its Accessibility application root returned zero windows and WindowServer reported its window off-screen. I tested the fixture with [`unhideWithoutActivation()`](https://developer.apple.com/documentation/appkit/nsapplication/unhidewithoutactivation%28%29), `canJoinAllSpaces`, `fullScreenAuxiliary`, and a non-activating panel; the window still did not appear in the live Accessibility tree. Therefore no button click approval was requested or dispatched, no `Counter: 0` to `Counter: 1` transition was claimed, and no claim is made that Thozha can operate arbitrary hidden windows without interrupting the shared session.

The prototype fails closed when a hidden or off-Space target exposes no live AX window. macOS 27 does not provide a supported per-window active-Space identifier, so Space preservation remains unverified. A separate GUI session or another supported OS isolation mechanism is required for the requested acceptance; creating a Mission Control Space alone does not establish independent input or accessibility control.
