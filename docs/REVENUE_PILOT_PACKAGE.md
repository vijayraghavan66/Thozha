# Direct-customer pilot package

**Status: owner-review draft; no customer selected, contacted, accepted, charged or
served by this package.** Updated on 6 December 2026 for the review changes on
`codex/revenue-mode` after checkpoint
`9a9b3d2425aa484a684a65a9a3145b9b0ab2f4ae`. Implementation below describes the
current candidate source; runtime acceptance remains a separate gate.

This is a reusable intake and proposal package for a legitimate direct customer.
It contains no customer identity, restricted marketplace material or fabricated
commercial evidence. Keep a completed copy private; do not commit customer
source, contact details, agreements or receipts to this public repository.

## 1. What can be offered after acceptance

The **implemented candidate capability** is a supervised fix for one small,
reproducible bug in Python standard-library code or isolated API business logic.
It prepares a changed-file archive and exact verification evidence for the owner
to review and deliver. Existing Web/Android reviews, isolated-worker gates,
immutable tests and financial records are implemented and have offline contract
coverage. That does not establish successful customer delivery.

**No service has yet passed this checkpoint's complete end-to-end commercial
acceptance.** Before treating the candidate capability as a supported paid
offering, complete the real authenticated model/isolated-worker rehearsal, exact
owner approval on the physical Vivo over the approved mobile-data route, verified
delivery preparation, and recovery/cancellation checks described in
[REVENUE_ACCEPTANCE.md](REVENUE_ACCEPTANCE.md). A legitimate customer pilot then
requires its own authorization, source, acceptance, delivery and financial
evidence. The complete outstanding ledger is in
[REVENUE_RUNTIME_EVIDENCE.md](REVENUE_RUNTIME_EVIDENCE.md);
[REVENUE_EVIDENCE.md](REVENUE_EVIDENCE.md) preserves the prior checkpoint.

At runtime checkpoint `24fc015`, the separate controller, worker and real
API/Web prerequisites were reached. After the restricted authentication-route
correction passed public connectivity checks, the latest genuine v4 attempt
timed out after 120.002 seconds without a completed text-probe record; partial
stream counts remain unknown. Owned cleanup stopped the application. **There is still
no accepted paid service profile.** This observation neither changes the limits
below nor authorizes a quote, deadline, submission, customer agreement or charge.

Later observations of that failed attempt found nine retry displays of 401;
credential validity and the underlying authentication cause remain unproved.
The bounded log diagnosis is now complete: a final check matched the same 79
retained auth records and the count of 11 oversized omissions, with no specific provider-code
category in the retained records. Account or integration authorization remains
a runtime blocker; a fresh login is not established as its remedy.
The separately verified cancellation fix at `d776006` has 59 passing offline
regressions but has not been deployed to the controller. Neither finding
establishes a completed model response, an independently verified customer
deliverable or a supported paid offering.

Do not send the proposal below as a ready-to-perform offer while those gates or
the customer's data-handling requirements remain unresolved. No deadline, price,
retention promise or external submission is approved by this document.

### Candidate service description

> A narrowly scoped Python bug fix: reproduce the agreed defect with your
> existing tests, prepare a patch, independently rerun the unchanged tests, and
> provide the reviewed changed files, their checksums, test evidence and known
> limitations. The agreed source and tests determine the scope. Deployment and
> changes to your production systems are excluded.

| Boundary | Required scope for the first pilot |
| --- | --- |
| Defect | One documented, reproducible Python or isolated API business-logic bug |
| Dependencies | Python standard library only; no package installation |
| Source | At most 24 selected regular files, 64 KiB per file and 256 KiB total; `.py`, `.json`, `.txt` or `.md` |
| Tests | Existing owner-reviewed `tests/test_*.py`, exact positive discovery count, explicit expected behavior |
| Execution | Approved isolated Linux worker and authenticated runtime; no host execution of customer source |
| Effort/deadline | At most 120 estimated owner minutes; intake deadline at least 24 hours ahead, with an explicit timezone |
| Runtime budgets | Fixed `unittest-tests` runner, 120 seconds per run; 1,800 seconds per attempt |
| Cumulative job limits | 8 writes, 4 test runs, 2 repairs; at most 3 parent attempts with explicit retry, without resetting those cumulative budgets |
| Commercial gate | INR only; at least ₹500 margin after the entire expense budget and at least ₹250 per estimated hour at intake |

