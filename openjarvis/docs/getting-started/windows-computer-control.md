# Windows native computer control

Thozha's native Windows adapter uses Windows UI Automation (UIA), Win32 window
identity checks, `PrintWindow`, and `SendInput`. The existing Supervisor still
owns application scope, exact approvals, operation claims and durable audit
events. The Windows transport is selected inside the existing desktop MCP
bridge; the macOS adapter is preserved.

This is source implementation with deterministic protocol tests. A successful
Linux test run is not Windows compile or desktop acceptance evidence. The
Windows CI job builds the helper and a disposable fixture and runs a headless
self-test. It does not interact with a user's desktop. Actual capture, input,
overlay behavior, mixed DPI and cancellation require the interactive acceptance
steps below on Windows.

## Build and configure an interactive host

Use a normal, non-elevated Windows 11 desktop session with the full .NET
Framework 4 assemblies available. The script uses the system's 64-bit C#
compiler and built-in UIA/WinForms assemblies; it does not download a package,
run an application, or request administrator privileges.

From the monorepo root in PowerShell:

```powershell
& .\openjarvis\src\openjarvis\windows_control\build.ps1

$fixture = (Resolve-Path .\openjarvis\src\openjarvis\windows_control\build\Thozha.WindowsFixture.exe).Path
$env:THOZHA_WINDOWS_CONTROL_APPS = @{
    'org.thozha.fixture' = $fixture
} | ConvertTo-Json -Compress

# Optional: use a static target marker instead of the short ghost animation.
$env:THOZHA_WINDOWS_REDUCED_MOTION = '1'
```

The map is exact: application ID to one local absolute `.exe` path. IDs must
have at least three dot-separated parts. The adapter rejects UNC/device paths,
relative paths, traversal, wildcard paths, embedded arguments and duplicate
executable aliases. At most 30 entries are accepted. A malformed entry rejects
the entire map. Runtime checks also reject drive letters mapped to a network
share: both helper and applications must be on a fixed local drive. Nothing
is allowlisted by default.

The default helper is
`openjarvis/src/openjarvis/windows_control/build/Thozha.WindowsControl.exe`.
An administrator may set `THOZHA_WINDOWS_NATIVE` to an explicit absolute helper
path. The helper always shows its target overlay before input; no environment
option suppresses that preview. Do not supply task IDs, parent PIDs or approval
variables yourself. The bound Supervisor process supplies them.

Pass this configuration only to an interactive native host. The source launcher
requires the explicit `start --native-desktop` option for this configuration;
ordinary cloud/source startup keeps desktop input disabled. See
[the monorepo source setup guide](../../../docs/CLOUD_SETUP.md). The host must
use its normal owner-authenticated Web or companion task route. Merely setting
an executable map does not authorize a task or approve an action.

Name the exact application ID in the owner task, for example:

> Inspect `org.thozha.fixture`, window `Thozha Windows Control Fixture`, visually.
> Report its counter. Request the normal exact approval before incrementing
> the counter once, then verify that its value changed from 0 to 1.

The current Windows adapter supports these native tools:

| Tool | Behavior |
| --- | --- |
| `desktop_status` | Checks the interactive helper/UIA capability and scoped foreground app. Window capture remains unverified until requested. |
| `desktop_apps` | Lists visible windows for configured executables, filtered again to the owner's task scope. |
| `desktop_observe` | Returns a bounded UIA control tree for one exact application/window. |
| `computer_use_observe` | Returns that UIA tree and a PNG of the selected window, plus a short-lived observation ID. |
| `desktop_action` | Foreground launch, exact-selector click, ordinary text entry or a bounded Windows key, with before and after assertions. |
| `computer_use_action` | One observed move, click, double-click, right-click, vertical scroll or same-window drag; returns evidence requiring verification. |

Windows tool discovery does not advertise unavailable Safari, Finder, macOS
app-launch, whole-screen capture or Mac browser-wrapper operations. Bounded
keys include `ctrl+l`, `ctrl+f` and `ctrl+shift+i`; Mac Command combinations are
not accepted. Background/non-interrupting native input, application restart,
launch arguments, URL launch and elevated targets are unsupported.

## Native bounds and evidence

The helper holds a named per-user/session mutex for its lifetime, so two helper
processes cannot own desktop input simultaneously. It watches its bound MCP
parent process and exits when that parent ends. It refuses session 0, a locked
or secure input desktop, a foreign-user/session target, an elevated helper or
target, ambiguous windows and mismatched executable paths. It does not set
UIAccess, attach another thread's input queue, change input desktops or invoke
`runas`. Windows UIPI is retained.

A computer child's helper receives only its one inherited application mapping.
Argumentless app/status results are filtered through that persisted scope; a
different foreground application's identity is redacted, including in Mac
before/after snapshots. A child cannot request a second-app approval. A parent
may delegate only from the application scope the owner has already authorized.

