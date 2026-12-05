# Revenue Mode API contract, v1

Development contract for the first supported Python/API bug-fix service. All money
is integer minor units. The initial service quotes and dashboard target use INR.
No currency conversion, marketplace submission, contract acceptance, transfer or
withdrawal is performed by these endpoints. Actual and simulated records are
separated by `record_mode: "live" | "test"` on every business entity.

## Authentication and shape

Android base: `/v1/jarvis/revenue`. Browser base: `/v1/web/revenue`.
GET requests include `requester_device_id` (32 lowercase hex); Android derives the
same owner from its token. Browser revalidates the mapped active paired device.
Every mutation includes `requester_device_id` and a 16–128 URL-safe
`idempotency_key`. No client supplies owner actors or filesystem paths.

`GET /dashboard` returns:

```
{
 schema_version: 1, requester_device_id, generated_at,
 service: {id, name, currency:"INR", weekly_target_minor:200000,
   minimum_profit_minor:50000, max_files:24, max_file_bytes:65536,
   max_total_bytes:262144, max_duration_seconds:1800, max_repair_attempts:2,
   test_command:"unittest-tests", dependencies:["Python standard library"],
   limitations:[string]},
 policy: {commercial_review_required:true, external_submission_enabled:false,
   withdrawals_enabled:false, employment_review_confirmed:boolean},
 metrics: {currency:"INR", weekly_target_minor:200000,
   weekly_revenue_minor, weekly_expenses_minor, weekly_profit_minor,
   monthly_revenue_minor, monthly_expenses_minor, monthly_profit_minor,
   forecast_profit_minor, pending_payment_minor, confirmed_bank_credits_minor,
   available_funds_minor:null|integer, test_record_count:integer},
 health: {scheduler:{status,message}, worker:{status,message},
   execution:{status,message}, marketplace:{status,message}},
 customers: [Customer], opportunities:[Opportunity], proposals:[Proposal],
 jobs:[Job], deliverables:[Delivery], approvals:[ApprovalRef],
 ledger:[LedgerEntry], activity:[Activity], deadlines:[Deadline],
 workspace_presets:[{id,name}], truncated:boolean
}
```

All lists are bounded and owner filtered. Exact objects are available through
`GET /{customers|opportunities|proposals|jobs|deliveries|ledger}/{id}`. Detail includes
fields omitted from a compact dashboard. `GET /proposals/{id}` and
`GET /deliveries/{id}` return the complete immutable review payload.

Common fields: `id`, `record_mode`, `created_at`, `updated_at`.

* Customer: `name`, `contact`, `source` (`direct` or `manual`).
* Opportunity: `customer_id`, `title`, `description`, `source`, `source_ref`,
  `currency`, `budget_minor`, `estimated_expenses_minor`, `expense_budget_minor`,
  `estimated_minutes`, `deadline_at` (ISO8601 with offset), `language` (`python`),
  `dependencies` (array), `file_count`, `total_bytes`, `expected_test_count`,
  `rights_confirmed`, `confidentiality_confirmed`, `status`,
  `assessment:{eligible,score,reasons:[string],forecast_profit_minor}`.
* Proposal: `opportunity_id`, `customer_id`, `revision`, `status`,
  `payload_digest`, `approval_id:null|string`, `task_id:null|string`, plus payload:
  `recipient`, `job_reference`, `scope`, `deliverables:[string]`, `amount_minor`,
  `currency`, `deadline_at`, `milestones:[{name,amount_minor}]`,
  `application_cost_minor`, `estimated_expenses_minor`, `expense_budget_minor`,
  `assumptions:[string]`, `exclusions:[string]`, `acceptance_criteria:[string]`,
  `expected_test_count`, `attachments:[{filename,sha256,artifact_id?}]`,
  `outgoing_message`. Status is `draft|awaiting_approval|approved|rejected|
  changes_requested|expired|submission_unknown|submitted|needs_review`.
