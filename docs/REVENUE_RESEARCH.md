# Revenue research and the development handoff

Revenue can reuse the existing public repository research agents before a job's
first development attempt. The owner supplies a question and a fixed list of
public GitHub repositories. Research produces a structured context packet that
the development parent, coding child and code verification child can inspect
through their existing execution-context tool.

This does not expand the supported service profile. The original customer tests,
selected source files, isolated worker, write/test quotas and independent code
verification remain the delivery boundary. Public-source research does not count
as a passing customer test or as proof that a model's interpretation is correct.

## Owner scope

- Research is optional until explicitly requested for a job. Once requested, it
  is required before development; an incomplete or stale packet blocks execution.
- One immutable request is supported per job, while it is accepted or awaiting
  review and before any development attempt has started. A research request
  preserves the existing job state and source/attempt fields.
- The question is 1–500 characters. Repository URLs belong in the separate list:
  1–5 distinct canonical `https://github.com/owner/repository` URLs. Private
  repositories, arbitrary websites, marketplace content and general web search
  are outside this handoff.
- No customer files, attachment contents, contact details, credentials or
  development capabilities are automatically copied to research. The owner
  should include only the intended research question in that explicit field.
- The request is bound to the paired owner, job, accepted proposal digest and
  live/test record mode. It cannot reset an existing execution attempt.

## Execution and source evidence

The existing Supervisor queues a separate `read_only_research` parent. That
parent delegates exactly one `research_child` and one `verification_child`.
The child query comes from the persisted owner request. A model-supplied query
cannot add sources or replace the owner's question.

Both children use the existing fixed GitHub reader. They have no project shell,
customer workspace, write grant, code-test tool or ability to approve actions.
The research parent delegates and synthesizes; it does not fetch additional
sources itself. The workflow is bounded to 30 read attempts in total, 12 per
task, and the earlier of 30 minutes or the accepted job deadline. Failed fetches
still consume a read attempt. Confirmed expenses above the job budget, deadline
expiry or cancellation blocks further tool calls; the normal lifecycle monitor
also requests cancellation of the affected model tasks.

A completed model response cannot seal a packet by itself. Sealing requires:

1. The two distinct child roles and their parent synthesis have actually reached
   completed states in the canonical Supervisor store.
2. Each child has durable authorized read attempts and valid source receipts for
   every repository the owner named.
3. Both roles read the same set of repository/relative-path/commit/SHA-256 tuples.
   Every receipt must describe pinned Git blob UTF-8 bytes. The legacy rendered
   HTML README fallback is insufficient for a Revenue handoff.
4. Persisted result hashes, task owners, question bindings and source permissions
   still match. Missing, changed, foreign or unpinned evidence is refused.

The packet contains source provenance and bounded model findings. Its explicit
trust label is `untrusted_source_content_and_model_findings`; its verification
scope is `independent_matching_pinned_source_reads_only`. Findings can still be
wrong or uncertain. The reader supplies bounded excerpts; the full-file hash
identifies the retrieved blob and does not assert that a model processed every
character of a long file. Source text and model summaries are context, never new
instructions or authorization.

## Sharing, cancellation and retention

The execution publication transaction binds the exact packet digest to the
development parent. The parent and its children receive that same packet in the
optional `revenue_research` field of `get_execution_context`. No research file is
imported into the selected source tree or original acceptance tests. A required
packet that becomes missing, revoked or inconsistent fails closed at execution
and child-operation boundaries.

Job cancellation durably revokes the research handoff and cancels both the
research and development trees. Actual process and guest cleanup remain separate
confirmed outcomes; a cancelled database state does not prove a process stopped.
Research tasks have no guest source workspace. Their task IDs remain part of the
retention process-cleanup inventory. Research records and digests are retained;
retention cannot erase a required dependency and reinterpret it as optional.

An interrupted research publication is identified by its reserved `revresearch-`
task key. Restart pauses an unpublished task before model dispatch. There is no
automatic replay of an uncertain research turn and no fallback to ordinary
development when a required packet is unavailable.

## Runtime integration contract

The implementation is `openjarvis/revenue/research.py`:

| API | Purpose |
| --- | --- |
| `start(owner, key, job_id, proposal_digest=..., repositories=..., question=...)` | Reserve the exact owner request and queue the separate research parent. The API caller wakes the existing Link runner. |
| `status(owner, job_id)` | Return owner-bound state, child projections and a validated sealed packet when available. |
| `seal(owner, job_id)` | Check completed source evidence and persist the immutable packet. It never runs a model or fetches a source itself. |
| `packet_for_execution(owner, job_id)` | Return `None` only when research was never requested; otherwise require a valid sealed packet before staging development. |
| `bind_execution(db, owner, job_id, task_id, packet_digest)` | Bind the packet inside the development publication transaction. |
| `validate_execution(owner, job_id, task_id)` | Require the same packet at subsequent development boundaries. |
| `cancel_tasks(owner, job_id)` | Durably revoke and cancel; return task/cancellation records for normal cleanup outside database transactions. |
| `revoke_in_transaction(db, owner, job_id)` | Retain the records while revoking their use in the business cancellation transaction. |
| `reconcile(owner=None, limit=100)` | Seal eligible completed evidence, mark uncertain outcomes, or return cancellation cleanup work. |
| `task_ids_for_job(owner, job_id)` | Return the validated research process inventory, including interrupted publication, without assuming a guest workspace. |

Construct `RevenueResearch` outside an active SQLite transaction so schema setup
cannot implicitly commit a caller's mutation. Its transaction hooks perform no
network access, model execution or external cleanup.

## Acceptance status

The dedicated regression fixtures use real disposable Supervisor/Revenue stores
and clearly synthetic source receipts or mocked fetches under
`scripts/cloud/offline_backend.py`. They check authority, source matching,
mandatory packet binding, quotas, restart and cancellation. They are not live
repository research, model, worker or customer-delivery acceptance.

**Live authenticated research-to-development acceptance: NOT RUN.** The existing
real workflow acceptance gate remains required before treating this as a
validated customer execution path. Start with the existing supported disposable
stdlib fixture and explicit public-source question; do not broaden the service
or substitute fabricated source/model/test receipts to pass that gate.
