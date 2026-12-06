# Thozha Windows Development Ledger

Checkpoint reviewed: `codex/windows-revenue-integration` at `ba4c6823c6c50d65eb70de8aeb1c204a6de68f9a` (2026-12-06).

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
| Windows HeyClicky | Lead | Implemented; physical verification blocked | Native helper and disposable fixture compile; protocol/geometry self-test passes. Physical launch/input still awaits action-time confirmation. |
| TTS / voice | Lead | Authenticated runtime verified (playback path) | Installed the supported `voice` extra into the active Thozha venv. Real Kokoro synthesis produced a 24 kHz, 178,844-byte WAV (3.73 s audio) after a 123.54 s cold model/phoneme setup; synthesis took 11.12 s. After a managed app restart, Web Listen reported “Speech playback completed.” Speaker audibility still needs the user's physical confirmation. Windows `setup` now installs the locked voice extra; first-run model caching remains cold-start work. |
| Revenue Mode | Lead | Blocked | Runtime reports no Revenue workspace or Upwork profile. In-app Supervisor mapping is also absent. No customer job has been fabricated or submitted. |
| Performance | Lead | Authenticated runtime verified (partial) | Previous simple Codex turns completed in about 5.7–12.4 s. The live Atticus research turn took 44.0 s total and emitted its first model delta after 28.3 s. With Kokoro warm, API server working set was 1,561,481,216 bytes (about 1.45 GiB), Web was about 69 MiB, and measured API CPU increased 0.05 s over a 5 s idle sample. This captures warm voice residency, not peak load. |
| GitHub integration checkpoint | Lead | Pushed and verified | Last source-code checkpoint `fefafc9a...` is on `codex/windows-revenue-integration`; the remote ref was verified. Local TTS and worker-health acceptance are tracked above. |
| Android companion and physical approvals | Lead | Blocked | No APK is present in Downloads or this checkout; this host has no configured Android SDK/Java/ADB, and no connected device was reported. Physical pairing/approval remains unverified. |
| Release verification | Lead | Not implemented | Run targeted regression and end-to-end acceptance at each integrated checkpoint; do not infer success from unit tests or compilation. |

## Current live runtime

- API child: `openjarvis/.venv/Scripts/python.exe -m openjarvis.cli --quiet serve --host 127.0.0.1 --port 18000 --engine codex_sdk --model gpt-6-luna`.
- Web child: Vite preview on `127.0.0.1:15174`.
- Launcher state: `C:\Users\vijay\AppData\Local\ThozhaCloud\df29d2e4d486-reset-20261206`.
- Worker profile is loaded. Native desktop is disabled. Revenue workspace and Upwork profile are not loaded.

## Read-only investigation workstreams

- Architecture audit: traced normal chat to the explicit empty model tool list and confirmed the separate Supervisor pairing gate.
- Windows capability audit: confirmed helper, voice endpoint, worker implementation and Revenue routes exist, while native desktop, speech, Revenue configuration and device mapping are unavailable or unverified in the active run.

