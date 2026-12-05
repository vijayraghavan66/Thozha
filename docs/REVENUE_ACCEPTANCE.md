# Revenue Mode: staged acceptance and a real pilot

This package exercises **real Thozha APIs with explicitly simulated business records**. It supplies a deliberately broken, two-file Python standard-library application and three immutable tests. It does not include a customer, income, a marketplace account, model authentication, an SSH worker, or an owner decision.

The fixture files are authored input. Their existence does not prove a test run. The client unit tests use mocked HTTP and do not prove that a model, worker, phone or customer workflow operates. A successful future fixture run through the actual authenticated model and isolated worker is a separate acceptance result. A paid customer pilot is a further, separately authorized step.

**The complete live job is not yet accepted.** The actual runtime, paired test
intake, worker preflight and pending browser review now have partial evidence in
[REVENUE_RUNTIME_EVIDENCE.md](REVENUE_RUNTIME_EVIDENCE.md). Record each observed
gate separately. Do not replace an unavailable gate with a fake receipt, a host
test command, a browser simulation or a pytest transport double.

## Files and execution boundaries

| File | Purpose |
| --- | --- |
| `scripts/revenue/acceptance.py` | Explicit staged API client; no polling, automatic retries, approval decisions, external sends, deployment or project execution. |
| `scripts/revenue/fixture/api_logic.py` | Intentionally adds a discount instead of subtracting it. Disposable input only. |
| `scripts/revenue/fixture/tests/test_api_logic.py` | Three `unittest` acceptance tests; preserve their exact bytes. |
| `scripts/revenue/test_acceptance.py` | Offline tests of the client and its private journal, route and approval boundaries. |
| `scripts/revenue/PILOT_INTAKE_TEMPLATE.md` | Blank intake for a legitimate customer; no invented contact or acceptance. |
| `scripts/revenue/acceptance_status_template.json` | Blank observation record with every runtime/physical gate marked `NOT_RUN`. |

The source behavior implies two failing discount tests and one passing zero-discount test before the fix. That is an **expected result by inspection**, not a recorded run. Acceptance requires the real worker to discover three tests, report the original two assertion failures with no errors/skips, then report three passing tests on the independent immutable candidate. The normal fixed worker command is `unittest-tests`; do not run the fixture on the project host as an execution fallback.

## 1. Provision prerequisites before creating a timed review

Use the existing Thozha setup and [isolated-worker guide](DEVELOPMENT_WORKER.md). Required execution prerequisites are an actually authenticated supported model runtime, an owner-provisioned isolated Linux worker, pinned SSH host identity, the matching worker profile, and a paired device authorized for this Supervisor. A syntactically valid configuration is not an authentication or connectivity test.

Use an already established paired-device token. The Revenue API refuses a master API key that attempts to impersonate a device. Do not paste tokens, private keys or customer data into a report, shell argument, source file, screenshot or chat. The acceptance client reads a token **file** through `security.private_files`; it does not extract phone credentials, pair a device, refresh authentication or guess a login.

Owner API profile, stored in a private file:

```json
{
  "version": 1,
  "base_url": "https://YOUR_EXISTING_AUTHENTICATED_THOZHA_ORIGIN",
  "device_id": "YOUR_32_CHARACTER_LOWERCASE_DEVICE_ID",
  "bearer_token_file": "/ABS/PRIVATE/device-token.txt",
  "ca_certificate_file": "/ABS/PRIVATE/owner-trusted-ca.pem"
}
```

`ca_certificate_file` is optional when the existing origin validates with the system trust store. When present it is a private PEM CA file and hostname verification remains enabled. No `verify=False`, redirect, ambient proxy or token in a URL is permitted. Only an HTTPS origin is accepted, except explicit HTTP on a literal loopback IP, such as `http://127.0.0.1:8000`, for a local owner test. `http://localhost`, a remote cleartext IP, URL credentials, query strings and base paths are refused.

On POSIX, the profile/token/CA files must be owned only by the current user with private file permissions, in a private directory. On Windows the shared helper requires the protected owner-only DACL and local filesystem boundary; `chmod` is not a Windows substitute. Use the existing `ensure_private_directory` and `write_private_bytes` helpers to create new files. They deliberately refuse overwriting an existing private file. Enter a token locally using a secure input mechanism; this package never requests it in chat.

