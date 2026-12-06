# Revenue Mode on Android

The **Revenue** destination is separate from Home, Chat, Tasks and Devices. It reads
the selected paired host's authenticated `/v1/jarvis/revenue` API. An empty or
disconnected host produces an empty/unavailable state; the app has no sample
customers, invented job completion, or simulated earnings in its normal UI.

## Review and control

The overview shows actual weekly/monthly income, expenses and profit before tax,
the weekly target, pending customer payments, owner-recorded bank credits, the
latest evidenced available balance, and a separate forecast. Test records have
their own filter and an explicit TEST label. An absent balance says **Not
reported**. Financial records are labeled owner-verified or unverified; the app
does not present them as independently fetched bank/provider balances.

Opportunities, proposals, customers, jobs, deliveries, financial entries, deadlines,
health, policy acknowledgments and activity come from the host. Opening a record
fetches its exact ID, including records outside the bounded dashboard window.
The app retains the requested ID on reconnect or error instead of substituting
another recent record.

Proposal and delivery review uses the existing Supervisor approval screen and
popup. Both show the full immutable business payload: customer/recipient, scope,
deliverables, price in integer INR minor units, costs and expense limits,
deadline, milestones, assumptions, exclusions, acceptance criteria, exact
outgoing text, attachments and hashes, limitations, and the independent
verification receipt where applicable. Additional bound fields remain visible.
The parser verifies both the complete payload SHA-256 and the existing Supervisor
operation digest; a missing, truncated or changed review disables decisions.

**Approve once** and **Reject** use the existing exact task/digest decision API.
Business approval records authorization only; it does not submit a proposal,
deliver files, accept a contract, incur a charge or move money. **Request changes**
submits the displayed revision/digest and the owner's reason, invalidating the old
review. **Cancel this job** requests cancellation of that job's bound Supervisor
task. The UI waits for host state and does not claim cleanup after an uncertain
response.

All new requests and callbacks retain the original endpoint, device, pinned
server and profile generation. A profile switch discards stale results. The
displayed approval is compared with the exact current Supervisor record before
any queued decision. Decision history and pending goal-approval resolution queues
are scoped to their pairing; old unbound records are retained locally but are not
reassigned to whichever server is selected next.

## Optional business alerts

**Enable business alerts** is an explicit, default-off option in the Revenue
overview. Android notification permission is requested only from that action.
Business checks pause in local-only mode and never enable Firebase, Telegram,
VPN, or another transport. Existing notification/transport choices remain in
control.

An authenticated first snapshot establishes a baseline without a historical
notification burst. Subsequent opportunities, job/delivery changes and confirmed
customer-payment/bank-credit records can alert. The seen receipt is committed
before posting, with a bounded burst of eight and bounded retained keys. Alerts
contain an opaque record/profile pointer and generic text, without customer text,
scope or amounts. Cold and warm taps use the existing immutable notification
intent route; they fetch the exact original record and never send a decision.

Background checks share the existing JobScheduler job. Android decides when it
can run; a 15-minute requested interval is not an instant-delivery guarantee.
Foreground Revenue state refreshes while the screen is open. Existing optional
FCM approval handling is unchanged, and builds without genuine Firebase
configuration keep `FCM_CONFIGURED=false`.

Platform references: [Android notification runtime permission](https://developer.android.com/develop/ui/compose/notifications/notification-permission)
and [JobInfo periodic scheduling](https://developer.android.com/reference/android/app/job/JobInfo.Builder#setPeriodic(long)).

## Validation and remaining physical acceptance

The pure JVM tests consume the real backend-generated
[`revenue-review-protocol.json`](../docs/evidence/revenue-review-protocol.json).
That file is explicitly a disposable protocol fixture: its pending approval was
never decided and no work was executed. Its Tamil text, exact trailing newlines
and fixed Python digests are checked by the native Kotlin implementation. Tests
also cover changed recipients/prices/revisions/hashes, Unicode ordering, integer
money, unknown balances, live/test separation, scoped history, bounded alerts,
stale displayed approval records, and authorization-versus-execution presentation.

Run from the repository root:

```sh
bash android-companion/gradlew -p scripts/cloud/android-contracts check
bash android-companion/gradlew -p android-companion \
  :app:assembleDebug :app:testDebugUnitTest :app:lintDebug \
  :app:compileDebugAndroidTestKotlin
```

The genuine TDLib/JNI packaging guard stays enabled; see
[`ANDROID_TDLIB_BUILD.md`](../docs/ANDROID_TDLIB_BUILD.md). Exact cloud results are
recorded separately in the Revenue Android evidence file. Compiling Android test
sources does not run them on a device.

Vivo mobile-data review remains a physical acceptance gate. It requires an
owner-approved private connectivity path reachable when the host LAN is
unavailable, without bypassing device-management restrictions. A Telegram chat
connection alone is not this business HTTP API. On the real phone, verify cold
and warm notification taps, original-profile selection, complete exact review,
expiry/revision refusal, an actual owner approval/rejection/change request,
reconnect after an uncertain response, and authoritative job cancellation.
The cloud build and disposable protocol fixtures do not establish that result.
