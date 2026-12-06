# Revenue Mode implementation and evidence ledger

Reviewed: **5 December 2026**. Development branch: `codex/revenue-mode`.
Verified implementation commit:
`5b6a8c27e61e1124f93118aaf1dfd82361d16d29`.

This checkpoint implements the business workflow and its offline contracts. It
does **not** establish the requested first business milestone. No actual customer
job, model/isolated-worker run, physical Vivo review, external submission,
customer payment, withdrawal, production deployment, or GitHub Actions run was
performed during this Revenue implementation.

Machine-readable results and final source identities are recorded in
[revenue-validation.json](evidence/revenue-validation.json). Android's actual
build, tests, APK, signing, native-library and source hashes are separately in
[revenue-android-validation.json](evidence/revenue-android-validation.json).
Behavior and supported scope are explained in [REVENUE_MODE.md](REVENUE_MODE.md).

## Final verification snapshot

| Gate | Observed result | Interpretation |
| --- | --- | --- |
| Full guarded backend | **10,638 passed, 17 failed, 117 skipped** in 137.55 seconds | All 17 failure identities match the inherited environment classification; no additional failing IDs. Exit code 1, not an all-green suite. |
| Focused Revenue backend | **145 passed** | Store/API/execution/readiness/provider contracts; overlaps the full suite. |
| Artifact ownership follow-up | **3 passed** | Real Supervisor store, verified ZIP response, foreign/incomplete/mismatched-owner refusal. Included in the final full run. |
| Web full suite before final additions | **112 passed**, 28 files | Last full Web run; five later ledger/retry cases were checked in the focused suite. |
| Final focused Web Revenue | **42 passed**, 9 files | Latest Revenue state, forms, exact reviews, finance, retry and mutation guards. |
| Web TypeScript / ESLint / production build | **Passed** | Build and source validation; no fresh browser E2E claim. |
| Final app JVM | **92 passed**, including 32 Revenue cases | Actual Android app test task, zero failures/errors/skips. |
| Android APK / lint / test-source compile | **Passed** | Lint has 0 errors, 113 warnings and 5 hints; instrumentation compiled, not run on a phone. |
| Standalone Android contracts | **57 passed**, plus existing executable harnesses | Overlaps app JVM tests; do not sum as unique tests. |
| Optional Firebase source compile | **Passed** | Real SDK compile, no Firebase project credentials; APK runtime FCM remains false. |
| Final new launcher suite | **18 passed** | Private explicit configuration, API-only propagation, no implicit host/worker execution. |
| Earlier combined launcher suite | **29 passed, 1 deselected** | Existing literal-loopback listener test cannot run under the kernel network guard; final new cases are covered above. |
| Acceptance API client | **36 passed** | Mock HTTP/client contracts only, not the simulated job through a live pipeline. |
| Critical Ruff / diff checks | **Passed** | `E9,F63,F7,F82` across source/tests/platform/cloud/Revenue scripts and whitespace checks. |

The final debug APK is **95,850,874 bytes**, SHA-256
`b65f1b0ce97648bb32773ef4ddbf4351abbd2255a3e7a4c8760cd33200e5f7ec`.
It supersedes the earlier build produced before the signed-net-revenue correction.
The package is `com.jarvis.companion.debug`, version `0.1.4` / code `5`, ARM64,
minimum SDK 26 and target SDK 37. Its signer certificate SHA-256 is
`160957345dd0dbab4d87690fee79308951ba78a40149f294f74f7ed0d0f91091`.
Signature and 16 KiB ZIP-entry alignment checks passed; installed-phone signer
comparison and device execution were not performed.

## Baseline reconciliation

The user identified two distinct checkpoints:

| Checkpoint | Role in this work |
| --- | --- |
| `12f64d3a0d1d9e289bf9111a0b0354e5acc30f79` | Older production-integration/audit baseline; also the remote integration head observed during reconciliation |
| `141e352135350b5cf5d798c61f9c6da3ad1e6c9e` | Recovered newer cloud checkpoint, inspected before implementation and used as the Revenue branch base |

The newer source already contained the coding/verifier child broker, isolated
worker protocol, immutable tests/candidate sealing, artifact publication,
portable private-file boundaries, worker-profile binding and cancellation,
Android notification/profile work, Windows native source, and multi-platform CI.
Those systems were reused. The older audit was not treated as a list of missing
features to rebuild.

The prior cloud evidence is retained in
[CLOUD_DEVELOPMENT_EVIDENCE.md](CLOUD_DEVELOPMENT_EVIDENCE.md) and
[cloud-test-summary.json](evidence/cloud-test-summary.json). Prior native or
model acceptances in the repository are historical; they are not Revenue
acceptance from this Linux session.

## Runtime audit disposition

