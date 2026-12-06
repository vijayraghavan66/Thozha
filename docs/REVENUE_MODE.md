# Thozha Revenue Mode

Implementation checkpoint: **5 December 2026**, branch `codex/revenue-mode`,
continuing the exact recovered cumulative head
`9a9b3d2425aa484a684a65a9a3145b9b0ab2f4ae` and its eleven commits above the
production-integration baseline. No production checkout was changed.

Revenue Mode adds a separate business workspace to the existing personal
assistant. Its initial objective is reliable delivery of a small Python bug fix,
with a dashboard target of **INR 2,000 weekly profit before tax**. The software
does not promise earnings. An empty account shows zero confirmed income and an
unknown available balance.

**The first business acceptance milestone is not complete.** A real isolated
Ubuntu worker now passes the unchanged strict preflight, including task namespace,
process-access denial, pinned SSH identity and confirmed cleanup. Authenticated
model execution, the complete customer-job pipeline and Vijay's physical Vivo
review remain unverified. No service is advertised as end-to-end accepted.
See [REVENUE_RUNTIME_EVIDENCE.md](REVENUE_RUNTIME_EVIDENCE.md) for this
continuation, [REVENUE_EVIDENCE.md](REVENUE_EVIDENCE.md) for the preserved prior
checkpoint, and [REVENUE_ACCEPTANCE.md](REVENUE_ACCEPTANCE.md) for the staged
acceptance procedure.

## What the business workspace provides

The Web navigation opens Revenue at `#/revenue`. The Android companion has a
separate Revenue section. The personal assistant, its conversations, and its
existing task workflows remain available.

The business views cover customers, opportunities, proposals, active jobs,
deliveries, approvals, deadlines, expenses, payments, profit, operational health,
and a durable activity history. Each business record has a fixed `live` or `test`
mode. Test records are visible when selected and never enter actual earnings.
Creating a quote or recording an agreed job value does not record a payment.

The Web client supports manual intake, full proposal preparation and revision,
customer acceptance evidence, execution start and bounded retry, cancellation,
delivery preparation, receipt reconciliation, and financial evidence entry.
Android supports business review, exact approval decisions, change requests,
job status, cancellation, finance visibility, and opt-in business alerts. Its
first release is a companion review surface; it is not a replacement for the
complete Web authoring forms. Client details are in
[web/REVENUE.md](../web/REVENUE.md) and
[android-companion/REVENUE_MODE.md](../android-companion/REVENUE_MODE.md).

## Initial candidate service profile

The service definition is enforced in
`openjarvis/src/openjarvis/revenue/policy.py`, input validation, workspace
snapshotting, and the existing development child broker. Model confidence does
not waive these limits.

| Boundary | Implemented candidate limit; live acceptance pending |
| --- | --- |
| Work | A small, reproducible Python bug or isolated API business-logic bug |
| Runtime dependencies | Python standard library only |
| Selected source | At most 24 regular files, 64 KiB per file, 256 KiB total |
| File types | Selected `.py`, `.json`, `.txt`, and `.md` files |
| Acceptance tests | Existing `tests/test_*.py`; exact declared discovery count |
| Test command | The worker's fixed `unittest-tests` profile |
| Test success | Exit zero, completed runner, no timeout, exact positive discovery count, no failures/errors/skips/expected failures/unexpected successes, unchanged source |
| Test deadline | 120 seconds per run |
| Development capability | At most 1,800 seconds per attempt |
| Cumulative job budget | 8 writes, 4 test runs, 2 repair attempts; starting another attempt does not reset usage |
| Parent attempts | At most 3, with explicit retry and current eligibility checks |
| Estimated owner effort | At most 120 minutes |
| Intake lead time | At least 24 hours for implementation, review, and delivery |
| Quote currency | INR, represented as integer paise |
| Minimum quote margin | INR 500 after the entire approved expense budget |
| Intake hourly margin | At least INR 250 per estimated hour after the expense budget |

A retry can be refused before the nominal attempt maximum if the cumulative
test/write budget is exhausted, the deadline has passed, expenses exceed the
budget, an older task is still active, or delivery status is unresolved. The
application does not guarantee three full attempts with fresh resources.

Third-party package installation, live APIs, databases, customer credentials,
production deployment, arbitrary shell commands, frontend work, JavaScript,
Java, and security testing are outside this service. Framework-based API code
is eligible only when the selected bug can be reproduced and verified as
isolated standard-library logic within these limits. A full FastAPI/Django
application is not implied by the word "API."

The owner supplies acceptance criteria and existing tests. Original tests are
immutable during the coding task. A successful run establishes those tests and
hash boundaries; it cannot establish correctness outside the accepted tests or
prove that arbitrary hostile Python cannot forge in-process test behavior.
Only owner-reviewed, authorized customer source belongs in this first service.