* ApprovalRef: `id`, `task_id`, `operation_digest`, `kind` (`proposal|delivery`),
  `entity_id`, `revision`, `status`, `expires_at`, `record_mode`.
* Job: `proposal_id`, `customer_id`, `title`, `amount_minor`, `currency`,
  `deadline_at`, `status`, `task_id:null|string`, `task_idempotency_key:null|string`,
  `input_revision:null|string`, `candidate_digest:null|string`,
  `attempts`, `max_attempts`, `blockers:[string]`, `acceptance_evidence`.
* Delivery: `job_id`, `customer_id`, `revision`, `status`, `payload_digest`,
  `approval_id`, `task_id` (review task), `execution_task_id`, `recipient`,
  `scope`, `outgoing_message`, `limitations:[string]`, `attachments`,
  `candidate_digest`, `input_revision`, `artifact_expires_at`, `verification`
  (server-derived). Approval expiry is capped by the exact artifact expiry.
* LedgerEntry: `job_id:null|string`, `kind`, `amount_minor`, `currency`,
  `status` (`unverified|confirmed`), `occurred_at`, `evidence_reference`,
  `evidence_sha256`, `note`, `record_mode`. Kinds: `agreed_value`,
  `customer_payment`, `platform_fee`, `refund`, `infrastructure_expense`,
  `proposal_expense`, `available_funds`, `withdrawal`, `settlement`, `bank_credit`.
  Confirmed entries require owner-verified source evidence. Test entries NEVER
  affect actual metrics. Available funds is the latest verified balance snapshot,
  not a sum. Withdrawal/settlement/bank credit are not counted again as income.
* Activity: `id`, `entity_type`, `entity_id`, `event`, `created_at`, `record_mode`,
  `summary` (content-free stage description).
* Deadline: `job_id`, `title`, `deadline_at`, `overdue`, `record_mode`.

## Mutations

`POST /customers`: customer fields above plus `record_mode`.

`POST /opportunities`: opportunity input fields above plus `record_mode`.
Source can initially be `manual` or `direct`; official connectors are disabled
until an approved provider integration is provisioned. Duplicate source/reference
in the same owner and record mode returns the existing record only when identical.

`POST /proposals`: `opportunity_id` plus complete proposal payload. Server derives
customer, mode, revision, digests and status. Missing optional arrays default empty;
scope, acceptance, outgoing message, recipient, value and deadline are required.

`POST /proposals/{id}/revise`: `expected_revision`, `expected_payload_digest`,
`proposal` (complete replacement payload). Every material edit invalidates prior
approval; accepted jobs cannot be silently changed.

`POST /{proposals|deliveries}/{id}/request-approval`: `expected_revision`,
`expected_payload_digest`. Returns the entity plus its new `approval` reference.
Existing Supervisor `/approvals/{id}` shows `revenue_details` containing the
**complete** bound payload. Decisions use the existing exact-digest approval API;
approval records authorization only (`executed:false`), never submits anything.

`POST /{proposals|deliveries}/{id}/request-changes`: `expected_revision`,
`expected_payload_digest`, `reason`. Invalidates the pending/approved review and
sets `changes_requested`, with no financial or external side effect.

`POST /jobs`: `proposal_id`, `acceptance_evidence:{reference,sha256,
owner_verified:true,accepted_payload_digest}`. Requires current approved proposal
and explicit evidence of actual customer acceptance (test mode accepts clearly
labeled simulated evidence). This records an already accepted job; it does not
accept an external contract. Paid jobs require employment/contract/tax/marketplace
review acknowledgment before execution, through `POST /policy/review` with the
four named checks plus `customer_data_authorized` true.

