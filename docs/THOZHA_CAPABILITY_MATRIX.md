# Thozha capability and parity matrix

Last reviewed: 2026-12-03  
Branch: `feature/native-mac-computer-control`  
Evidence baseline: `247a637fe47c224aa44ed90a9be8a657291f5961`, with the follow-up commits on this branch.

This is an evidence ledger, not a feature promise. Status labels describe the strongest verification available in the current checkout and prior isolated acceptance. Mocked or synthetic tests do not establish live OS, microphone, speaker, Android-device, or production acceptance.

| Capability | Status | Implementation | Verification / remaining work |
|---|---|---|---|
| Voice-to-task execution | PARTIAL | `web/src/chat/VoiceDictation.tsx`, `web/src/api/client.ts`, `openjarvis/src/openjarvis/server/api_routes.py` | Web can now dictate into the editable composer through the authenticated same-origin client; a transcript is still user-reviewed and sent through ordinary chat/task policy. It is not a direct privileged voice-to-task path. |
| Push-to-talk | IMPLEMENTED_UNVERIFIED | `android-companion/app/src/main/kotlin/com/jarvis/companion/voice/`, `openjarvis/src/openjarvis/cli/_voice_chat.py` | Android/CLI sessions exist. No live microphone test; Web push-to-talk is not accepted. |
| Dictation | SYNTHETICALLY_TESTED | `web/src/chat/VoiceDictation.tsx`, `openjarvis/src/openjarvis/server/api_routes.py` (`/v1/speech/transcribe`) | Start/stop is explicit; 60-second and 24 MiB client limits, permission/error states, editable final transcript, and cancellation cleanup are tested with mocked media APIs. Raw multipart body is capped before parsing; file data has its own 32 MiB cap. No live microphone or recognition-accuracy test. |
| Speech responses | IMPLEMENTED_UNVERIFIED | `openjarvis/src/openjarvis/server/api_routes.py` (`/v1/speech/synthesize`), `openjarvis/src/openjarvis/speech/` | WAV/provider tests are silent. Request cancellation reaches cooperative backends such as Piper; other providers may continue in their worker thread. No model-backed synthesis or speaker playback acceptance. |
| Voice follow-up conversations | PARTIAL | `web/src/chat/ConversationWorkspace.tsx` | Typed conversations persist and support follow-up. Voice follow-ups and playback-queue interruption need deterministic tests. |
| Screen-context questions | IMPLEMENTED_UNVERIFIED | `openjarvis/src/openjarvis/mac_desktop_mcp.py`, OpenComputer adapter | AX/screenshot tools are permission and task-scope gated. No personal-screen capture was performed. |
| Selected-region understanding | PARTIAL | `openjarvis/src/openjarvis/mac_desktop_mcp.py`, overlay geometry | Geometry is synthetic; selected-region capture and interpretation are not live-accepted. |
| Ghost pointer | SYNTHETICALLY_TESTED | `native-overlay-prototype/`, vendored OpenComputer overlay | Deterministic off-screen geometry/rendering only; no current live overlay display. |
| UI highlighting | SYNTHETICALLY_TESTED | OpenComputer adapter and geometry tests | Fixture placement is tested; live AX-to-overlay placement, display scaling, and window movement remain unverified. |
| On-screen guidance | SYNTHETICALLY_TESTED | `native-overlay-prototype/`, overlay IPC | Synthetic event projection is tested; live display remains deferred. |
| Native app control | PARTIAL | `openjarvis/src/openjarvis/mac_desktop_mcp.py`, `openjarvis/src/openjarvis/security/authorization_policy.py` | A disposable counter fixture was previously accepted with an isolated Android approval. General Safari/Finder/IDE workflows and office-session non-interference are not established. |
| Browser control | PARTIAL | `openjarvis/src/openjarvis/tools/task_browser.py` | One real isolated headless YouTube search returned five URLs. Earlier policy/config failures were fixed; repeatability across multiple independent searches remains unmeasured. |
| Browser DevTools diagnostics | VERIFIED | `openjarvis/src/openjarvis/tools/task_browser.py`, `openjarvis/src/openjarvis/mac_desktop_mcp.py` | A real isolated task-browser fixture reported `app.js:2:3` (`ReferenceError: missingFixtureVariable is not defined`) and the failed fixture request `http://127.0.0.1:1/thozha-fixture-missing.png` (`net::ERR_UNSAFE_PORT`). Persisted events recorded policy authorization, browser start/completion, and task completion. This verifies the headless fixture path, not user Chrome DevTools. |
| Background agents | PARTIAL | `openjarvis/src/openjarvis/server/link_task_runner.py`, `openjarvis/src/openjarvis/engine/codex_sdk.py` | Codex tasks, persisted events, browser-close recovery, and cancellation were live-verified. Child-agent execution is separately missing. |
| Child agents | PARTIAL | `openjarvis/src/openjarvis/tasks/jarvis_supervisor_mcp.py`, `openjarvis/src/openjarvis/tasks/supervisor.py`, `openjarvis/src/openjarvis/server/link_task_runner.py` | A read-only parent can queue up to three owner-bound child Link tasks. Parent/child records and audit events are durable; child scope is `child_read_only`, external MCP/shell are disabled, recursion is blocked, and parent cancellation fences/cleans children. Fourteen focused tests passed. One real isolated Web task also queued and completed a GPT-6 Luna child. The parent returns after queueing and does not await/aggregate child output under concurrency 1; results remain on child task records, and send/kill remain unavailable. |
| Persistent tasks | VERIFIED | `openjarvis/src/openjarvis/tasks/supervisor.py`, `openjarvis/src/openjarvis/server/link_task_runner.py` | Research/coding tasks survived browser closure/reopen; a cancelled task and its events persisted in history. |
| Live progress | VERIFIED | `openjarvis/src/openjarvis/server/thozha_web_supervisor.py`, `web/src/pages/AutonomousWorkspace.tsx` | Persisted task events were observed in Web UI. Chat showed nine real engine delta events in the previous acceptance. |
| Cancellation | VERIFIED | Web cancellation route, `web/src/pages/CancellationStatus.tsx` | A live task was cancelled from Web UI and reopened as CANCELLED; Codex cleanup was confirmed. No VM workspace was staged for that task. |
| Routines | PARTIAL | `openjarvis/src/openjarvis/goals/`, automation APIs | Durable finite-step goal/scheduler components have tests; live restart recovery, notification, and duplicate-prevention acceptance remains. |
| App integrations | PARTIAL | MCP tools and `openjarvis/src/openjarvis/mac_desktop_mcp.py` | Structured integrations exist; reliability and permissions are tool-specific. No universal app-control claim. |
| File processing | VERIFIED | `openjarvis/src/openjarvis/tasks/workspace_bridge.py`, artifact services | Coding changes stayed in the selected disposable workspace. Research/coding ZIPs passed SHA-256 verification; corrupted and unauthorized downloads were rejected. |
| Coding agents | VERIFIED | workspace bridge, `RemoteMcpWorkerClient`, Codex SDK | A disposable project moved from two failing tests to four passing after a real Codex repair; imported changes were limited to selected source files. |
| Research agents | VERIFIED | `openjarvis/src/openjarvis/tools/repository_research.py`, Supervisor | A real task read public sources, wrote a report, and emitted persisted research events. External-source failures remain possible and are reported. |
| Artifact generation | VERIFIED | `openjarvis/src/openjarvis/tasks/artifact_store.py`, Web artifact UI | Actual ZIPs were downloaded through Web UI and verified by SHA-256 and contents. Corruption and cross-task access were tested. |
| Task recovery | SYNTHETICALLY_TESTED | `openjarvis/src/openjarvis/server/link_task_runner.py`, SSE routes | Browser closure/reconnect was live-tested. Backend restart/worker crash has regression tests but was not re-run as live failure injection in this milestone. |
| Mobile approvals | PARTIAL | `android-companion/`, Supervisor approval routes | A harmless isolated fixture approval was previously tapped in Android emulator. Current Web backend was not paired to Android in this milestone; no physical phone was used. |
| Permission controls | SYNTHETICALLY_TESTED | `openjarvis/src/openjarvis/security/authorization_policy.py`, approval store | Exact-operation scope, rejection, cancellation, replay and policy decisions have tests. Browser query/negative-app parsing has an adversarial test. |
| Cross-device status | PARTIAL | Android companion API and Supervisor device mapping | Authenticated routes/UI exist. Current-generation Android-to-backend reconnect/status was not live-accepted in this Web milestone. |
| Floating companion | SYNTHETICALLY_TESTED | `native-overlay-prototype/`, vendored OpenComputer | Geometry, event projection and IPC are headlessly tested. Actual non-activating display and resource cost remain unverified. |
| Resource management | PARTIAL | `openjarvis/src/openjarvis/server/link_task_runner.py` | Worker limits and cleanup/retry paths exist. Live cancellation was observed; stress, memory-pressure and multi-worker performance were not measured here. |
| Local-first privacy | PARTIAL | isolated task browser/workspaces, overlay IPC, speech providers | Task-scoped browser/workspace and owner-scoped IPC paths exist. Piper requires externally provisioned local voices. Cross-provider/Android audio privacy review remains open. |