All examples run from the repository root with the project's configured Python environment. On Linux/macOS, prefix commands as shown. On Windows, use the matching environment's `Scripts\python.exe` and set `PYTHONPATH` to the two source directories with the platform's path separator. No dependency installation or server deployment is part of these commands.

## 2. Copy the disposable fixture; do not execute it locally

Choose a new absolute directory on the eventual execution host. Never point this command at an existing project:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py fixture --destination /ABS/PRIVATE/revenue-fixture
```

This copies only `api_logic.py` and `tests/test_api_logic.py`, creates private files, prints their SHA-256 manifest, and reports `tests_executed:false`. It refuses an existing destination. If the client and host are different machines, transfer these exact authored bytes using an owner-approved mechanism and verify their hashes on the host. The client cannot inspect a remote workspace preset before the start API accepts it.

## 3. Prepare simulated intake and stop at the real approval

The server must already be running and paired. Intake can work with execution prerequisites unavailable; starting work must remain blocked in that case.

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py prepare \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal
```

`--state` names a **private directory**, not a JSON file. It holds bounded numbered, immutable, hash-linked checkpoints. A request's exact route/body digest and deterministic idempotency key are durably appended before that request is sent. Preserve this directory across an uncertain response. Re-run only the same explicit stage with the same journal and inputs; do not delete it to obtain a new request identity. Gaps, changes that break a later checkpoint's link, and incompatible profile/fixture records fail closed. A hash chain alone cannot detect deletion of its tail or an edit to its final unanchored record: private-file access controls protect the journal, and the server's durable idempotency record remains the replay authority. The journal contains no bearer token or private key.

Prepare records a simulated customer at the reserved non-delivery address `acceptance.invalid`, a small Python opportunity, an INR 900 simulated proposal, and a pending proposal review. It records **no live revenue** and sends no customer message. The output includes the customer ID, exact review reference and fixture manifest.

Personally inspect the complete proposal in the Web or Android approval screen: customer and recipient, `test` mode, scope, INR minor units, deadline, acceptance criteria, message, attachments, revision and digest. **Only the real owner decides.** The client has no approval-decision route. A pending, rejected or expired review cannot start a new job. A fresh owner-created review of the identical business payload can be used; a changed payload is refused and needs a deliberately reviewed new run.

The explicit `review` stage also reads the full current proposal review through
the authenticated API and verifies its payload, operation and record binding.
It returns the actual status and expiry; it never creates or decides an approval:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py review \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal
```

Reviews are time limited. Provision worker/authentication before this step; the remaining preset setup should not require fabricating or extending an approval.

## 4. Bind the exact host workspace and request real execution

Create an owner-private preset JSON file with the actual customer ID returned by prepare and the paired device ID. This is **server configuration**, never client/model-supplied source authority:

```json
{
  "acceptance_fixture": {
    "name": "SIMULATED revenue fixture",
    "root": "/ABS/PRIVATE/revenue-fixture",
    "paths": ["api_logic.py", "tests/test_api_logic.py"],
    "owner_device_id": "YOUR_32_CHARACTER_LOWERCASE_DEVICE_ID",
    "customer_id": "CUSTOMER_ID_RETURNED_BY_PREPARE",
    "record_mode": "test"
  }
}
```

Use the managed launcher's explicit configuration opt-ins. Ambient Revenue environment variables are intentionally not inherited by that launcher:

```bash
openjarvis/.venv/bin/python scripts/platform/thozha.py \
  --state-dir /ABS/PRIVATE/thozha-runtime start \
  --worker-config /ABS/PRIVATE/worker-profile.json \
  --workspace-file api_logic.py \
  --workspace-file tests/test_api_logic.py \
  --revenue-workspaces /ABS/PRIVATE/revenue-presets.json
```

Use the owner's existing supported model configuration and normal authenticated
launch flow. These are placeholder operator paths; the actual private runtime
observations are recorded separately in the evidence ledger. Do not start a
second server over an existing instance; use the launcher's normal lifecycle
deliberately. `--upwork-profile` is a separate optional integration opt-in and is
**not needed** for this direct simulated acceptance case.

### Optional authorized research before development

For the research-inclusive run, first record the simulated customer acceptance
without requesting development. The same current exact human proposal approval
is required, and the acceptance is explicitly test data:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py accept \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal \
  --attest-simulated-acceptance
```

