# Thozha Windows Development Ledger

Last pushed checkpoint before this acceptance pass: `codex/windows-revenue-integration` at `d5823e087c0feb5de0b7c461136747b5f7c8de6f` (2026-12-06). The verified fixes below are being prepared on the same integration branch; PR #3 remains a draft.

The separate `C:\Users\vijay\Projects\Thozha-Beta2` checkout remains preserved on `codex/windows-recovery-preservation-20261206` at `503d1dc0ac8b826215713def953226d9a84df270`. The live services are running from the recovery checkout, not the Beta2 path.

| Workstream | Owner | Status | Evidence / remaining work |
|---|---|---|---|
| Architecture and failure reproduction | Lead + read-only audit agent | Implemented (diagnosis) | Live Web conversation contains all five reported failures. `thozha_web_conversations.py` called model `generate`/`stream` with `tools=[]`; the model instruction explicitly prohibited research and local actions. |
| Atticus integration | Lead | Researched; not integrated | Identified the Windows fork [FindlayHi/atticus-windows](https://github.com/FindlayHi/atticus-windows), a MIT-licensed fork of SaarthurR's Mac project. It combines a C#/WebView2 tray/overlay with a separate Python `winctl.py` controller, and expects a paid Claude plan through Claude Code. Thozha already has a Windows native helper and Supervisor policy; no competing app or control stack was installed or copied. A future adapter can reuse non-privileged UI/voice ideas after compatibility and license review. |
| Unified chat and tool routing | Lead | Implemented (partial) | Web chat now has an isolated live-public-search mode that disables configured MCP servers and shell/exec surfaces; local app control and Supervisor routing remain separate blockers. Add task-backed routes without weakening owner/device checks. |
| Public web/GitHub research | Lead | Authenticated runtime verified (partial) | A real post-reload Web turn researched `SaarthurR/atticus-mac` and linked README, feature guide, and installer; it streamed and stated it had not run/audited the project. Need independent citation verification and a robust public-repository source workflow. |
| Authenticated Codex model | Lead | Authenticated runtime verified | `/v1/info` reports `gpt-6-luna`, `orchestrator`, `multi`; real live turns already succeeded. No provider/auth changes. |
| Live Web app and streaming | Lead | Authenticated runtime verified | Web `http://127.0.0.1:15174`, API `http://127.0.0.1:18000`; both health checks pass. Prior real Web turns streamed and persisted. |
| Memory and image understanding | Lead | Authenticated runtime verified | Owner memory was saved/retrieved; real uploaded image was interpreted. Memory Center does not automatically inject every saved memory. |
| Isolated development worker | Lead + Windows capability audit agent | Integration tested | Worker profile loaded; prior direct worker coding and sealed independent verification each passed. The launcher doctor now verifies the active run record and manager process before reporting the worker loaded, without disclosing its path. Product chat child orchestration remains blocked by Supervisor owner/device mapping. |
| Supervisor, live children, result synthesis | Lead | Blocked | Current Web owner has no real paired-device mapping; protected Supervisor endpoints reject access. No synthetic device identity permitted. |
| Windows HeyClicky | Lead | Implemented; physical verification blocked | Native helper and disposable fixture are built; protocol/geometry self-test passes. The user approved a Calculator/Notepad fixture run, but the active app has no mapped paired device and native desktop is disabled. A direct helper harness would bypass the supported Supervisor gate, so no OS input has been sent. |
| TTS / voice | Lead | Authenticated runtime verified (playback path) | Installed the supported `voice` extra into the active Thozha venv. Real Kokoro synthesis produced a 24 kHz, 178,844-byte WAV (3.73 s audio) after a 123.54 s cold model/phoneme setup; synthesis took 11.12 s. After a managed app restart, Web Listen reported “Speech playback completed.” Speaker audibility still needs the user's physical confirmation. Windows `setup` now installs the locked voice extra; first-run model caching remains cold-start work. |
| Revenue Mode | Lead | Blocked | Runtime reports no Revenue workspace or Upwork profile. In-app Supervisor mapping is also absent. No customer job has been fabricated or submitted. |
| Performance | Lead | Authenticated runtime verified (partial) | Previous simple Codex turns completed in about 5.7–12.4 s. The live Atticus research turn took 44.0 s total and emitted its first model delta after 28.3 s. With Kokoro warm, API server working set was 1,561,481,216 bytes (about 1.45 GiB), Web was about 69 MiB, and measured API CPU increased 0.05 s over a 5 s idle sample. This captures warm voice residency, not peak load. |
| GitHub integration checkpoint | Lead | Pushed and verified | `3d12626e57664e68bc941e3ecb59489659047826` is on `codex/windows-revenue-integration` and PR #3 is a draft. Commit `3d12626e` fixes a platform-neutral launcher doctor regression; its focused test passed locally. |
| Android companion and physical approvals | Lead | Blocked locally; hosted build running | No APK is present locally; Windows has no Java, Android SDK, ADB or connected device. The hosted PR workflow is attempting a pinned ARM64 TDLib build and APK verification; physical pairing/approval remains unverified. |
| Release verification | Lead | In progress | PR run #4 completed with Linux backend, Windows backend, and Playwright jobs failing; macOS source checks passed and the hosted Android ARM64 debug build completed. Root causes are addressed in the current worktree; a new CI run is pending. The Windows workflow's prerequisite scripts are blocked locally by the machine PowerShell execution policy, which was left unchanged. |

## 2026-12-06 Windows acceptance fixes

- Windows workspace import used `SetFileInformationByHandle(FileRenameInfo)` with a relative parent handle; Windows rejects that call with `ERROR_INVALID_PARAMETER`. Replaced it with handle-relative `NtSetInformationFile(FileRenameInformation)`, hardened the original file ACL before moving it into the journal, and restored the original ACL during rollback. Added recovery coverage for a crash immediately after ACL hardening.
- Native Windows workspace acceptance: `tests/tasks/test_windows_workspace_io.py` passed on the physical Windows host (22 passed).
- Windows process cleanup now recognizes the active venv's base interpreter path so a task's isolated Python child is included in confirmed cleanup. `test_codex_sdk_windows_cleanup.py` passed (17 passed).
- Windows platform regression set excluding the PowerShell prerequisite tests passed locally (280 passed, 14 skipped). The prerequisite tests themselves were not rerun with execution-policy bypass.
- Fixed Windows test setup for owner-only ACL checks, current-user patching, and process fakes. The Unix-socket helper-lifetime test now uses a resolved Python executable and is skipped on Windows, where the production overlay socket is intentionally not started.
- The Playwright CI job lacked `ffmpeg`, required by its walkthrough recording. The Web job now installs it with the OCR runtime. Locally verified prompt and Windows helper routing tests passed.
- Current runtime remains healthy on `127.0.0.1:15174` / `127.0.0.1:18000`, reports `gpt-6-luna`, and is running the preserved authenticated Codex configuration. Current sample working set: API 1.56 GB, Vite 70 MB; this is resident memory after voice/runtime use, not peak load.

## Current live runtime

- API child: `openjarvis/.venv/Scripts/python.exe -m openjarvis.cli --quiet serve --host 127.0.0.1 --port 18000 --engine codex_sdk --model gpt-6-luna`.
- Web child: Vite preview on `127.0.0.1:15174`.
- Launcher state: `C:\Users\vijay\AppData\Local\ThozhaCloud\df29d2e4d486-reset-20261206`.
- Worker profile is loaded. Native desktop is disabled. Revenue workspace and Upwork profile are not loaded.
- Current host check: API `/health` returned 200 and `/v1/info` reported `gpt-6-luna`, `orchestrator`, `multi`.

## Read-only investigation workstreams

- Architecture audit: traced normal chat to the explicit empty model tool list and confirmed the separate Supervisor pairing gate.
- Windows capability audit: confirmed helper, voice endpoint, worker implementation and Revenue routes exist, while native desktop, speech, Revenue configuration and device mapping are unavailable or unverified in the active run.