Every non-launch action requires the exact target window already foreground.
Recent human input, any held key/button, foreground changes and window geometry
changes stop dispatch. A non-activating, click-through transparent overlay shows
the target and a ghost cursor for 350 ms before input; it does not move the real
cursor. Holding Escape or moving/typing during that preview causes a refusal.
The application task's existing Cancel route stops its bound helper. A native
input batch is short and atomic; this is not a claim that an action already
submitted to Windows can be undone.

The process manifest requests per-monitor DPI awareness V2. UIA/window bounds
use physical screen pixels, including monitors with negative origins. Images
are reduced to at most 1600 pixels on their longest side, and pointer inputs
map screenshot-relative coordinates back through the stored scale and origin.
An input observation is single-use and expires after 12 seconds. The helper
also retains the original UIA runtime identity and revalidates it, its bounds
and the fresh hit target before dispatch; a recycled node index is insufficient.

UIA collection is bounded to 1,500 nodes and a five-second traversal budget.
An incomplete tree cannot authorize native action or screenshot capture. A
provider call can itself block; the parent transport's 22-second request timeout
terminates the helper without retrying the operation. Capture is limited to an
8,192-pixel source edge, 25 million source pixels and a 10 MiB PNG. Text entry
is bounded to 1,000 UTF-16 units. Credential/payment-labelled controls and UIA
password fields are rejected as input targets; their observed values are
redacted, and their known rectangles are blacked out in window captures.

`PrintWindow` asks the selected application to render its own window. There is
no whole-desktop or desktop-crop fallback. Some GPU-rendered, protected or
nonstandard windows may refuse capture or render an incomplete/blank image.
Do not infer UI state from a blank capture. Use fresh accessible state where
available, or report the limitation. The fixture acceptance result does not
prove compatibility with every Windows application.

For `desktop_action`, success requires a fresh UIA postcondition that was not
already satisfied before input. An unmatched postcondition returns unverified
evidence. Pointer action dispatch returns `dispatched_observe_to_verify`, not a
claim that the user's intended result occurred. A computer child that has only
unverified pointer dispatch evidence cannot report verified completion.

Screenshot/observation artifacts use the shared private-file layer: current
user ownership and a protected DACL on Windows, or owner-only permissions on
POSIX. Reparse points, unsafe existing permissions and hard-linked private
files are rejected. The task workspace and one-use observation ID remain the
authority for artifact access.

## Interactive acceptance on the disposable fixture

Build and configure as above. Start the fixture explicitly in the same normal
desktop session:

```powershell
& $fixture
```

Use a normal owner task in the application, with only `org.thozha.fixture` in
scope. Keep other applications out of the test. Record native events and image
artifacts for these checks:

1. Observe the exact fixture window. Confirm the returned PNG contains only
   that window, the counter reads 0 and the password fixture is redacted.
2. Approve one `desktop_action` click on the observed Increment counter button.
   Bind the before assertion to the `Counter: 0` label and expected assertion
   to `Counter: 1`. Confirm the ghost/target preview is visible, the physical
   click occurs once and a fresh UIA postcondition reports Counter: 1.
3. Enter a harmless short string in Fixture text using its observed selector
   and verify the exact resulting UIA value. Confirm the credential field is
   refused and no characters reach it.
4. Move the window between monitors with different scaling and, when available,
   a monitor left of the primary display. A stale observation must be refused;
   take a fresh observation before testing a target near the window edge.
5. During the target preview, move the physical mouse or hold Escape. Confirm
   no click is dispatched. Switch foreground apps before dispatch and confirm
   refusal. Cancel the owner task and confirm the helper and overlay exit.
6. Start a second scoped task while the first helper owns the desktop. Confirm
   it reports busy rather than injecting concurrently. Verify a locked/secure
   desktop and an elevated target are refused without attempting a bypass.

`mac.desktop.visual_observed` records image/UIA evidence;
`mac.desktop.dispatch_completed` with `success=true` and `verified=true`
records verified selector action evidence. A
`mac.desktop.computer_use_action_dispatched` event remains unverified. The
historical event prefix is retained for compatibility on both platforms.

## Reproducible tests

From `openjarvis/` after the locked environment has been installed:

```powershell
& .\src\openjarvis\windows_control\build.ps1
uv run --no-sync pytest tests/security/test_windows_desktop.py -q
```

The build also compiles `Thozha.WindowsFixture.exe`, but never launches it.
`Thozha.WindowsControl.exe --self-test` exercises geometry, x64 INPUT layout,
protocol bounds, exact path configuration, key bounds and state assertions. It
does not create an overlay, capture a screen, query UIA or send input. The
Python tests exercise transport isolation, one-task helper reuse, authorization
and schema denials, exact evidence persistence, the six-tool computer-child
boundary and preservation of the existing exact approval route.

## Windows API references

- [Microsoft UI Automation overview](https://learn.microsoft.com/en-us/dotnet/framework/ui-automation/ui-automation-overview)
- [PrintWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-printwindow)
- [SendInput and UIPI](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
- [SetProcessDpiAwarenessContext and per-monitor awareness](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setprocessdpiawarenesscontext)
