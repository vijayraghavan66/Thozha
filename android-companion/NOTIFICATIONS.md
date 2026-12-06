# Android notifications and exact task review

The companion posts notifications as pointers to authenticated, persisted records. A notification tap opens the matching approval or task in the current Compose app; it does not approve, reject, cancel, enroll a device, or select a different server profile.

## Opt-in and permissions

**Cloud approval alerts** is an explicit, default-off setting. It appears only when the app was built with a real `app/google-services.json`. Enabling it requests Android's notification permission where required, then allows registration only while that permission is granted and AI mode is not **Local only**. The Firebase service and automatic initialization remain disabled without genuine configuration. Analytics collection is disabled.

Task milestone notifications retain their separate preference, baseline suppression, deduplication, and running-update throttle. Enabling cloud alerts does not change Telegram mode, enroll a Link peer, or alter local model settings. Selecting Local only pauses cloud push; enabling Telegram does not grant push consent.

FCM messages carry an opaque approval ID or a Link wake-up. Approval details are fetched over the already paired authenticated connection. An approval notification requires an exact response ID, authoritative `PENDING` status, and a valid future expiry. Expired, approved, rejected, consumed, malformed, or wrong-profile responses do not produce actionable approval notifications.

## Registration and asynchronous work

Registration markers are separate for the supervisor and Link relay and bind the token hash to the endpoint, pinned server identity, and device. Raw tokens are not stored in these markers. A successful registration for one destination cannot suppress the other destination's registration.

Each asynchronous token lookup and registration captures its consent generation and current profile identity. Completion checks those values again; a late callback cannot mark a different profile registered. A token epoch also prevents an older token lookup from replacing a rotated token. Explicit opt-out disables automatic initialization, clears local markers, and attempts remote unregister/token deletion without blocking the UI. Local consent and permission checks continue to reject incoming pushes even if a remote unregister is temporarily unavailable.

## Exact navigation and history

Content intents use an explicit activity, immutable pending intent, and a versioned pointer with its own URI identity. The pointer includes source, profile binding, record kind, and exact record ID. Extras alone do not identify an Android pending intent, so different tasks and profiles use distinct URI identities.

Cold launch, `onNewIntent`, and activity restoration follow the same route. The requested record remains selected if a refresh is slow or the record has expired. A mismatched current profile or an old unbound intent produces a visible blocked message; the app does not substitute the first pending approval. The user can dismiss that context explicitly.

For the direct supervisor, an exact bounded GET can retrieve an older task or approval outside the normal list window. Responses remain bound to the captured profile and requested ID. A task snapshot fills a missing record without hiding a later authenticated list or stream update; **Check status** remains available while viewing the requested task.

Link approvals and tasks retain the identity under which they were authenticated. Re-enrollment creates a new notification identity; old history is not relabeled as the new host. An in-flight poll from a previous identity is rejected before persistence or acknowledgement. Task notification lookup uses the durable task registry, so eviction from the small recent-event cache does not lose the requested task's identity. Older Link approval history without a recorded origin is not promoted into a newly enrolled host's approval authority.

## Task milestones

Supervisor task notifications follow a successful history write. Link notifications follow authenticated event persistence and verify the captured Link identity. Phone notifications use phone-origin records. Sources are not mixed when selecting a notification target.

The reducer first finds the newest actual state for each task, then decides whether that state should notify. It cannot report an earlier `RUNNING` event after a later terminal event. Initial history seeds the deduplication baseline without a historical alert burst; subsequent alerts retain the existing bounded burst and running-update throttle.

`REJECTED`, `EXPIRED`, `INDETERMINATE`, and `NEEDS_REVIEW` remain distinct in persisted history. Expiry is displayed as **Expired** and an unconfirmed result as **Outcome unconfirmed**. The notification path does not create successful results or widen the existing cancel and approval controls. Those controls still require the supervisor's current ownership, digest, expiry, and single-use checks.

## Repeatable checks

From the repository root, the standalone gate compiles the actual notification policies, task presentation, and Link runtime sources, then executes JUnit and the existing protocol/assertion harnesses:

