# Thozha 3.0 Overnight Progress

Updated: 2026-12-05 04:11 IST. Branch: `feature/native-mac-computer-control`. Starting commit: `f6197ed7a266ea304cf4224071661d6f5708a888`. Latest pushed checkpoint: `9c13a830`.

This ledger records work on the development branch only. Production Thozha was not restarted or modified, and no physical Android device or user application was touched.

## Current checkpoint work

- Preserved the existing durable parent-synthesis implementation and added parent-bound aggregation for `research_child` results. Synthesis accepts only the exact capability set for the child role; a public-research child is accepted only beneath a `read_only_research` parent.
- Fixed the performance event helper so task-runner spans are emitted again. Added a regression that confirms an event is logged.
- Kept synthesis tool-disabled, bounded to persisted owner/task evidence, redacted before prompt construction, and atomically persisted with the final Link conversation result.
- Updated the capability matrix with the research-child capability and remaining role gaps.
- Added a production staging/reconciliation/rollback runbook using a fresh read-only checkout/process inspection. It records the 68-commit divergence and dirty production paths and explicitly leaves promotion blocked.
- The browser task-activity panel is exercised by the full Web E2E workflow and displays the final persisted Supervisor result.
- A real Codex-backed research parent now waits for and synthesizes its research child. The route previously failed the parent for missing source evidence before the child had a chance to run; the Supervisor now defers that evidence check while owner-bound children exist, forwards only validated child source-read events, and fails the parent honestly if required evidence is still missing.
- A real Codex canary confirmed that the `link` child has no local file-reading tool, despite earlier documentation calling it a file-analysis role. Its capability set is now empty, its Codex working directory is an empty owner-only task folder, and prompts describe it as context-only analysis. Public repository reads remain in the separate allowlisted research role.
- Added the forwarded `research.repository_read` event to the owner-facing event allowlist with strict URL, hash, and child-ID projection. Cross-owner access remains denied.
- Added a separate `verification_child` role that independently classifies claims against the same owner-scoped public README reader. It has only `network:fetch`; it cannot write, run tests, access local apps, or read other URLs.
- The synthesis watchdog now marks a task failed when cancellation is unconfirmed and retains the worker slot until the synchronous model call returns; it does not start a retry beside that call.
- Research and verification Codex children use the same empty private task workspace as context-only analysis children, rather than the shared application config directory.
- Verification MCP dispatch and request-approval callbacks now allow only the fixed reader under exact `verification_child` scope; generic `network:fetch` tools remain denied. Unconfirmed synthesis timeout cleanup is persisted for restart recovery.

## Independent reviews

Three real read-only subagent reviews completed:

1. **Security review:** found that research-child tasks could not pass the parent synthesis role check. The scope/capability validation and a regression now address it. It found no cross-owner disclosure in the inspected child result or event paths.
2. **Orchestration review:** confirmed the same research aggregation bug and noted that a synchronous, non-cancellable engine call can hold its bounded worker slot past the runner watchdog. This process-safety limitation remains explicit; no detached retry is started while the timed-out inference thread is still active.
3. **Overlay review:** confirmed the code path uses owner/task-bound local IPC, sanitized persisted events, click-through guidance windows and local Accessibility geometry. The reviewer did not launch the overlay. Native AppKit display behavior remains unverified.

These were code reviews, not Thozha child-agent executions. The old isolated Codex profile at `/tmp/thozha-native-mac-e2e/server-home/codex-home` is absent. For live research acceptance, the existing Codex CLI home was used directly; no credential was copied, edited, or reauthenticated.

## Verification evidence

