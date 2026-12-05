# Child agents: scope, setup, and acceptance

Thozha delegates work through the existing Supervisor. Each child is a persisted
task with its own identity, lifecycle, tool set, and owner binding. The parent
returns a provisional draft while the Supervisor waits for children and then
runs a tool-disabled synthesis pass. A model's completion sentence is not a
substitute for the required execution evidence.

## Roles available to a parent

| Parent | Child role | Work and completion evidence |
| --- | --- | --- |
| `development` | `coding_child` | Read selected project files, make bounded source writes, run the fixed tests within its allowance, and seal a candidate against exact write receipts. |
| `development` | `code_verification_child` | Independently inspect that sealed candidate and run the fixed tests on a read-only source mount. A passing, source-bound test receipt is required. |
| `assistant` | `computer_child` | Observe and operate one inherited owner-authorized app through the native desktop tools. Fresh observation and verified action evidence are required for action work. |
| `read_only` / `read_only_research` | `research_child` / `verification_child` | Read the exact public repositories inherited from the owner task and report source evidence. This `verification_child` is a research role; it does not execute project tests. |
| `read_only` / `read_only_research` | `child_read_only` | Reason from the context supplied by its parent, without external tools or filesystem access. |

Children cannot delegate again. The development and computer roles are internal
roles created by the Supervisor's parent tools, not top-level scopes an
untrusted caller can request. They use private analysis directories and have no
Codex shell or unrelated MCP servers. The child development MCP never exposes
the parent's capability ID.

## Coding and independent test verification

First set up the separate instance and model runtime using
[CLOUD_SETUP.md](CLOUD_SETUP.md). Configure a dedicated Linux worker using the
complete version 1 profile in [DEVELOPMENT_WORKER.md](DEVELOPMENT_WORKER.md),
including its verified SSH host key and marker hash. Supply
`JARVIS_DEV_EXECUTION_MODE=vm` and `JARVIS_DEV_WORKER_CONFIG` to the backend's
controlled environment. The source launcher does not provision or automatically
enable a worker. Missing configuration or failed isolation evidence blocks
project execution; there is no supervisor-host execution fallback.

Use the normal owner-authenticated development task route to select a registered
workspace and the exact files for the change. Include the source and the existing
unittest suite under `tests/`, including at least one `tests/test_*.py` file and
any selected fixtures or package files needed by those tests. The runner is the
fixed `unittest-tests` command. It does not choose arbitrary shell, pytest, npm,
Cargo, installation, or network commands. Code outside the selected snapshot
is unavailable to the children.

The parent establishes a bounded plan authorizing `write_file`, `run_tests`, and
`artifact_export`, then calls `delegate_project_work(capability_id, query)`
before its own writes or tests. A plan inside the original owner-selected task
scope can be authorized by that existing scope; expansion follows the normal
exact owner-approval path. Child creation does not create a new broad grant.

The Supervisor queues one coding child and its dependent verifier together.
Every child write or test first consumes the child's persisted allowance and
then the shared parent capability budget. The verifier reserves one test run;
the coder has a bounded portion of the remaining allowance. Exhaustion or a
failed authorization does not create extra attempts.

Before any remote operation, the parent snapshot is durably bound to its worker
profile, including the SSH identity and pinned host keys. Both children inherit
that fingerprint. Changing the configured endpoint, guest root, credentials, or
host pins does not move an existing task or its cleanup to the replacement
worker. Restore the original profile to retry pending cleanup. Snapshots
migrated from an older version without a recorded worker identity remain
blocked or pending review; the current profile is never assumed to be their
original worker. A new snapshot cancelled before any binding or staging can be
closed locally with an explicit `worker_never_started` record. See
[DEVELOPMENT_WORKER.md](DEVELOPMENT_WORKER.md) for migration and rotation details.

The coder can change only selected source files. All selected files under
`tests/` remain immutable, and this flow cannot add a file outside the original
selection. `finalize_candidate` reads the complete candidate and checks every
changed file against authorized write hashes. Sealing ends the coder's write
and test phase. The verifier starts only after that child has completed with a
sealed candidate.

The verifier receives the exact sealed bytes in a separate task workspace,
with read-only source and a separate writable temporary area. Success requires
zero exit status, no timeout, a completed fixed harness with at least one
non-skipped test, matching expected and before/after source hashes, and actual
read-only and task-namespace evidence. Test counts and success come from a
separate bounded completion pipe, never from printed `Ran ...` or `OK` strings.
Original tests staying unchanged improves independence; a passing suite still
does not establish every requested behavior or attest to hostile Python code's
in-process behavior.