## Public parity references

- [HeyClicky public site](https://www.hiclicky.com/) describes hotkey-invoked screen context, voice/chat, visual pointing, and background agents. Its [public changelog](https://www.heyclicky.com/changelog) documents changes to annotations, task continuity, task stopping, dictation, and pointer behavior.
- [VoiceOS public site](https://www.voiceos.com/) describes agent and dictation modes and publishes its own audio/transcript privacy statements. These are product claims, not Thozha verification.
- The [original `farzaa/clicky` repository](https://github.com/farzaa/clicky) is MIT licensed, but its README says the newer official HeyClicky application is separate/private. Reuse requires preserving the MIT notice and reviewing each dependency.
- [`jasonkneen/openclicky`](https://github.com/jasonkneen/openclicky) is MIT licensed and documents a local control bridge. Thozha continues to use its existing vendored OpenComputer integration as the native boundary.

## Verification snapshot (2026-12-03)

- Web unit tests: 59 passed; TypeScript production build and ESLint passed. Voice dictation tests use mocked `getUserMedia`, MediaRecorder and fetch; no audio devices were touched.
- The six retained Playwright failures passed in the targeted integrated run; the two control tests and six workspace cases completed with 8 passed total. The child-status panel fixture passed separately (1 passed). The full Playwright suite was not rerun because its earlier run took about 1.9 hours.
- Speech routes/Piper tests: 28 passed after request-cancellation changes; discovery tests had 5 passed in the prior focused run. Static PWA/API fallback tests: 6 passed; child Supervisor/tool integration tests: 14 passed. Android: 45 JVM tests passed, the WSS protocol verification task passed, and Android instrumentation tests compiled; no emulator/device test ran.
- Real isolated child acceptance: parent `eb4bc04cd8984ea5a40531546925f863` completed, then child `959b79a36ed24f9e8f371ded3b20f87f` completed under `child_read_only`. Parent execution took about 15.7 seconds; child execution about 5.4 seconds. Available memory immediately before submission was 2,371 MiB; no host memory gate was overridden.
- Real isolated DevTools fixture task `80b029dae78b489ab86bbcb6e4abb297` completed; events 303–307 recorded authorization, browser start/completion, and Link completion. No personal browser profile was used.
- The Web walkthrough reported 16.7 ms p95 requestAnimationFrame intervals in navigation and 16.7 ms p95 during recorded interactions; this is fixture-browser data, not a universal 60 FPS guarantee.
- Ruff reports 70 E501 findings in the previously checked authorization-policy files; a broader scan finds legacy E501/F findings across old Python files, with zero E501 on lines added since the 247 baseline. No wholesale reformat was applied.
- Two pre-existing overlay IPC pytest processes remain idle in the main worktree after roughly 22 hours. Their owner is unclear, so they have not been terminated.

## Next acceptance gates

1. The six previously failing Playwright cases passed in the targeted integrated run (8 tests total, including the three living-workspace variants). The complete Playwright suite remains unrerun; its prior run took about 1.9 hours. Run the broader suite when the isolated test environment and resource budget are available.
2. Extend the child task slice to support parent result aggregation/resumption and safe follow-up/send/stop operations without exceeding the parent scope; keep unsupported actions fail-closed.
3. Add deterministic transcript, TTS queue cancellation, stop-speaking-versus-cancel-task, and unsupported-language tests.
4. Run Android against an isolated current backend/emulator. No physical-device acceptance is implied.
5. Keep native overlay display, screen capture, live microphone, and speaker acceptance deferred until separately authorized.