## Opportunity intake and marketplace boundaries

Manual/direct intake records the exact customer reference, proposed budget,
estimated effort and expenses, deadline, source size, dependency list, expected
test count, and authorization/confidentiality acknowledgments. Duplicate source
references return an existing record only when the content agrees. Conflicting
duplicates require review.

Manual opportunities receive a deterministic compatibility/margin/effort score
and explicit rejection reasons. This is a screening aid, not an acceptance
decision. A quote is blocked when the service limits fail, even if the model
wants to proceed.

The separately implemented Upwork reader supports one explicit owner search
against the official GraphQL endpoint after the owner provisions approved API
access. Its at-most-five newest-first results remain transient, outside the
opportunity store, ranking, proposal generation, AI context, and memory. It is
disabled without a private approved-use profile. No live marketplace request
was made during development. Current official sources, terms, permission
requirements, MCP limitations, and the disabled profile template are documented
in [REVENUE_MARKETPLACE_RESEARCH.md](REVENUE_MARKETPLACE_RESEARCH.md).

There is no automatic proposal submission, contract acceptance, customer
message, paid subscription, withdrawal, or financial transfer. Approved external
writes would need a separately implemented provider adapter and its own live
acceptance. The current workflow can prepare material for an owner to submit
and record the resulting evidence.

## Exact proposal and delivery approval

Every proposal contains its customer/job reference, exact recipient, complete
scope, deliverables, price/currency, deadline, milestones, application cost,
expense estimate/budget, assumptions, exclusions, acceptance criteria, expected
test count, attachments, and full outgoing message.

Proposal attachments use an owner/customer/mode-bound private import path.
Only `.txt`, `.md` and `.pdf` files up to 32 KiB each are accepted, with at most
20 active/importing files per customer and 1 MiB per owner. A proposal selects
at most ten imported files. The server checks canonical base64, the actual
SHA-256 and byte length, reserves the idempotent import before filesystem I/O,
and rechecks the bytes when preparing, revising and approving a proposal.
A filename and caller-asserted hash alone cannot authorize an attachment.

Imported files remain opaque downloads; the application does not parse them,
execute them or add their content to model context. Downloads require the
current owner and return attachment/no-store/nosniff/sandbox headers. Import
retention is 1–168 hours, further capped by the customer's current source policy;
expired files disappear from selection and are cleaned using expected hashes.
Proposal approval cannot outlive its attachments. Delivery attachments continue
to come from the independently verified artifact store.

The backend hashes the complete immutable review with canonical UTF-8 JSON and
binds it to an ordinary Supervisor approval. The operation digest covers the
operation, exact recipient, business identity/revision/mode, review digest, and
full review object. Generic redacted display arguments are never treated as the
complete review. The Web and Android clients independently recompute the payload
and operation digests before enabling a decision. Unicode and trailing message
newlines are preserved; a blank message is invalid.

Revision, request-changes, expiry, or job cancellation invalidates the applicable
review. An accepted job freezes its proposal; scope changes require a separately
reviewed change order. Approval lasts at most 30 minutes. Delivery approval also
expires no later than the exact artifact. A stale client cannot authorize a
different payload by reusing an approval ID.

An approval records **authorization only**. It has no executor capability and
returns `executed:false`. Approval does not submit the message, accept a contract,
send money, or claim the customer accepted anything. Creating an accepted job
requires separately owner-verified customer acceptance evidence, bound to the
exact approved proposal digest. Test-mode evidence must identify itself as
simulated or test evidence.

## Execution and independent verification

Execution reuses the existing Supervisor, Link runner, workspace registry,
coding and verification child roles, remote worker, and artifact store.
There is no new unrestricted host executor.

1. The backend selects a server-configured workspace preset for the exact owner,
   customer, and `live`/`test` mode. Requests never choose a filesystem root or
   arbitrary test command.
2. It copies only the selected authorized files into a private per-attempt
   directory, records the input manifest and original test hashes, and binds the
   new task to the accepted job and proposal.
3. The coding child must reproduce the original assertion failure using the
   fixed isolated worker runner before its first source write. A timeout,
   discovery error, zero tests, skipped tests, or changed source is not a valid
   reproduction.
4. The existing broker enforces cumulative writes, tests, repairs, immutable
   tests, and current job authority. Verification depends on the sealed coding
   candidate.
5. A distinct verification child receives the exact candidate in a separate
   worker namespace with read-only source. Its receipt must show the expected
   test count, actual successful process outcome, unchanged hashes, and required
   isolation properties.