```sh
bash android-companion/gradlew --no-daemon -p scripts/cloud/android-contracts check
```

For an app build, provision genuine native inputs using [the pinned TDLib recipe](../docs/ANDROID_TDLIB_BUILD.md). The `preBuild` guard remains active: a missing `libtdjni.so` blocks packaging.

```sh
cd android-companion
bash gradlew --no-daemon :app:assembleDebug :app:testDebugUnitTest :app:lintDebug \
  :app:verifyTaskNotifications :app:verifyLinkProtocol
```

The optional adapter can be source-compiled against the real Firebase SDK without inventing a Firebase project:

```sh
bash gradlew --no-daemon :app:compileDebugKotlin -PthozhaValidateFcmSources=true
```

This property includes the real adapter/dependencies only for compilation. With no `google-services.json`, `BuildConfig.FCM_CONFIGURED` and the manifest service remain false. It is not proof of FCM registration or message delivery. The separate `NotificationIntentTest` instrumentation fixture verifies actual Android intent identity and malformed-pointer refusal; it requires an Android test runner and is not executed by the SDK-free gate.

## Recorded cloud validation

The 2026-12-05 Linux run used the genuine pinned ARM64 JNI library and official Android SDK 37.0. AGP 9.1.1 selected Build Tools 36.0.0. Results and the APK's public identity are recorded in [cloud-android-app-build.json](../docs/evidence/cloud-android-app-build.json).

| Check | Observed result |
| --- | --- |
| SDK-free production Kotlin gate | 25 JUnit cases passed, plus development, task-notification, server-profile, and full Link protocol assertion harnesses |
| Normal Android app gate | Debug APK assembled; 60 app JUnit cases and all seven selected executable harnesses passed |
| Lint | No errors; 111 warnings and five hints remain visible in the report |
| Android intent fixture | Instrumentation source compiled; no device or emulator test was run |
| Optional Firebase adapter | Source compiled against Firebase Messaging 26.0.2 without project configuration; runtime push stayed disabled |
| Artifact verification | Valid debug signature; ARM64 JNI matches the verified native bytes; SDK `zipalign` 16 KiB ZIP-entry check passed |

The 25 standalone JUnit cases overlap the 60 app cases; these are separate execution gates, not 85 distinct tests. The normal APK's hash remained unchanged after the optional adapter compile. Its packaged DEX contains `FCM_CONFIGURED=false`, and its messaging service is disabled. The resolved Firebase SDK reports deprecation warnings for the preserved token APIs; this run established compilation, not live push delivery. The APK uses a cloud-generated debug signer, whose public fingerprint is recorded for comparison before any installation.

## Device acceptance still required

Cloud compilation and deterministic protocol fixtures do not exercise a physical device's permission UI, activity lifecycle, background scheduling, notification manager, Google Play services, or live FCM delivery. Use disposable paired profiles and real owner-provided Firebase configuration for these checks:

- Deny and grant notification permission; toggle explicit cloud consent and Local only mode; verify Telegram remains independently configured.
- Receive a valid pending approval, then repeat after expiry/rejection/consumption and after profile switching; only the currently bound pending record may be reviewed.
- Tap different approval/task notifications on cold launch, a warm activity, and after rotation; ensure the exact target persists and no unrelated approval opens.
- Observe authenticated `RUNNING` to completion/rejection/expiry/unconfirmed history, then reconnect after recent-event eviction; the terminal state and original task remain reviewable.
- Opt out during token lookup/registration, rotate the token, and switch paired profiles; stale callbacks must not create a registration marker for the new context.
- Review and reject a disposable exact approval, and cancel a disposable cancellable task through the existing explicit UI. Tapping a notification alone must not decide or cancel anything.

## Platform references

- [Firebase Android client setup and opt-in initialization](https://firebase.google.com/docs/cloud-messaging/android/get-started)
- [Android notification navigation](https://developer.android.com/develop/ui/views/notifications/navigation)
- [Android PendingIntent identity, mutability, and update behavior](https://developer.android.com/reference/android/app/PendingIntent)
- [Android notification runtime permission](https://developer.android.com/develop/ui/views/notifications/notification-permission)
