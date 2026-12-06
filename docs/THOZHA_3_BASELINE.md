# Thozha 3.0 baseline and integration plan

## Verified Mark baseline

- Upstream: `FatihMakes/Mark-LVIII`.
- Local working checkout before the branch: `/Users/vijay-25589/Projects/Mark-LVIII`.
- Clean upstream commit: `87ae1c6c50acbbee19020fe646b0f04512a70635`; it matched
  `origin/main` at inspection on 2026-12-06.
- License: CC BY-NC 4.0. This branch is personal and non-commercial.
- Core path: `main.py` owns the asyncio Gemini Live session; `core/action_loader.py`
  registers native actions; `core/plugin_loader.py` manages plugins;
  `core/tasks/` owns durable background tasks and tool-calling; `providers/registry.py`
  discovers provider adapters; `memory/` holds user-controlled memory.
- Current local additions carried from the working installation include the
  Codex CLI one-shot text/tool fallback, Mac microphone launcher metadata and
  secure config writes, YouTube routing and long-URL crash fixes, research
  fallback reporting, and the calm appearance option. These are local changes,
  not upstream Mark behavior.
- Codex CLI fallback is non-streaming and text-only; Gemini Live remains the
  real-time audio engine. No Ollama provider is selected in the user's Mark config.

## Existing Thozha status

The existing Thozha repository remains untouched. Its inspected `main` is
`12282858c9fb5930dffccff855cec16dad1e49e6`. The requested Windows checkpoint
`317afdefaf084b3828cd62c9073754b43d0ff458` exists remotely but must be fetched
and reviewed before any component is reused. OpenJarvis includes a durable
supervisor and Codex SDK engine; Android and Jarvis Link have incomplete
integration boundaries that need acceptance before being advertised.

## Architecture rule

Keep Mark's conversational/audio loop and action dispatcher as the foreground
runtime. Add only bounded background execution behind existing interfaces:

1. Gemini Live handles low-latency voice and conversational turns.
2. A provider adapter may handle one-shot text or coding tasks; it does not
   impersonate a streaming audio model.
3. Long-running tasks use a durable supervisor with bounded workers,
   cancellation, checkpointing and truthful status.
4. Native computer interaction has a single platform adapter and one owner for
   input dispatch. Any visible cursor overlay must be attached to real actions.
5. External source text, screens and repository content remain untrusted input.
6. User credentials and signing identities stay in their original secure stores.

## Incremental sequence

### Phase 1 — Baseline and safety

- Record actual Mark capabilities and regression behavior.
- Review actions, plugins, task tools and permission boundaries.
- Confirm non-commercial scope and component provenance.
- Keep the current Thozha repository and Revenue Mode separate.

### Phase 2 — Reliable providers and development tasks

- Keep Gemini Live as voice primary.
- Make Codex coding-task execution persistent/observable through a supported
  integration where appropriate; retain the already tested CLI fallback for
  bounded text/tool calls.
- Reuse Thozha's supervised worker/task records only after source and sandbox
  review.
- Verify artifacts and builds in a separate bounded verification step.

### Phase 3 — Native interaction

- Reuse Mark's existing actions first.
- Audit Atticus accessibility, coordinate and window-management patterns.
- Implement a single platform adapter and visible cursor overlay only when it
  can faithfully show dispatched actions and honor cancellation.
- Verify macOS, Windows and Linux capabilities separately.

### Phase 4 — Memory, remote client and recovery

- Add reviewed, editable memory and durable conversation/task history.
- Integrate the Android companion only after signed pairing and desktop gateway
  are proven end to end.
- Keep remote/cloud services optional for local voice and desktop actions.

### Phase 5 — Acceptance and packaging

- Run the explicit acceptance scenarios on supported environments.
- Separate automated results from physical Mac, Windows, microphone and Android
  verification.
- Measure voice latency, task startup, memory and idle resource use.
- Keep incremental checkpoints on the user-owned `thozha-3.0` branch. Do not
  open a pull request or merge into `main` unless separately requested.

## Current limitations to carry into implementation planning

- Mark's live voice model can hit per-project Gemini limits; Codex CLI does not
  take over the live audio stream.
- The current Codex CLI adapter is one-shot, non-streaming, text-only, and has
  no vision; longer development tasks need a supported persistent lifecycle.
- Thozha Android pairing is not proven end to end with the desktop gateway.
- Existing Atticus repositories do not provide the requested ghost cursor.
- Native OS permissions are required; never bypass TCC, Accessibility, Screen
  Recording, UAC, MDM or application security prompts.