| Original finding | Result against the newer source | Action/evidence |
| --- | --- | --- |
| Nonzero test exit reported as success | Already corrected in the recovered worker/verifier path | Retained actual outcome checks; audited existing regression cases; Revenue additionally binds original reproduction and final proof |
| Timeout reported as success | Already corrected | Retained explicit timeout and runner-completion checks; Revenue rejects timeout as either reproduction or verification |
| Zero tests accepted | Already corrected | Retained positive discovery; Revenue requires the exact accepted count and zero skips/expected failures/unexpected successes |
| Missing `LeaseLost` | Definition/import already present | No duplicate exception introduced |
| Scheduler dies on unexpected errors | Confirmed remaining defect | Catch failures around claim/wait, bounded recovery, preserve loop operation; regression tests exercise actual scheduler lifecycle |
| Missing scheduler liveness | Confirmed remaining gap | Real loop/reaper liveness and heartbeat/error projection; new goal execution refuses a stopped/unready scheduler; Revenue start separately checks Link/worker readiness |
| Cross-device approval disclosure | Confirmed remaining defect | Authoritative task ownership before approval projection or digest-conflict detail; foreign/absent responses agree |
| Inconsistent task/approval ownership | Confirmed remaining defect | Shared canonical owner resolution, matching task/run ownership, owner-filtered list queries before LIMIT, exact read/cancel/decision gates |

No test assertion was relaxed to make an unsafe process outcome, foreign owner,
stale approval, missing worker, or unverified candidate pass.

## Revenue-specific review findings fixed

Independent review and integration testing found and corrected these concrete
issues during development:

* A crash between execution reservation and full task/workspace publication
  could leave a reserved Revenue task eligible for an ordinary queue path. The
  runner now requires exact published job/attempt/input/workspace bindings under
  the shared store lock, or pauses the task before a model runs.
* A late verification observer could overwrite an intervening cancellation or
  expense-budget stop. Checkpoint updates now compare the observed status/task/
  attempt/input state before applying a new result.
* Cancellation initially used a task identity read before the transaction. It
  now rechecks the current job/task under the shared lock before durable stop.
* Message normalization could strip approved outgoing whitespace. Exact messages
  now preserve Unicode and newlines while refusing whitespace-only content.
* A delivery review could outlive its archive. Fresh authorization checks the
  current artifact expiry, and review expiry is capped by it. Unknown historical
  submission can still be reconciled from exact evidence without replay.
* Ledger confirmation required an immutable audit and cross-category transaction
  deduplication. Confirmation now preserves original financial identity and
  previous content; one cash reference cannot be counted as a second cash kind.
* Web mutation completion could dismiss another form or act under a changed
  requester. Immutable captured context, exact retries, and a pending-write modal
  guard now cover those transitions.
* Android cached data could be relabeled during a profile switch, and a stale
  approval screen could be paired with a newer same-ID record. Immutable
  publishing generations and displayed-review comparisons now prevent both.
* Android initially rejected legitimate negative net revenue after refunds.
  Signed net-revenue metrics now match the backend; money counters still enforce
  their own nonnegative/integer contracts.
* The managed launcher correctly filtered ambient Revenue configuration but had
  no explicit opt-in path. Private `--revenue-workspaces` and `--upwork-profile`
  options now validate configuration and pass it only to the API process.
* The acceptance client's first draft attempted an unsupported private-file
  replacement. Its state is now a bounded immutable, hash-linked journal with
  request identity persisted before each request. Fixture manifests are compared
  against actual server input/candidate/test evidence.

These are implementation/regression results. They do not turn synthetic fixture
approvals or fake worker receipts into owner or commercial acceptance.

## Verification method and limits

Backend suites ran using the repository's real Python environment and native
extension under `scripts/cloud/offline_backend.py`. Its inherited kernel guard
denies all IPv4/IPv6 sockets for the process tree, including loopback. The guard
was not weakened to run project code, install a package, invoke an external model,
or turn a network-dependent test green.

The full backend selection excludes explicitly live/cloud/platform-specific
markers, uses two workers, and writes JUnit output. The exact command is:

```bash
cd openjarvis
PYTHONPATH=src:../jarvis-link/host/src .venv/bin/python \
  ../scripts/cloud/offline_backend.py -- .venv/bin/python -m pytest tests \
  -n 2 -q --tb=short \
  -m 'not live and not cloud and not hub and not live_channel and not live_external and not docker and not modal and not nvidia and not amd and not apple and not macos15' \
  --junitxml=/tmp/thozha-revenue-backend.xml
```

The failure comparison uses exact JUnit test identities, not just a similar total.
The inherited baseline has nine literal-loopback failures under this guard and
eight filesystem Unix-socket failures imposed by this host. A run containing
those failures is **not a green full-suite result**. Windows/macOS native tests
and device tests still need their real environments.

The first parallel collection attempt found a dynamic expiry timestamp embedded
in a generated test ID. It now has a stable explicit ID, with the expiry assertion
unchanged. The first completed run also found two artifact-route fixtures using
an obsolete fake Supervisor interface. Those fixtures were replaced with the
real Supervisor store, preserving owner/completion assertions and adding a
task/run-owner disagreement rejection case. The three focused artifact cases
passed before the repeated unchanged full selection.