These limits come from [the service policy](../openjarvis/src/openjarvis/revenue/policy.py)
and [the documented execution contract](REVENUE_MODE.md). They are capacity
limits, not a promise that every eligible task will succeed. Full framework
applications, live API calls, databases, credentials, production deployment,
unrestricted shell, frontend work and security testing are outside this pilot.
Do not describe a full FastAPI/Django service as eligible merely because it is
written in Python.

## 2. Private intake record

Use the existing [blank pilot intake](../scripts/revenue/PILOT_INTAKE_TEMPLATE.md)
as the per-customer record. The following fields make the first review concrete.
Leave unknown values marked **unresolved**; do not fill them from the simulated
acceptance fixture.

| Area | Owner/customer input required before an accepted job |
| --- | --- |
| Identity and channel | Customer/organization, authorized contact, exact intended recipient, owner-approved direct communication channel, original request reference |
| Problem | Current behavior, expected behavior, minimal reproduction, affected function/file and impact; one defect only |
| Source manifest | Exact selected relative paths, original SHA-256 values, file count and total bytes; no links, credentials or unrelated files |
| Acceptance tests | Existing test files and their hashes, exact expected discovery count, relevant failing assertion and acceptance criteria in plain language |
| Ownership | Who owns or licenses the selected source/tests; evidence of permission to copy and process them for this job |
| Confidentiality | Sensitive fields to remove; permitted model and worker recipients; prohibited disclosures; selected data-handling option below |
| Scope | Deliverables, exclusions, assumptions, supported environment and what constitutes a scope change |
| Commercial terms | Owner-entered INR amount, milestone amounts, application/proposal costs if any, estimated expenses, hard expense budget, payment timing and agreed cancellation/refund terms |
| Schedule | Owner-entered deadline with timezone, expected owner effort, review availability and customer response dependencies |
| Independent-work review | Owner's employment/contract review, permitted resources and accounts, tax review, direct-channel review and customer-data authorization |
| Retention | Data locations, permitted retention period, responsible operator, cleanup trigger, backup/provider constraints and any requirement that the current implementation cannot meet |
| Runtime selection | Exact paired owner, customer ID, `live`/`test` mode, private Revenue workspace preset and separately approved isolated-worker profile |
| Evidence | Actual customer acceptance reference and privately retained evidence hash; exact proposal revision/payload digest to which acceptance applies |

The completed intake is source evidence for review. Checking the two intake
rights/confidentiality boxes does not replace that evidence. The five existing
commercial-policy acknowledgments must also reflect actual owner review. For a
direct customer, record that no marketplace is being used; do not infer a
third-party permission from an acknowledgment.

### Customer and employer separation

Use a separate private directory and correctly bound workspace preset for this
customer. Use only accounts, equipment, time and source the owner is authorized
to use for the independent work. Employer code, internal documentation,
credentials, other clients' source and company-managed production access must
not be repurposed for the pilot. An unresolved employment, ownership or
confidentiality question keeps the pilot on hold; this package makes no legal
determination about those rights.

## 3. Data-handling decision before source intake

Select one arrangement with the customer before copying source. Record the
actual configured model/provider, worker, host and any evidence-storage
locations. This package makes no claim about an unspecified provider's training,
residency, retention or contract settings; confirm the applicable settings and
permission before processing.

| Arrangement | Current disposition |
| --- | --- |
| Authored, nonconfidential rehearsal data | Suitable for a clearly labeled `test` rehearsal. It is not a real customer or a commercial acceptance result. |
| Minimal authorized customer excerpt | Candidate pilot input after runtime acceptance and explicit customer permission for actual model/worker processing, the frozen registered-copy retention policy and its retained-text/provider exceptions. Remove unrelated source and sensitive data first. |
| Confidential source with restrictions | Proceed only if the actual configured services and available controls satisfy those recorded restrictions. Otherwise request an authorized nonconfidential reproduction or decline this pilot. |
| Offline-only processing, complete erasure/zero retention or an unverified location requirement | Unsupported by the current accepted workflow. Do not promise it or upload source while the requirement remains unresolved. |