6. Delivery preparation checks the actual parent and child identities, receipts,
   source/test manifests, completed parent result, archive bytes, and changed-file
   hashes. Client-supplied "passed" flags cannot create a deliverable.
7. The owner reviews the complete delivery message, accepted scope, limitations,
   test evidence, input/candidate identities, and attachment hashes before
   authorizing submission.

The existing worker profile uses a separately provisioned Linux guest and pinned
SSH identity. Host platform support remains Windows/macOS/Linux, while project
execution remains in that Linux worker. Provisioning and live boundary checks
are described in [DEVELOPMENT_WORKER.md](DEVELOPMENT_WORKER.md).

An owner may request one bounded research workflow for an accepted job before
its first development attempt. It reuses the existing research Supervisor,
requires one research child and a distinct verification child, and seals a
packet only after completed parent synthesis and matching commit/path/content
receipts. The owner supplies a bounded question and 1–5 explicit public GitHub
repositories. The workflow has a 30-minute/job-deadline limit, 30 source reads
in total and 12 reads per task; it grants no host shell or unrestricted network.

Once research is requested, development waits for the exact sealed packet.
The job, research task and development attempt persist that dependency, and
each child operation revalidates it. Shared research text is bounded, labeled
untrusted and bound to its digest. Cancellation, deadline and expense stops
invalidate the dependency and propagate cleanup. Confidential customer source
is not implicitly shared with public research tools. These are implemented and
tested orchestration contracts; genuine model-backed orchestration is still an
acceptance gate. Details are in [REVENUE_RESEARCH.md](REVENUE_RESEARCH.md).

The unit suite uses an explicitly named fake remote transport to exercise real
stores, quotas, source sealing, and archive publication. Those tests do not
establish real model authentication, worker isolation, owner approval, or
customer acceptance. The acceptance script drives actual server endpoints and
does not replace any of those gates with a test receipt.

## Recovery, cancellation, and health

Business requests carry immutable idempotency keys; replaying the same key with
different content is a conflict. Job stages, attempt identities, source manifests,
approval bindings, financial evidence, and receipt history are durable.

The goal scheduler now catches unexpected claim/wait failures, reports its actual
loop liveness and recent errors, and refuses new goal execution when unready.
Revenue job start separately checks the active Link runtime and worker profile.
A bounded business observer updates task/deadline/review state
without sending external requests. Health distinguishes an active scheduler from
a merely configured worker or model runtime. `configured_unverified` means
configuration checks passed; it does not claim an authenticated job succeeded.

An interrupted task cannot start as ordinary development if its reserved Revenue
task identity lacks a fully published job/attempt/workspace binding. The queue
pauses such work for review before model execution. State reconciliation uses a
compare-and-set check, so a late verifier result cannot overwrite cancellation,
an expense-budget stop, or a newer attempt.

Cancellation persists the business and Supervisor stop intent before cleanup.
Remote cleanup remains separately observable; it is not declared complete merely
because a cancellation request returned. A submitted delivery cannot be undone
by cancelling its task.

Provider outcomes are `confirmed`, `unknown`, or `confirmed_not_sent`, with an
owner-verified source reference and evidence hash. An unknown outcome blocks
editing, reapproval, new execution, or blind resubmission until reconciled.
Historical evidence can resolve an unknown delivery after artifact expiry or an
overdue stop, while preserving the exact original candidate binding. This records
what happened; it does not resend anything. A confirmed-not-sent result permits a
fresh review when the artifact/job remains eligible.

These mechanisms support supervised long-running operation. They do not yet
establish unattended 24/7 commercial reliability under real outages, worker
restarts, or provider failures.

## Financial records and the weekly target

The financial ledger separates agreed value, customer payments, platform fees,
refunds, infrastructure expenses, proposal expenses, available-funds observations,
withdrawals, settlement reports, and confirmed bank credits.

Actual dashboard figures include only `live`, confirmed, owner-verified evidence
within the relevant period. Weeks start Monday in `Asia/Kolkata`; months use the
same timezone. All calculation uses integer paise.

```
revenue = customer payments - refunds
expenses = platform fees + infrastructure expenses + proposal expenses
profit before tax = revenue - expenses
```

Quotes and agreed values are not revenue. Withdrawals, settlements, and bank
credits are displayed separately to avoid counting the same earned amount
again. Available funds is the latest verified balance observation, with its
timestamp and reference, or unknown when no observation exists. It is not an
inferred bank balance or a sum of historic balance snapshots.

Unverified entries stay out of actual metrics. Confirmation uses a fresh exact
revision/digest, preserves amount/kind/job/date, and retains the prior record in
an audit table. One transaction reference cannot be silently counted again under
another payment/expense category. Distinct real line items require distinct
source references. An expense above the agreed budget is recorded truthfully
and stops the job for review instead of disappearing from profit.

