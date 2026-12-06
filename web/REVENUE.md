# Revenue workspace

Revenue Mode is a separate navigation entry at `#/revenue`. The personal assistant,
existing task workspace, and ordinary approval system remain available. This
workspace uses the authenticated Web session, CSRF protection, and one explicitly
selected mapped requester device. It has no demonstration records in its normal
dashboard.

## Available flows

- Add a direct or manual customer, then enter an opportunity for the backend's
  bounded service assessment. Unsupported stored opportunities remain visible
  with their refusal reasons. New customers default visibly to test mode.
- Prepare a complete proposal with integer INR amounts, scope, deliverables,
  deadline, milestones, acceptance criteria, expenses, assumptions, exclusions,
  and the exact outgoing message. A changed revision binds the previous revision
  and payload digest and requires a fresh approval.
- Import an owner-selected TXT, MD or PDF file for the exact customer and record
  mode, then explicitly select it for a proposal. Each file is at most 32 KiB;
  the server limits active files to 20 per customer and 1 MiB per owner. The owner
  selects 1–168 hours of retention. Importing does not select a file, removing a
  proposal selection does not delete it, and no file is parsed, previewed,
  executed or sent to a model. The immutable filename/artifact ID/SHA-256
  descriptor binds the review; the backend checks actual bytes and expiry again.
  Downloads use the authenticated binary route and are bounded, hash-checked,
  expiry-checked, attachment-only and cancelled on owner/profile changes.
- Review proposal and delivery approvals through the existing approval endpoint.
  The UI hashes the full frozen `revenue_details.review`, then reconstructs and
  verifies the Supervisor operation digest. It does not treat the redacted
  `canonical_arguments` display as the authoritative full review. A changed
  payload, wrong requester, expired request, or missing proof disables decisions.
- Record customer acceptance evidence and start only a configured Revenue
  workspace that matches both the customer and the test/live record mode. The
  start request uses the accepted proposal digest, including when the original
  proposal has fallen outside the bounded dashboard list. Runtime readiness is
  checked by the backend; configured-but-unverified health is shown as such.
  Blocked or review-needed jobs with attempts remaining expose an explicit bounded
  retry. The backend must confirm the prior task is terminal and enforce the
  cumulative job quotas, deadline, and budget. There is no automatic retry.
- Inspect jobs, deadlines, task links, blockers, repair attempts, input revision,
  and candidate hash. Prepare a delivery only after the backend reports a verified
  candidate. Source artifacts and verification evidence come from the execution
  pipeline, not user-entered result claims.
- Record confirmed, unknown, or confirmed-not-sent external receipts explicitly.
  Approval and receipt recording do not submit proposals or deliverables.
- Record financial evidence. Customer payments, refunds, and agreed values require
  an exact job. Confirmed entries require an owner verification acknowledgment and
  evidence reference/hash. They are labeled owner-verified, not bank- or
  provider-verified. Test entries and forecasts remain separate from actual
  revenue and profit; an absent available-funds snapshot stays absent.
  An unverified entry can be confirmed in place after a fresh exact-record read,
  preserving its amount, kind, job, and date. Confirmation binds its revision and
  payload hash and does not add a duplicate financial entry.
- Review the five explicit paid-work acknowledgments, operational health, and
  content-free activity. Mutations use fresh idempotency keys; an ambiguous result
  offers only an exact retry of the saved request, including its original key.

Verified delivery attachments and their effective expiry are server-derived.
The workspace links to the execution task's verified archive downloads. Source
cleanup can make an archive unavailable before its seven-day maximum; neither
an old approval nor a local filename authorizes substituted bytes. The workspace
does not move money, withdraw funds, accept a platform contract, or submit an
external message.

## Source retention and optional research

The Customers view exposes **Review source retention**. The owner chooses 1–7
days for registered generated source copies; updates bind the previous policy
revision and hash. The policy affects future/newly revised proposals. Exact
proposal and approval reviews display the server-derived frozen policy, including
its retention scope and exceptions. Existing accepted jobs keep that snapshot.
Legacy jobs without a valid reviewed policy remain blocked for execution.

The job view shows actual expiry, cleanup state and reported blockers. An owner
can explicitly request logical cleanup only after the job is terminal; active
jobs must finish or be cancelled first. The request binds the frozen policy hash
and records intent. **Pending** is never displayed as completed removal. The
server must confirm task/process and registered-copy cleanup. Customer originals,
commercial review text, bounded task results/audit text, hashes and filenames,
independently retained proposal attachments, shared Codex data and provider or
backup copies are outside the removal claim. Retained text may contain source
excerpts. This is not secure erasure or a zero-retention guarantee.

Before the first development attempt, the owner can request research for one
public-source question and 1–5 canonical public GitHub repositories. No mutation
runs on page load. The exact accepted proposal digest binds the request; customer
files and marketplace search results are not imported into it. Once requested,
research is a required dependency. The UI shows the actual parent/child task
links, bounded progress and the server-sealed packet, and blocks development
until the matching packet is sealed. The existing research and verification
children have 30 reads total, 12 per task and 30 minutes. Matching pinned source
receipts prove provenance, not model correctness or customer test success.

See [the bounded research contract](../docs/REVENUE_RESEARCH.md) for the backend
authority and packet boundaries. These controls do not establish live model,
worker, provider or customer acceptance.

## Explicit Upwork source lookup

The Opportunities section includes a separate owner-directed search panel. The
owner types the exact expression and clicks **Run my Upwork search**. The backend
uses its authorized private profile and the official fixed GraphQL query. The
UI shows at most five results in the provider's fixed newest-first order.

Results live only in that mounted React component. They are cleared on leaving
the section or changing requester devices. They are not cached in React Query,
saved as opportunities, ranked by Thozha, used to fill a proposal, sent to a model,
or automatically refreshed. Provider text is rendered as plain text. Missing or
refused configuration produces an unavailable message, never substitute results.
The Web request allows 25 seconds around the backend's bounded 20-second request.
Neither side automatically retries.

See [the API contract](../docs/REVENUE_API_CONTRACT.md) and
[provider setup and research](../docs/REVENUE_MARKETPLACE_RESEARCH.md) for backend
requirements and remaining live acceptance.

## Verification

From `web/`:

```sh
npm run lint
npm run typecheck
npm test
npm run build
```

Focused tests are under `src/revenue/` and `src/api/revenue.test.ts`. They cover
device isolation, exact mutation replay, manual intake, five-part policy review,
integer money, complete outgoing-message preservation, accepted-job preset
binding, unverified ledger behavior, and explicit temporary provider search.
The attachment and data-control suites additionally cover binary substitution,
expiry/owner cancellation, explicit file selection, exact retention revisions,
pending cleanup, stale/foreign status, immutable research scope and exact replay.
Approval tests use the actual Python-generated protocol fixture at
`docs/evidence/revenue-review-protocol.json`, including its Unicode message and
trailing newlines. This is a clearly labeled disposable test record, not an
actual approval or customer commitment.

Unit tests and a production build are not browser, live model, isolated worker,
marketplace, delivery, or payment acceptance. Those claims require their separate
runtime evidence.