`POST /jobs/{id}/start`: `workspace_preset_id` (host-configured revenue-only
selection), `expected_proposal_digest`. Requires legitimate acceptance, an active
configured runtime and a valid isolated-worker profile; captures exact source and
immutable test manifest. Configuration is reported as `configured_unverified`;
authentication and isolation still require a real successful execution. No
client-provided command/path/agent result is accepted. Presets expose
`id`, `name`, `customer_id`, and `record_mode`; local roots/paths stay server-side.

`POST /jobs/{id}/cancel`: cancels the bound Supervisor task, persists cleanup and
job status; does not claim remote cleanup when unconfirmed.

`POST /jobs/{id}/prepare-delivery`: `recipient`, `outgoing_message`,
`limitations:[string]`. Only actual independently verified task evidence and exact
artifact hashes may create a delivery. Evidence is never supplied by the client.

`POST /{proposals|deliveries}/{id}/receipt`: `expected_payload_digest`,
`outcome` (`confirmed|unknown|confirmed_not_sent`), `provider`, `reference`,
`evidence_sha256`, `owner_verified:true`. Records a manually verified provider
receipt. Unknown outcomes block a new submission; no automatic network replay.

`POST /ledger`: entry fields plus `owner_verified:boolean`. Unverified entries
stay out of metrics. Confirmed entries require a source reference and SHA256;
the UI must label this an owner-verified record, never an independently fetched
provider balance. Positive amounts only; refunds and expenses use their kind.

`POST /ledger/{id}/confirm`: `expected_revision`, `expected_payload_digest`,
`evidence_reference`, `evidence_sha256`, `owner_verified:true`. Confirms an exact
existing unverified amount/kind/job after source review. Preserves the previous
record in a confirmation audit, rejects duplicate source transaction evidence,
and changes no amount. Confirmed entries cannot be silently edited.

Create/update responses return the entity directly; approval request returns
`{entity,approval}`; policy returns `policy`; cancellation/start returns `Job`.
Errors use ordinary FastAPI `detail`, 404 for absent/foreign records, 409 for stale
revision/state/idempotency conflicts, 422 for invalid/unsupported input, and 503
for a real runtime/integration gate. No endpoint fabricates completion.

## Complete review protocol

Supervisor approval detail adds `revenue_details`. Its `review` field is the
complete immutable review object, independently of the truncated/redacted
generic `canonical_arguments`. Clients must refuse decisions when the full
review is missing or either hash disagrees:

```
payload_digest = sha256(canonical_json(review))
arguments = {
  revenue: {kind, entity_id, revision, record_mode, payload_digest},
  review
}
operation_digest = sha256(canonical_json({
  operation: "revenue:proposal" | "revenue:delivery",
  target: review.recipient,
  arguments
}))
```

Canonical JSON uses recursively sorted object keys, compact separators, UTF-8,
and unescaped Unicode. Array order and all message whitespace remain significant.
Numeric review fields are integers; float/unsafe-integer review values are
refused by clients. `canonical_review_json` is provided for diagnosis, but it
does not replace verification of the displayed full `review` object.

`docs/evidence/revenue-review-protocol.json` is an actual backend-produced
protocol fixture shared by Web and Android tests. It is explicitly test mode,
with no decided approval or execution. It proves cross-language digest handling,
not owner or business acceptance.

## Optional explicit provider read

`POST /providers/upwork/search`: authenticated requester plus
`owner_directed:true` and owner-entered `search_expression`. The endpoint reads
only its private server-configured approved-use profile. It returns at most five
newest-first results, source attribution, the expression, observation time, and
`persisted:false`, `ranked:false`. The browser keeps them only in the mounted
search panel; no opportunity, ledger, memory, or agent input is created.

The request is an explicit read, not a durable business mutation and not a
scheduled-discovery capability. Rate errors include a bounded `Retry-After`
header. The adapter does not retry, refresh credentials, page through results,
submit proposals, or accept contracts. See
[REVENUE_MARKETPLACE_RESEARCH.md](REVENUE_MARKETPLACE_RESEARCH.md) for current
official policy and configuration requirements.