The `accept` stage validates the returned job's customer, proposal and complete
simulated acceptance evidence. It creates no development task. Once accepted,
choose the bounded public-source question and repository explicitly:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py request-research \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal \
  --repository https://github.com/python/cpython \
  --question 'Read only Lib/unittest/__init__.py. Explain the roles of TestCase, main and defaultTestLoader for independent verification of three immutable tests. Cite the exact file and pinned commit; do not infer that any customer tests have run.'
```

This is a source/question example, not completed research evidence. It gives
neither child customer files or proposal attachments. The normalized request and
exact retry binding are saved before dispatch. A fresh request after development
has started is refused; an already journaled uncertain request can only be
retried with the same exact inputs. Research remains bounded by the server's
30 total reads, 12 per task and deadline.

Use `inspect` to observe the real research parent and its children. Before
development, the client requires a SEALED packet with the matching canonical
hash, exact job/proposal/source question, pinned source coverage, distinct
completed research and verification children and the parent synthesis. It checks
full result hashes when the supplied summary is not truncated; a truncated
summary is not treated as the full result. The server remains responsible for
the actual persisted matching source receipts and completed synthesis.

### Request development

After real proposal approval, start the configured preset. Without a prior
`accept` stage, this command retains the original combined acceptance/start
behavior. With a prior stage, it reuses only that exact journaled acceptance;
with requested research, it refuses to start until the exact packet is sealed:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py execute \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal \
  --workspace-preset-id acceptance_fixture \
  --attest-simulated-acceptance
```

This records or exactly reuses the clearly labeled simulated acceptance; it does
not assert a real customer's consent. It then invokes the real start API. A
queued/running response is not proof of a completed model turn, test, patch or
delivery. The client compares the returned input revision with the fixture
manifest and, when applicable, the research packet digest. If either differs,
it tells the owner to inspect the queued task before approving a development
plan. It cannot retroactively prevent a request already accepted by the server
and does not claim rollback.

The real development plan still requires its normal exact owner approval. Check the selected source hashes, immutable tests, bounded file/write/test/repair/duration limits and worker isolation. The coding child must reproduce the original failure before writing. The separate verifier must test the exact sealed candidate with read-only source. There is no project-host execution fallback or automatic approval in the client.

## 5. Inspect evidence and prepare a pending delivery review

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py inspect \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal
```

Inspect reads actual runtime health, exact owned records, the current full
proposal review, requested research and parent task, and available artifacts.
Before a delivery exists, the public business projection does not yet expose
the two bound development-child IDs; inspect says so. Use the Supervisor
timeline for ongoing work. After delivery preparation, inspect reads the exact
coder/verifier identities from that server-bound delivery and fetches their
actual task status. It does not infer children from titles or model prose.

Only after the server marks the job independently verified:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py prepare-delivery \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal
```

The server rechecks the actual attempt, original reproduction, distinct completed child roles, exact three-test discovery, immutable acceptance-test manifest, candidate hashes and downloadable artifact bytes. The client additionally compares the returned input/test/candidate manifests with this fixture, including the expected original two failures and successful three-test verifier. The resulting delivery remains **pending owner review**. Approving it records authorization only. This package never submits a delivery, records a provider receipt, accepts a contract, deploys source or withdraws funds.

Download through the existing authenticated UI, inspect the patch and compute the archive hash with the platform's ordinary hashing tool. Compare it with the server's bound attachment digest. Keep real command/worker logs in a private evidence location; do not include credentials or unrelated customer files. An expired, unavailable or mismatched archive is an unresolved gate, even if a past model message said “done.”

## 6. Exercise only test financial records

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/revenue/acceptance.py test-finance \
  --config /ABS/PRIVATE/api-profile.json \
  --state /ABS/PRIVATE/revenue-acceptance-journal