**Registered-copy retention controls are implemented candidate functionality;
complete workflow acceptance remains pending.** The owner selects 1–7 days for
generated execution file copies. The server freezes the exact policy, scope,
exceptions, revision and digest into a proposal. Changing a customer's policy
affects future or newly revised proposals, not an existing accepted job. The
source clock starts at the first registered execution copy. Delivery archive
authorization expires no later than the source deadline or its independent
seven-day maximum, and explicit cleanup can make archives unavailable earlier.

Cleanup covers only registered generated execution file copies and task
archives. **Commercial review text, bounded task results and audit text, source
hashes and filenames remain; retained text can contain source excerpts.**
Customer originals, shared Codex data and provider/backup retention are outside
local cleanup. Proposal attachments have independent 1–168 hour expiry. These
limits must be accepted before processing; private file permissions and archive
expiry are not encryption, secure-erasure or zero-retention guarantees.

An owner can request source cleanup after a job finishes or is cancelled. A due
or requested cleanup records durable intent and may remain **pending** when a
task/process, worker or filesystem condition is unresolved. Do not promise that
every byte disappears at the configured hour. Inspect the actual cleanup state,
blockers and receipts; preserve the factual completion record only when the
server reports the registered scope removed. Do not manually remove paths to
bypass a pending task, review or recovery boundary.

The private intake must separately record the allowed source-copy period,
deliverable and proposal-attachment expiry, retained review/task/audit text,
receipt records, model/provider and backup arrangements, responsible operator
and review date with timezone. If those actual controls do not meet the
customer's requirement, leave the pilot blocked and do not upload the source.
The [Web behavior](../web/REVENUE.md) and [retention implementation](../openjarvis/src/openjarvis/revenue/retention.py)
define the currently reviewable local scope.

## 4. Proposal template for exact owner review

Complete every bracketed field from the private intake. This text is a draft,
not a message sent to anyone. The Web proposal form holds the complete review;
do not approve a digest for one text and send a materially different text.

| Proposal field | Owner-entered value |
| --- | --- |
| Recipient and request reference | `[EXACT APPROVED CONTACT/CHANNEL]`; `[CUSTOMER REQUEST REFERENCE]` |
| Scope | `Fix [ONE SPECIFIC DEFECT] in [SELECTED FILE/FUNCTION], against input manifest [SHA-256].` |
| Deliverables | Reviewed changed-file ZIP; input/candidate/changed-file hashes; original failure and independent unchanged-test evidence; clear limitations |
| Amount/currency | `[OWNER-ENTERED TOTAL] INR`; entered as integer paise in the API |
| Deadline | `[OWNER-ENTERED DATE AND TIME WITH TIMEZONE]`; do not promise it until current feasibility and availability are checked |
| Milestones/payment | `[AGREED MILESTONE(S), AMOUNTS AND PAYMENT TIMING]`; milestone amounts must sum to the exact total |
| Expenses | `[ESTIMATE] INR`, including any application cost; `[HARD BUDGET] INR`; owner review before exceeding scope/budget |
| Acceptance | `[EXACT EXPECTED BEHAVIOR]`, unchanged `[TEST PATHS/HASHES]`, exactly `[N]` discovered tests and the verifier requirements below |
| Assumptions | `[SUPPORTED PYTHON/INPUT CONDITIONS]`; source/test permission; agreed actual processing/retention arrangement |
| Exclusions | Deployment, production access, new features, dependency installation, live APIs and work outside the selected manifest |
| Cancellation/changes | `[OWNER/CUSTOMER-AGREED TERMS]`; no invented guarantee or automatic refund action |
| Proposal attachments | `[]` or explicitly imported/selected owner-authorized TXT/MD/PDF files, at most 32 KiB each and 10 per proposal, with exact server artifact ID/hash/filename and expiry; filenames or caller-provided hashes alone are refused |
| Frozen source policy | `[EXACT SERVER POLICY DIGEST]`, 1–7 day registered-copy period, seven-day archive maximum and explicit retained-text/provider exceptions; review the complete server-derived snapshot |