- Backend focused regressions after the main route fix: **265 passed, 1 skipped** across Link task runner, Supervisor routes, overlay IPC, Codex MCP tool scope, agent spawning, background research and capability enforcement.
- Web Vitest: **70 passed** across 19 files.
- Web Playwright: **48 passed** using an isolated fixture backend and Chromium, rerun after the child-evidence route fix. The first attempt used the host interpreter and stopped because it lacked `tomlkit`; rerunning with `openjarvis/.venv/bin/python` completed successfully.
- Web TypeScript build/typecheck and ESLint: passed.
- Web production build: passed (Vite emitted only upstream Zod annotation warnings).
- Native overlay synthetic Swift package tests: **16 passed**. These cover deterministic ghost interpolation, reduced motion, coordinate mapping, event reduction and click-through/input declaration properties. They do not prove the overlay appears above live macOS applications.
- Latest backend focused regressions after the live research fix: **265 passed, 1 skipped**. Ruff critical syntax/name checks pass on the changed route, runner, Supervisor and tests.
- Child-workspace, codex tool-scope, agent, runner and route suite: **200 passed** after the context-only capability correction. Source-event/owner and context-only canary regressions passed separately.
- Five targeted source-event/workspace/capability regressions passed; critical Ruff syntax/name checks passed for all changed files.
- Public-source verification role and parent/child synthesis changes passed their focused tests; a separate six-module suite passed **237 tests** after the verifier was added.
- The complete Link runner suite passed **89 tests** after the unconfirmed-timeout handling was added.
- A synthesis-to-owner-event-feed assertion and cross-owner denial test passed separately.
- Verification MCP dispatch is owner/URL-scoped, generic network tools are denied for verifier children, and unconfirmed synthesis cleanup is persisted for restart recovery.
- Verification-role schema, capabilities, Codex/MCP profile, synthesis, source-evidence and tool-scope tests passed; the focused six-module suite passed **237 tests**.
- Latest focused backend suite after durable cleanup, verifier callbacks and workspace scoping: **270 passed**. Link runner tests include the unconfirmed-cancellation path and owner-visible source evidence.
- Final affected backend suite after verifier and cleanup hardening: **270 passed**. The Link runner subset passed **89 tests**; Ruff critical syntax/name checks pass.
- A rerun of Web Vitest after the live acceptance stalled before loading `vite.config.ts`; its Node process was idle with no test worker or open test file and was stopped. The earlier 70/70 Vitest pass and latest 48/48 Playwright pass remain the last successful full Web test results.
- A subsequent full Playwright rerun timed out during `config.webServer`: the fixture backend started, but Vite preview remained idle without listening on its configured port. No browser test executed. The earlier 48/48 run and the successful real Web/Codex task remain the latest completed browser/UI evidence.
- Targeted Web Playwright task-in-chat flow after the server changes: **1 passed**; it verified persisted Supervisor activity and displayed task state in the existing conversation. Its agent engine was still the test fixture.
- `git diff --check`: passed.
- Repository-wide Prettier check reports **14 existing style failures** across the Web tree, including changed `e2e/control.spec.ts`. The targeted changed conversation component and its test pass; no broad formatting rewrite was made.
- Default-safe backend suite: **9,999 passed, 56 failed, 96 skipped, 72 deselected**. The body completed; stock pytest then spent several minutes in its temp-directory dead-symlink cleanup. A second run used a test-harness-only plugin to skip that cleanup and produce the report.
- Baseline comparison: detached clean `f6197ed7` worktree reproduced the same 56 failures from the default-safe run. Its selected failure groups also included four Ollama-dependent skill tests, yielding 60 failures and 386 passes in the baseline subset. The default-safe run excluded those live/engine tests. No new failing tests were identified versus baseline.
- Ruff syntax/undefined-name checks (`E9,F63,F7,F82`) on changed Python modules: passed. A broad Ruff style run reports 1,352 existing E501/other findings across the repository; no blanket format rewrite was made.

## Live acceptance and boundaries