"Confirmed" means the owner inspected the source evidence. No provider or bank
reconciliation feed is connected by this checkpoint. The application requires
references and hashes but cannot itself establish that a manually supplied
receipt is genuine. Test-mode payments and all unverified entries remain
excluded from actual earnings.

At the minimum INR 500 margin, four successfully paid jobs would arithmetically
reach INR 2,000 before tax. This is a target calculation, not a forecast of demand,
delivery success, collection, available hours, or take-home income.

## Customer data and independent-work boundaries

Only use source the customer has authorized for this specific work, and only
when its confidentiality terms permit the configured model/worker providers.
Select the minimum needed files. Employer repositories, internal documentation,
company credentials, unrelated projects, other customers' work, and production
secrets are not valid inputs.

The owner must explicitly review employment permission, contract obligations,
tax treatment, marketplace terms, and customer-data authorization before live
paid execution. These acknowledgments record the owner's review; they are not
legal advice or platform permission. Test-mode rehearsal does not approve paid
work on the owner's behalf.

Host customer snapshots, business records, evidence references and backups are
sensitive. Private file permissions and task scoping are enforced; these do not
provide disk encryption or complete erasure.

Each customer has a versioned source policy of 1–7 days, default seven. Proposal
review contains the exact server-derived policy and its digest. Acceptance
freezes that policy for the job; a later customer-policy edit applies to future
proposals only. Old jobs lacking a reviewed policy remain blocked from new
execution until an explicit new review. The retention clock starts at the first
registered source copy and does not reset on retries.

Every attempt registers its private source-copy boundary before copying files.
Expiry or an explicit owner cleanup request durably fences new execution.
Cleanup waits for terminal related tasks, confirmed process and remote-worker
cleanup (or durable proof that a worker never started), and no pending patch
journal. It then removes only registered source bytes, source/candidate snapshot
content, patch content/diffs and task/device-bound archives with matching
identities and hashes. Original selected projects, another customer's files and
shared model credentials are outside the deletion scope. A replaced directory,
changed file or unconfirmed worker keeps cleanup pending for review.

The exact reviewed policy states that **commercial review text, bounded task
results and audit text, source hashes and filenames remain**. Task/audit text
may contain source excerpts. Provider retention is outside local cleanup;
backups, SQLite WAL and physical storage erasure are not covered. This profile
cannot promise zero source retention or complete secure erasure. Delivery
authorization and artifact availability are bounded by the job's source expiry.

## Configuration and next acceptance

Use the existing isolated source launcher and private state directory from
[CLOUD_SETUP.md](CLOUD_SETUP.md). The explicit `start --revenue-workspaces` option
loads a private JSON preset file only into the API process; `--upwork-profile`
separately opts into a private approved-use profile. Ambient Revenue variables
are not passed through by the managed launcher. Worker execution still requires
the existing `--worker-config` and `--workspace-file` setup. No option provisions
or authenticates a worker automatically.

Each Revenue preset contains `name`, absolute `root`, relative `paths`,
`owner_device_id`, `customer_id`, and `record_mode`. The dashboard exposes only
the preset ID, display name, customer, and mode. Use a separate private source
directory for each customer. The real customer ID is known only after intake;
do not put a different customer's preset behind the same ID.

For a first rehearsal, follow [REVENUE_ACCEPTANCE.md](REVENUE_ACCEPTANCE.md).
It provides an authored disposable API bug, immutable expected test manifest,
staged commands through the real API, explicit owner review pauses, and a blank
real-pilot intake. It cannot approve on Vijay's behalf or invent a legitimate
customer. The physical acceptance must use the Vivo on mobile data with host LAN
unavailable through an approved private authenticated connection. A local build,
Telegram chat connection alone, test double, or emulator does not satisfy that
requirement.

The preserved handoff debug APK still uses version `0.1.4`, code `5`, so identify it by
the SHA-256 in [revenue-android-validation.json](evidence/revenue-android-validation.json),
not its version label alone. The cloud build's signer was verified; it has not
been compared with the app installed on Vijay's Vivo. Confirm the installed
package and signer before updating. A signer mismatch is not permission to
uninstall the app or clear its stored profiles and history. The fresh validation
build has a different debug signing certificate and is a test artifact, not an
upgrade candidate for an installation signed by the handoff certificate.

API details are in [REVENUE_API_CONTRACT.md](REVENUE_API_CONTRACT.md). The wider
historical capability ledger remains in
[THOZHA_CAPABILITY_MATRIX.md](THOZHA_CAPABILITY_MATRIX.md).