```

This adds one INR 900 **unverified test** payment and one INR 100 **unverified test** fee. Neither represents money received or spent. Neither enters actual revenue/profit, balances, bank credits or the weekly target. Check the test labels and separation in both UIs. Existing real business may change actual totals concurrently, so a difference in global totals is not automatically attributable to this fixture. Real payment confirmation requires independent owner-verified source evidence through the normal exact financial review flow; the client has no confirmation route.

## Physical Vivo acceptance: mobile data and no host LAN access

Use the blank JSON observation template. Every row below is **NOT RUN** until a human records the actual device, app/build, route, time, outcome and evidence. Compilation, an emulator, mocked HTTP, a visible push notification or a screenshot alone cannot establish these end-to-end results.

| Gate | Exact observation to record | Initial state |
| --- | --- | --- |
| Device/build | Actual Vivo model, Android version, installed APK version/hash, owner-approved model/worker configuration identifiers. Do not record secrets. | NOT RUN |
| Remote route | Turn **phone Wi-Fi off**, use mobile data, and make the host's local LAN address unavailable to the phone. Keep the host online through an already authorized remote route. Confirm the active paired Supervisor identity, authenticated reachability and route. A relay-only chat connection does not prove that Revenue's Supervisor API is reachable. | NOT RUN |
| Honest unavailability | With no usable remote Supervisor route, Revenue shows unavailable/stale state and disables unsafe mutation; it does not relabel cached data as current. Do not open a new public port or bypass TLS for this test. | NOT RUN |
| Background notification | Opt into notifications deliberately, grant the OS permission, background the app, create this test proposal review and observe a pointer notification. Tap it and verify the exact still-pending full payload fetched from the correct paired host. Default-off/no-Firebase configurations remain unsupported for push, not “passed.” | NOT RUN |
| Exact owner decision | Review the test-mode payload on the phone and approve once. Observe server authorization-only status. Double tap, reconnect or restart must not create a second decision or imply submission. | NOT RUN |
| Profile change | While a read/decision is in flight, switch to another existing paired profile. Old results must not appear as current or become actionable; return to the original profile and reconcile the exact record. | NOT RUN |
| Execution evidence | Observe the real plan approval, original failing suite, distinct coder/verifier, zero-exit three-test immutable verification and bound artifact. An unconfigured model/worker stays blocked. | NOT RUN |
| Cancellation/restart | On a separate explicitly authorized test attempt, cancel or restart during work. Task/child authority stops durably. Remote cleanup remains pending until confirmed; never treat pending cleanup as successful termination. | NOT RUN |
| Delivery/archive | Observe pending exact delivery review and verify downloaded archive hash. Owner approval remains authorization; no customer send occurs. | NOT RUN |
| Finance | Observe test/unverified entries, unchanged actual accounting from this test, and no withdrawal/bank-credit claim. | NOT RUN |
| Vivo responsiveness | With the device's supported refresh-rate setting, record navigation, scrolling, approval/detail rendering and background/foreground recovery on hardware. Report observed frame/jank measurements if available; do not infer “120 Hz smooth” from build success. | NOT RUN |

If host LAN unavailability also removes the host's only internet connection, that is an offline-host test. Expected behavior is an honest unavailable/pending state, not remote execution. Provisioning a remote network route is a separate explicit owner decision; this package does not perform it.

## Real pilot after acceptance

Complete `PILOT_INTAKE_TEMPLATE.md` with a real authorized customer's input. Keep it private. Only select a small standard-library Python/API logic bug that fits the implemented fixed-test/file/size/budget service. Confirm source rights, confidentiality, exact acceptance tests, scope, INR price, deadline, expenses, employment/contract/tax/marketplace restrictions, actual customer acceptance and delivery channel. Leave every unknown field unresolved. Do not copy the simulated acceptance reference, fixture evidence hash or test ledger entries into a live record.

A real pilot cannot be completed from the supplied repository alone: it needs a legitimate customer, customer-authorized source/tests, owner review, authenticated runtime, isolated-worker acceptance, actual delivery and verified payment evidence. No marketplace connector, autonomous ranking, message submission or real income is assumed.

## Offline client validation

Run only the client test file; do not recursively collect the intentionally failing fixture suite on the project host:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/cloud/offline_backend.py -- openjarvis/.venv/bin/python -m pytest -q \
  scripts/revenue/test_acceptance.py
```

These tests exercise URL/route restrictions, private profile/journal behavior, exact retry binding, refusal without a real-approved response, mismatched source refusal and non-executing fixture copying. HTTP responses are test doubles. Record their result separately from every `NOT RUN` runtime and physical gate above.