- The prior isolated counter fixture was physically accepted by the owner in an earlier session: the owner reported seeing the ghost pointer and `Counter: 1`. That task’s Supervisor record still ended in failure because the old postcondition targeted the button. No fresh live Mac action was performed in this session.
- No computer-control action was issued while the owner was offline. No real mouse, keyboard, microphone, speaker, screenshot, personal Safari session, Finder state, or IDE project was touched.
- No Android device or emulator was accessed during this session.
- Production checkout state was only previously inspected read-only: `main` was divergent and dirty. It remains untouched. No staging deployment, reconciliation, backup rotation or restart was attempted.
- This turn rechecked production read-only: the same checkout remains at `298d8d8393560fc06aea3a82ef5bbacff57681ea`, 68 commits ahead with dirty/untracked paths, and PID 2624 is still serving on loopback port 8000. The staging runbook is in [`THOZHA_STAGING_RECONCILIATION.md`](THOZHA_STAGING_RECONCILIATION.md).
- Existing real Codex child tasks were verified in prior acceptance (`2185dab38ef04e30b08c400992fc7b3c`, `7c2cf614c7834e158eeca07b55b8049a`). The work in this session did not repeat that live run.
- **Real Codex Supervisor task executed:** parent `61c314a9789a49a39ceb17b0cc02caa7` spawned research child `8764e173e9db4cf1bbc42a9bcb2ec6c6`; both used the existing Codex CLI authentication home directly (no credential copying). The child called the fixed public repository reader, and the Supervisor persisted a `research.repository_read` event on the child and validated copy on the parent. The parent then ran a tool-disabled synthesis pass and completed with a candid README-only limitation. Measured inference spans were ~27.2 s parent, ~30.3 s child, and ~13.3 s synthesis. This used a temporary synthetic device owner and direct isolated Supervisor runner; it did not test real Web login/pairing or Web-submitted Codex execution.
- With the child reduced to `network:fetch` only, another real task completed parent `2e76ff3ea23b422695215b3949a79e14`, child `4799607c37234dfc828adeb2520d489d`, and tool-disabled synthesis. A real GitHub reader event carried `readme_sha256=5f3e47f336e2abc12306438b74e6470aa5e0f881f1aa0544749e2dd9df7270d9`. Approximate inference spans: 34.1 s parent, 20.3 s child, 12.5 s synthesis.
- A separate disposable canary task verified that a `child_read_only` Codex execution could not access a sentinel file in its runtime directory and reported that no local file-reading tool was available. The child role is now documented and scoped as context-only, with an empty task-specific working directory.
- After removing `file:read` from research children, a new real Codex parent (`2e76ff3ea23b422695215b3949a79e14`) and research child (`4799607c37234dfc828adeb2520d489d`) completed with only `network:fetch`; the result carried a verified README hash and the parent synthesized the result.
- Real public-source verification task completed: parent `2aea8f7f2432407183ddd35ab0584541` spawned child `82144796cf784eb8ac49b7fd965b316c` with `verification_child` scope, read the owner-named README, and synthesized “supported by the README.” It explicitly did not claim runtime behavior verification. Approximate spans: 46.2 s parent, 20.3 s child, 11.5 s synthesis.

## Additional live Web evidence

- **Real Web UI Codex acceptance:** signed in to the isolated Web app, sent a normal Codex chat message, then submitted `/task` through the conversation UI. Parent `ede53f2b79e942cb9443ce9ef8dcc550` spawned verification child `23bfdca11f4b4777b76620c5b9e2178f`; both completed, child/source events appeared, and the synthesized answer remained visible in chat. The backend used a disposable synthetic owner and pairing record, not a personal device. No task approval was requested or simulated. Evidence: [`acceptance.json`](evidence/live-codex-web/acceptance.json) and [`task-activity.png`](evidence/live-codex-web/task-activity.png). Approximate spans: 48.2 s parent, 26.8 s child, 10.7 s synthesis.

## Remaining high-priority work

- Build and run a genuine Web-submitted research → coding → verification workflow through Thozha. Research and public-source verification child roles have real Codex acceptance; coding children and independent code/test verification children are not implemented.
- Extend live Web acceptance to coding and independent code/test verification children; the current live Web task covered public-source verification only.
- Test native HeyClicky above a real application, including physical coordinate scaling, clicks, typing, scrolling, app switching, cancellation and multiple displays. This requires a fresh task-scoped owner authorization and live macOS acceptance.
- Reconcile the dirty production checkout into an isolated staging plan, including data-preservation checks and rollback rehearsal. Do not replace or restart production without owner approval.
- The generic synchronous inference interface cannot forcibly terminate every engine thread at the runner watchdog deadline. The runner retains capacity until the call returns, avoiding unbounded concurrent retries; engine-specific cancellation or process isolation is needed for a hard universal stop.
- Coding children, code/test verification children, and computer-use children are still absent. The top-level development task path exists, but this runner had no `JARVIS_DEV_WORKER_CONFIG`; no Linux VM coding run or patch approval was attempted.

