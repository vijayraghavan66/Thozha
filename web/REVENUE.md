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

Proposal attachment import is unavailable in this service version. Verified
delivery attachments are server-derived. The workspace does not move money,
withdraw funds, accept a platform contract, or submit an external message.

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
Approval tests use the actual Python-generated protocol fixture at
`docs/evidence/revenue-review-protocol.json`, including its Unicode message and
trailing newlines. This is a clearly labeled disposable test record, not an
actual approval or customer commitment.

Unit tests and a production build are not browser, live model, isolated worker,
marketplace, delivery, or payment acceptance. Those claims require their separate
runtime evidence.