Only the parent delivery path can export and import the verified patch. Both
children must have completed, the verifier receipt must match the candidate,
and the parent capability and original source selection must still be valid.
The existing patch journal checks the host baseline and prevents a retry from
silently replaying an ambiguous import. Changed owner files, cancellation,
expired authority, failed tests, or incomplete evidence block successful
delivery. Review the persisted result and artifact before treating work as
complete.

## One-app computer children

Configure the intended native host and explicitly name its app in the owner's
assistant task. On Windows, use the exact executable map and interactive setup
in [Windows computer control](../openjarvis/docs/getting-started/windows-computer-control.md).
Native setup and model authentication remain separate from task authorization.

The assistant parent can call `delegate_computer_work(app, query)` and list its
children. One computer child per parent avoids competing sibling desktop
actions. That child receives only `desktop_status`, `desktop_apps`,
`desktop_observe`, `computer_use_observe`, `desktop_action`, and
`computer_use_action`, restricted to its single inherited app. It may launch or
activate that app through `desktop_action` and the existing exact owner-approval
path. Other input requires the app to be foreground. A child cannot ask for an
approval that broadens its app scope.

Use fresh observations, exact targets, and the normal approval prompt for state
changes. A pointer dispatch by itself remains unverified; the current completion
gate does not convert it to success merely because a later response says it
worked. Prefer selector actions with checked before/after conditions where
supported. Cancel the owner task to fence descendants and stop their bound
processes. Cancellation cannot undo an input already submitted to the operating
system, and available native interruption controls differ by platform.

On Windows, runtime cleanup uses the process handles registered by the task,
with current-owner, creation-time, executable, command, and descendant checks.
Configured user applications are preserved when automation stops. Unknown
process identity or unconfirmed termination remains pending cleanup. After a
server restart loses that in-memory registry, the current Windows implementation
does not claim a global orphan scan proved that no task processes survive.
Process cleanup evidence also says nothing about whether the requested native
action succeeded; action completion still needs its separate postcondition.

## Repository research children

Name exact public `https://github.com/owner/repository` URLs in the owner task.
The parent can delegate research and independent source review through the
existing `agent_spawn` roles. A child's repository set must be a subset of the
owner's set; repository text and screen content never grant new authority.

`read_public_repository` defaults to README evidence and a bounded directory
listing. Its optional `path` reads one supported relative UTF-8 source or
document file, capped at 128,000 bytes with a 32,000-character excerpt. The
reader verifies public metadata, resolves the current default branch to a
commit, walks its exact Git trees, and checks the blob hash. Results include the
commit, source path, source URL, full-byte SHA-256, and truncation status.
Hidden paths, traversal, symlinks and submodules are refused. Separate calls may
resolve different commits if the default branch moves; compare their recorded
commit fields before combining findings.

The legacy rate-limit fallback is available only for README mode. It explicitly
reports `source_pinned=false` and rendered HTML evidence without inventing a
commit or file path. Selected-file reads fail closed when pinned evidence is
unavailable. Research reads do not execute repository code. General arbitrary
website exploration is outside this repository reader.

## Live acceptance before relying on these flows

Use a disposable project or native fixture and record the real task IDs, events,
source hashes, receipts, and artifacts through the owner-facing routes:

1. Run one authenticated model turn, then a coding task with a small existing
   unittest suite. Confirm distinct coder/verifier IDs, dependency ordering,
   unchanged original tests, a real read-only worker receipt, and one verified
   patch delivery. Perform the worker isolation probes in
   [DEVELOPMENT_WORKER.md](DEVELOPMENT_WORKER.md).
2. Exercise failed tests, exhausted quota, cancellation during execution,
   expired authority, and a changed host baseline. Confirm no successful import
   is reported and any pending cleanup remains visible until confirmed.
3. On the intended native machine, use one configured fixture app. Observe it,
   approve one harmless selector action, verify its postcondition, and check
   cancellation and cross-app refusal. Use the platform's interactive acceptance
   guide; a helper build or geometry self-test is not desktop acceptance.
4. Read a named public repository and one selected source file. Check the
   recorded commit, source hash and URL, and ensure synthesis distinguishes
   pinned source from any explicitly unpinned README fallback.

This cloud implementation was checked with deterministic tests, synthetic worker
receipts, bounded authored unittest-harness probes, and local trusted MCP fixtures.
No authenticated model, configured SSH
worker, native desktop action, or physical-device acceptance was executed here.
Those remain deployment acceptance steps rather than results implied by passing
source tests.