## Change log

| Time (IST) | Change / evidence |
|---|---|
| 01:42 | Web unit suite passed (70 tests); focused backend suite passed (260 passed, 1 skipped before new regressions). |
| 01:44 | Initial E2E startup failed because default Python could not import `tomlkit`; reran with project virtualenv. |
| 01:48 | Playwright E2E passed 48/48; Python focused suite passed 262/1 skipped after research aggregation fix. |
| 01:50 | Synthetic native overlay Swift suite passed 16/16. |
| 01:51 | Default-safe full backend suite executed; pytest's normal temp cleanup delayed its report, so a second run used a test-harness-only cleanup override. |
| 02:03 | Baseline failure comparison complete; all 56 current default-safe failures reproduce at the starting commit. |
| 02:06 | Final focused backend regressions passed 263/1 skipped; Ruff critical syntax checks passed. |
| 02:10 | Real Codex parent spawned and completed a scoped public-GitHub research child; tool evidence was forwarded and the parent synthesized a result. |
| 02:34 | Fixed the live-discovered evidence ordering and terminal `NEEDS_REVIEW` child handling. Focused backend regressions passed 265/1 skipped; targeted chat-task Playwright acceptance passed 1/1. |
| 02:37 | Added a read-only production reconciliation and rollback runbook; production service and tree remain untouched. |
| 02:43 | Full Playwright rerun passed 48/48 after the latest Supervisor route changes; staging runbook is ready for owner review. |
| 02:50 | Added context-only child workspace, removed its unused file-read capability, and exposed only validated repository-read evidence to the owning client feed. Targeted tests: 200 passed in the affected suite; five source/workspace regressions passed. |
| 03:05 | Confirmed the network-only Codex research role still completes end-to-end; the read-only context child cannot retrieve a disposable canary and now has no filesystem capability. |
| 03:13 | Added a synthesis-to-owner-event-feed assertion and validated cross-owner denial; two focused source-evidence tests passed. |
| 03:28 | Added public-source verification child role and completed a real Codex verification → synthesis task; source claim was supported by README only. |
| 03:30 | Focused verification-role suite passed 237 tests; code/test verification remains a separate unimplemented role. |
| 03:32 | Added fail-visible synthesis timeout handling that retains the worker slot when engine cancellation is unconfirmed; Link runner suite passed 89/89. |
| 03:46 | Real Web UI Codex acceptance evidence saved; task completion and verification-child activity were visible in the conversation. Focused backend suite passed 237 tests and 7 targeted regressions passed. |
| 03:47 | Web Vitest rerun stalled before loading the Vite config; process sampling showed an idle runner. It was interrupted and recorded as a harness limitation, not a test failure. |
| 04:09 | Final focused backend suite passed 270 tests; Vite preview startup prevented a new full Playwright rerun, while the prior 48/48 suite and real Web acceptance remain green. |
| 04:11 | Independent security review confirmed the verifier dispatch, network denial and durable timeout cleanup fixes; critical Ruff checks passed. |

## Production integration follow-up — 2026-12-05

This work is on isolated branch `codex/production-integration`, created from verified feature commit `966417699a9c129fa1481e33c73feacc2210efe2`. The clean original feature branch and dirty production checkout were not switched or modified.