Focused Revenue tests exercise policy, idempotency, owner boundaries, exact
approvals, finance, deadlines, quotas, original failure reproduction, sealed
candidate verification, artifacts, restart publication, provider restrictions,
and stale-state races. `tests/tasks/test_revenue_execution.py` explicitly uses a
fake remote transport. The actual stores and artifact bytes are tested; actual
model and worker execution are not.

The Web results distinguish the last full suite from the final focused additions.
TypeScript, ESLint, and the production build passed. A fresh Playwright browser
could not be provisioned in this environment after the official Chromium download
returned HTTP 403; no new Revenue browser E2E success is claimed.

The Android gate built the genuine app with its existing TDLib/OpenSSL JNI,
executed JVM tests, ran lint, and compiled instrumentation source. Separate
standalone JVM tests overlap the app suite and must not be added as independent
coverage. The optional real Firebase SDK source compiled without creating a
Firebase project configuration; the normal debug APK remains
`FCM_CONFIGURED=false`. A compiled instrumentation test is not a device run.

## Cross-client approval evidence

[revenue-review-protocol.json](evidence/revenue-review-protocol.json) was generated
by the actual backend review projection using a disposable database and test
owner. It includes a 2,040-character Tamil/ASCII message with exact trailing
newlines. Its classifications are `protocol_test_fixture_only`,
`approval_decided:false`, and `execution_performed:false`.

| Digest | Value |
| --- | --- |
| Full review SHA-256 | `6e2a2f7eab654a45aa886400a216572d25876467ed70b754b95fea6345666dc3` |
| Supervisor operation SHA-256 | `80d7fca879db4e9235d988a26256f21c57f5e350221086c2a4c89c7760b3f6de` |

Both clients verify these values from the full review object independently of
redacted generic approval arguments. CI component selection includes both clients
when this shared fixture changes.

## Marketplace evidence

[REVENUE_MARKETPLACE_RESEARCH.md](REVENUE_MARKETPLACE_RESEARCH.md) contains the
official source URLs and implementation rationale. Current Upwork API/MCP terms
restrict autonomous ranking and consequential selection; the implemented search
therefore stays owner-directed, transient, and separate from scored manual
opportunities and the model pipeline. The reader validates a private approved-use
profile, fixed endpoint/query, bounded response/time, token expiry, GraphQL errors,
and rate cooldown. These assertions were tested with offline transports only.

No live token was used. A local approval checkbox cannot prove Upwork approved
the application, that a token is valid, or that a new commercial use is allowed.
No alternative scraper, custom hosted MCP callback workaround, external proposal
submission, or paid service was introduced.

## Remaining acceptance ledger

| Required gate | Current status | Evidence needed |
| --- | --- | --- |
| Authenticated model and isolated worker | NOT RUN | Approved runtime account, provisioned/pinned Linux worker, actual successful isolated execution and cancellation/cleanup |
| Simulated customer through real pipeline | PREPARED, NOT RUN | `scripts/revenue/acceptance.py` against the real paired API, actual owner decisions, original failing suite, distinct completed coder/verifier, bound artifact |
| Physical Vivo mobile data, host LAN unavailable | NOT RUN | Actual phone/route, exact remotely fetched review, real owner decision, reconnect/profile/notification checks through allowed connectivity |
| Delivery preparation from real verified result | NOT RUN | Actual candidate/archive SHA-256 and test evidence, complete owner review |
| Genuine pilot | AWAITING CUSTOMER INPUT | Customer-authorized brief/source/tests, agreed scope/price/deadline, legitimate acceptance evidence and delivery channel |
| Automatic research phase within a Revenue job | NOT CONNECTED | Existing separate research tasks are available; confidential customer research needs an explicitly scoped integration with the development parent |
| Live financial evidence | NOT RUN | Actual payment/fee/refund/balance source documents, owner verification; no made-up income |
| Marketplace production connection | DISABLED | Correct provider approval, credential provision and explicit live retrieval acceptance |
| Hosted CI / native Windows/macOS execution | NOT RUN HERE | Published branch and real platform jobs; inherited source checks do not replace native acceptance |
| Production deployment | NOT PERFORMED | Concrete reviewed deployment and owner authorization after acceptance |

The authored acceptance fixture and blank pilot intake are useful setup work,
not a fabricated customer. The client cannot decide approvals, contact a
marketplace, record live money, execute customer source locally, or silently
repeat a side effect. See [REVENUE_ACCEPTANCE.md](REVENUE_ACCEPTANCE.md).

## Branch publication and recoverable handoff

The connected repository was checked and reported read access with
`push:false`. No write credential or branch permission was available. This is an
access limitation, not a request to approve implementation already authorized by
the user. No production branch was changed and no push or PR success is claimed.

Verified local commits are delivered with a Git bundle, cumulative patch,
source/validation metadata, and restore instructions. The handoff preserves both
the recovered cloud history and the new Revenue work so a write-enabled checkout
can review and publish the exact branch. The separate identified APK is a debug
artifact; its unchanged version label alone cannot identify these changes.