**Unapproved arithmetic example only:** a ₹1,250 total quote with a ₹250 expense
cap leaves ₹1,000 before tax and owner-time valuation if fully collected with no
refund and no other allocated expense. This is not market pricing evidence or
permission to quote that amount. The owner must enter the actual amount and
deadline; no example is preapproved or written to a live record.

### Draft outgoing message

> Hello [CUSTOMER CONTACT],
>
> I propose to fix [SPECIFIC DEFECT] in the selected [FILES/FUNCTION] using the
> existing [TEST SUITE] and agreed input manifest [HASH]. The agreed result is
> [EXPECTED BEHAVIOR]. I will provide the reviewed changed files, checksums,
> original-failure evidence, independent unchanged-test results and limitations.
>
> The total proposed price is [OWNER-ENTERED AMOUNT] INR. The proposed delivery
> deadline is [OWNER-ENTERED DATE/TIME/TIMEZONE], subject to the recorded source,
> acceptance and access requirements. Payment/milestone terms are [AGREED TERMS].
>
> This scope excludes deployment, production access, dependency installation,
> live API/database work and new features. Source processing and retention will
> follow [THE SPECIFIC ARRANGEMENT REVIEWED WITH YOU]. A change to the source,
> tests or requested behavior requires a new scope review before further work.
>
> Please confirm that you are authorized to provide the selected source/tests
> and that this exact scope, price, deadline, acceptance criteria and
> data-handling arrangement match your request. [OWNER NAME]

Keep the final full outgoing message within the API's 4,000-character bound.
Preserve the approved wording, Unicode and whitespace. Review the exact
recipient, amount, deadline, revision, `record_mode`, complete payload hash and
operation digest in the normal approval surface. An approval authorizes that
payload; it does not contact the customer or establish customer acceptance.

The owner submits through the separately agreed direct channel and records what
actually happened. A delivery/submission outcome of `unknown` remains unresolved
until supported evidence establishes it; do not resend blindly. Job creation
requires actual owner-verified customer acceptance, its reference/hash and the
same approved proposal digest. If approval expires before job creation, re-review
the unchanged exact proposal through the supported flow; never fabricate an
earlier decision or customer receipt.

## 5. Execution and delivery acceptance record

The first rehearsal stays in `test` mode. A genuine customer record uses `live`
only with real customer input; changing a label does not turn fixture evidence
into customer acceptance. The server derives execution evidence from the real
task, not a copied test report or client-supplied success flag.

| Gate | Required evidence |
| --- | --- |
| Authority | Current exact owner approval; genuine accepted proposal digest; reviewed rights/data terms; correctly bound owner/customer/mode preset |
| Input freeze | Exact original source manifest and immutable customer test hashes captured by the server |
| Optional public research | Explicit owner question and 1–5 public repositories before development; if requested, matching pinned-source receipts from the real research/verification children and a sealed packet bound to the accepted proposal. This proves source provenance, not customer test success. No customer source is shared with these research roles. |
| Reproduction | Actual isolated fixed-runner assertion failure for the accepted defect, exact positive test count and unchanged original source; no discovery error, timeout or skipped-test substitute |
| Coding | Actual scoped child/task identity and changes within the cumulative capability budget; original acceptance tests remain unchanged |
| Independent verification | Distinct verifier and sealed candidate; completed zero-exit runner, no timeout, exact expected discovery count, zero failures/errors/skips/expected failures/unexpected successes, unchanged candidate and required isolation receipt |
| Delivery preparation | Completed bound parent/children; actual ZIP bytes, changed-file manifest, input/candidate hashes, test evidence, artifact ID/hash and expiry |
| Owner delivery decision | Full exact recipient/message, accepted scope, limitations and verified attachments reviewed together; current revision/digests and unexpired archive |
| Actual delivery | Owner submits through the approved direct channel, then records an authentic receipt reference and evidence hash; approval alone is not delivery |
| Customer result | Actual acknowledgment/feedback and any unresolved discrepancy, recorded without changing the immutable tests to obtain a pass |

Download and verify the current archive hash before sending. Artifact expiry can
invalidate a fresh delivery authorization; use the supported new-verification/
review path rather than substituting different bytes under an old digest.
Historical receipt reconciliation records a past outcome and does not resend
the archive. If execution, verification, deadline or budget checks fail, leave
the job blocked or needing review and explain the limitation. An explicit retry
must still fit remaining cumulative limits; it is not an automatic fresh budget.