- Three read-only subagents inspected production divergence, real child-agent roles, and Web streaming/performance. Their reports confirm the real Codex research and public-source verification roles exist; coding-child and computer-child roles do not. Child tool detail is a summary refreshed by SSE parent changes or a five-second poll. Codex SDK output is buffered. The top-level VM development flow exists, but no configured worker was evidenced in the reviewed feature runtime.
- Production remains `/Users/vijay-25589/.openjarvis/src`, branch `main`, HEAD `298d8d8393560fc06aea3a82ef5bbacff57681ea`, 68 commits ahead of `origin/main`, with 13 tracked modifications and 7 untracked files. PID 2624 still serves `127.0.0.1:8000`. Production and feature commits are not locally resolvable across their different remotes; no blind merge or cherry-pick was used.
- A protected, disposable schema rehearsal backed up five live SQLite files using SQLite's read-only backup API. The copy directory was mode 0700 and each database mode 0600. Current-branch store initialization passed `integrity_check` for every copy, preserved all original table row counts, and added three Supervisor tables. The `ArtifactStore` clock was frozen solely in this schema test to avoid its intended seven-day retention cleanup; production data was never connected to the migration code. The staging copy was removed after the run.
- Web setup in this new worktree initially lacked `node_modules` and `web/dist`; Vitest therefore failed immediately with `vitest: command not found`. After locked `npm ci` and `npm run build`, Vitest passed **70/70 in 2.49s**, and the one-worker Playwright suite passed **48/48 in 180.8s**. The Playwright fixture services listened on all four configured ports and shut down normally. This demonstrates the clean-worktree setup path, but does not prove every earlier preview timeout had the same cause.
- Fixture UI frame metrics: p95 16.7–16.8 ms, max 83.4 ms during the recorded walkthrough. These are browser fixture measurements, not measurements of the native overlay.
- Existing full safe backend baseline remains 9,999 passed / 56 failed / 96 skipped / 72 deselected, with the same 56 failures reproduced on clean baseline `f6197ed7`. Their individual security/reliability impact still needs classification; they are not waived as environmental.
- SQLite files containing active session hashes, Web conversations, memory, tasks and artifacts were used only through online backup into the protected staging copy. No table contents or credential values were read into output. No service, database, pairing, personal device or unrelated process was modified or restarted.

### Next work

1. Classify all 56 baseline backend failures by test, dependency, and security/reliability impact, then isolate any release-critical blockers.
2. Finish a reviewed source-level reconciliation table for every production-only commit and dirty path; preserve the production checkout verbatim.
3. Build the smallest secure coding-child and independent code/test verification roles over the existing owner-authorized VM development boundary; first establish whether a supported worker config/VM is available without exposing credentials.
4. Replace child summary polling with safe persisted activity delivery only if existing Supervisor events can support it without new polling load.
5. Keep computer-child and real overlay acceptance blocked until the desktop single-owner lease and a fresh disposable native fixture workflow are verifiably available.
6. Continue staging readiness without opening or restarting production. Any cutover remains explicitly blocked pending owner approval.

## Regression remediation follow-up — 2026-12-05

- Fixed the current-only child identity test drift and aligned the frontend test fixtures with `Codex Analysis · task context` for context-only child tasks.
- Safari's public research and YouTube search paths now check cancellation before invoking the native helper to inspect foreground state. The cancelled Safari fixture passes without requiring the OpenComputer helper.
- The canonical AgentList tool inventory now matches its task-scoped `agent:spawn` declaration, preventing policy/test mismatch while preserving owner task scoping.
- Updated credential-redaction test fixtures from non-secret placeholder words to generated, nonfunctional credential-shaped strings (GitHub token, AWS key, JWT). Updated MCP HTTP fixtures to set `status_code=200`; the transport's redirect/status validation remains intact.
- Agent tests now use the real in-tree Calculator and Think tools rather than test-module classes imitating privileged built-in names. Generic `code_interpreter` actions remain denied without exact Supervisor approval; related tests now assert that boundary instead of silently counting a denied request as successful execution.
- Updated confirmation wording assertions and isolated the ElevenLabs trace test's explicit exact-operation approval in a temporary test Supervisor database. No production credentials or database were used.
- Post-fix focused regression set: **342 passed** (60.96s; one Starlette/httpx deprecation warning). Web tests: **70/70**, TypeScript typecheck passed. Full Playwright: **48/48** in **202.1s**, fixture server ports were closed afterward.
- Final fixture timing: p95 rAF ~16.7–16.8 ms; maximum observed frame 233.3 ms in the reduced-motion path under system load. This is not a native Mac overlay metric.
- The 12m28 full backend run and 60-failure baseline subset occurred before these remediations. A full post-fix backend run has not been repeated; an exact failed-node subset and Codex interpreter-path tests remain outstanding.