Changed requirements or tests need a separately reviewed scope/job. Do not edit
an accepted proposal or bypass immutable customer tests inside the current job.
Passing the agreed tests establishes the tested behavior; it is not a claim that
all possible inputs, security properties or customer systems have been verified.

## 6. Payment evidence and the ₹2,000 weekly target

Keep quotes, forecasts, customer acceptance, delivery and cash receipts as
separate facts. Record actual payment, fee, expense or refund dates, amounts,
job association and unique source references. Confirm a ledger entry only after
the owner checks the real source evidence and records its hash. A stored hash
identifies evidence; it does not independently prove that a receipt is genuine.
Unverified/test entries do not count as actual earnings. An agreed value is not
a payment, and a withdrawal/settlement/bank credit is not a second sale.

The implemented cash view is:

```text
weekly profit before tax = confirmed customer payments
                          - confirmed refunds
                          - confirmed fees and recorded expenses
```

The dashboard week starts Monday in `Asia/Kolkata`. Payment dates can put an
otherwise completed job's income in a later week. Available funds stays unknown
without an actual verified balance observation; historical profit does not
establish a bank balance. These are product accounting definitions, not a tax
calculation or tax-treatment recommendation.

### Planning arithmetic, not demand or income

Assume the unapproved ₹1,250 example is agreed and fully paid, actual expense is
₹250 per job, there are no refunds and no other weekly costs:

| Fully paid jobs in the same reporting week | Payments | Expenses | Profit before tax |
| --- | ---: | ---: | ---: |
| 0 | ₹0 | ₹0 | ₹0 |
| 1 | ₹1,250 | ₹250 | ₹1,000 |
| 2 | ₹2,500 | ₹500 | ₹2,000 |

Two jobs meet the ₹2,000 target only under those assumptions. Four fully paid jobs
at the policy's minimum ₹500 margin reach the same arithmetic total. Neither
case demonstrates customer demand, delivery capacity, collection success or
take-home income. If the two-job week also incurs ₹300 of other recorded expense,
its profit becomes ₹1,700. A ₹500 refund would reduce the original example to
₹1,500. Costs incurred without any paid job can produce a loss.

At two hours of owner effort per job, two jobs use four hours and yield ₹500 per
hour before tax under the example. If acquisition, communication and bookkeeping
take two additional hours, the same ₹2,000 is about ₹333 per total owner hour.
Owner labor is not automatically deducted by the cash ledger; track actual time
separately and reassess the service if the estimate is unrealistic. The pilot
should produce evidence about effort and cost, not assume a sales pipeline.

## 7. Completion record and next decision

Keep this final record private and leave every unperformed item pending:

- Actual customer/request and owner-approved scope/price/deadline.
- Proposal approval identity/digest and genuine customer acceptance evidence.
- Original input/test manifests, real task/child identities and verifier receipt.
- Delivery archive hash/expiry, exact delivery review and actual send outcome.
- Actual customer feedback; defects, limits and unresolved issues.
- Actual payments/refunds/expenses and verification status; total owner minutes.
- Retention decisions, outstanding source copies/cleanup and any completed
  cleanup evidence, with no unverified erasure claim.

One verified pilot may support a narrow decision to repeat, revise or stop this
service. It does not establish unattended commercial reliability or a recurring
₹2,000 weekly income. Until the real runtime and customer gates are completed,
this package remains prepared intake and review material.

## Repository references

- [Service policy](../openjarvis/src/openjarvis/revenue/policy.py) and
  [validated input models](../openjarvis/src/openjarvis/revenue/models.py).
- [Revenue behavior and limitations](REVENUE_MODE.md) and
  [API/approval contract](REVENUE_API_CONTRACT.md).
- [Acceptance procedure](REVENUE_ACCEPTANCE.md),
  [evidence and outstanding gates](REVENUE_EVIDENCE.md), and
  [blank private intake](../scripts/revenue/PILOT_INTAKE_TEMPLATE.md).

This package uses repository-supported boundaries and explicit planning
assumptions. It makes no external legal, employment, tax or marketplace-policy
claim and is not a substitute for the owner's applicable agreements and review.
