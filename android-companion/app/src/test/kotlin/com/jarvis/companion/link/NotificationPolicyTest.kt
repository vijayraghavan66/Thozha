package com.jarvis.companion.link

import com.jarvis.link.TaskLifecycleState
import com.jarvis.companion.presentation.TaskStates
import com.jarvis.companion.presentation.mergeNotificationTaskSnapshot
import com.jarvis.companion.model.JarvisTask
import org.junit.Assert.*
import org.junit.Test

class NotificationPolicyTest {
    private val fingerprint = "sha256:" + "a".repeat(64)
    private val device = "b".repeat(32)
    private val task = "c".repeat(32)
    private val approval = "d".repeat(32)
    private fun scope(endpoint: String = "https://owner.example:7443", pin: String = fingerprint, id: String = device) =
        NotificationPolicy.profileScope(NotificationPolicy.SUPERVISOR, endpoint, pin, id)!!

    @Test fun scopeBindsEndpointPinnedServerAndDeviceWithoutExposingThem() {
        val original = scope()
        assertEquals(original, scope(endpoint = "https://owner.example:7443/"))
        assertNotEquals(original, scope(endpoint = "https://other.example:7443"))
        assertNotEquals(original, scope(pin = "sha256:" + "e".repeat(64)))
        assertNotEquals(original, scope(id = "f".repeat(32)))
        assertFalse(original.binding.contains("owner"))
        assertEquals(64, original.binding.length)
    }

    @Test fun incompleteAndCredentialBearingEndpointsCannotMakePointers() {
        for (endpoint in listOf("", "file:///tmp/server", "https://user:secret@owner.example", "https://owner.example?token=secret", "https://owner.example#fragment")) {
            assertNull(NotificationPolicy.profileScope(NotificationPolicy.SUPERVISOR, endpoint, fingerprint, device))
        }
        assertNull(NotificationPolicy.profileScope(NotificationPolicy.SUPERVISOR, "https://owner.example", "", device))
    }

    @Test fun coldAndWarmIntentPayloadsSelectExactlyTheSameApproval() {
        val selected = NotificationPolicy.target(scope(), NotificationPolicy.APPROVAL, approval)!!
        val cold = NotificationPolicy.decode(selected.encode())
        val warm = NotificationPolicy.decode(selected.encode())
        assertEquals(selected, cold)
        assertEquals(cold, warm)
        assertTrue(NotificationPolicy.matchesCurrent(selected, scope()))
        assertFalse(NotificationPolicy.matchesCurrent(selected, scope(endpoint = "https://other.example")))
        assertFalse(NotificationPolicy.matchesCurrent(selected, null))
    }

    @Test fun payloadIdentitySeparatesKindIdSourceAndProfile() {
        val selected = NotificationPolicy.target(scope(), NotificationPolicy.APPROVAL, approval)!!
        val anotherId = NotificationPolicy.target(scope(), NotificationPolicy.APPROVAL, "e".repeat(32))!!
        val taskWithSameId = NotificationPolicy.target(scope(), NotificationPolicy.TASK, approval)!!
        val anotherServer = NotificationPolicy.target(scope(endpoint = "https://other.example"), NotificationPolicy.APPROVAL, approval)!!
        val link = NotificationPolicy.profileScope(NotificationPolicy.LINK, "https://owner.example:7443", fingerprint, device)!!
        val linkApproval = NotificationPolicy.target(link, NotificationPolicy.APPROVAL, approval)!!
        assertEquals(5, setOf(selected.identity(), anotherId.identity(), taskWithSameId.identity(), anotherServer.identity(), linkApproval.identity()).size)
    }

    @Test fun malformedLegacyAndExecutablePointersAreRejected() {
        val valid = NotificationPolicy.target(scope(), NotificationPolicy.APPROVAL, approval)!!.encode()
        for (value in listOf(null, approval, valid.replaceFirst("2|", "1|"), "$valid|extra", valid.replace("|approval|", "|approve|"), valid.replace(approval, "../task"), "x".repeat(513))) {
            assertNull(NotificationPolicy.decode(value))
        }
        val phone = NotificationPolicy.phoneScope("00000000-0000-0000-0000-000000000000")!!
        assertNull(NotificationPolicy.target(phone, NotificationPolicy.APPROVAL, approval))
    }

    @Test fun taskRouteMustMatchTheExactTaskAndOptionalRequest() {
        val request = "request-0000000000000001"
        val target = NotificationPolicy.target(scope(), NotificationPolicy.TASK, task, request)!!
        assertTrue(NotificationPolicy.matchesTask(target, task, request))
        assertFalse(NotificationPolicy.matchesTask(target, task, "request-0000000000000002"))
        assertFalse(NotificationPolicy.matchesTask(target, "e".repeat(32), request))
        assertNull(NotificationPolicy.target(scope(), NotificationPolicy.TASK, "short"))
    }

    @Test fun onlyAuthoritativelyPendingUnexpiredApprovalsCanNotify() {
        val now = 1_700_000_000_000L
        assertTrue(NotificationPolicy.pendingApproval("PENDING", "2023-11-14T22:13:21Z", now))
        assertFalse(NotificationPolicy.pendingApproval("PENDING", "2023-11-14T22:13:20Z", now))
        assertFalse(NotificationPolicy.pendingApproval("PENDING", "not-a-time", now))
        for (status in listOf("APPROVED", "REJECTED", "EXPIRED", "CANCELLED", "UNKNOWN", "pending")) {
            assertFalse(NotificationPolicy.pendingApproval(status, "2023-11-14T22:13:21Z", now))
        }
    }

    @Test fun cloudPushRequiresEveryIndependentPermissionAndOptInGate() {
        assertTrue(PushRegistrationPolicy.enabled(true, true, true, false))
        assertFalse(PushRegistrationPolicy.enabled(false, true, true, false))
        assertFalse(PushRegistrationPolicy.enabled(true, false, true, false))
        assertFalse(PushRegistrationPolicy.enabled(true, true, false, false))
        assertFalse(PushRegistrationPolicy.enabled(true, true, true, true))
    }

    @Test fun registrationMarkersAreScopedAndRawTokensAreNotStored() {
        val token = "fixture-token-123"
        val current = PushRegistrationTicket(scope(), 3)
        val marker = PushRegistrationPolicy.marker(current, token)!!
        assertEquals(marker, PushRegistrationPolicy.marker(current, token))
        assertFalse(marker.contains(token))
        assertNotEquals(marker, PushRegistrationPolicy.marker(current.copy(scope = scope(endpoint = "https://other.example")), token))
        assertNotEquals(marker, PushRegistrationPolicy.marker(current.copy(scope = scope(id = "f".repeat(32))), token))
        assertNotEquals(marker, PushRegistrationPolicy.marker(current, "rotated-token"))
        assertNull(PushRegistrationPolicy.marker(current, "bad\ntoken"))
        assertNull(PushRegistrationPolicy.marker(current, "x".repeat(4097)))
    }

    @Test fun staleRegistrationCompletionCannotMarkAnotherProfileOrNewConsent() {
        val started = PushRegistrationTicket(scope(), 7)
        assertTrue(PushRegistrationPolicy.acceptsCompletion(started, started))
        assertFalse(PushRegistrationPolicy.acceptsCompletion(started, null))
        assertFalse(PushRegistrationPolicy.acceptsCompletion(started, started.copy(consentVersion = 8)))
        assertFalse(PushRegistrationPolicy.acceptsCompletion(started, started.copy(scope = scope(endpoint = "https://other.example"))))
    }

    @Test fun supervisorAndRelayRegistrationAreIndependent() {
        val server = PushRegistrationTicket(scope(), 1)
        val relayScope = NotificationPolicy.profileScope(NotificationPolicy.LINK, "https://relay.example", "pinned-root-and-tenant", device)!!
        val relay = PushRegistrationTicket(relayScope, 1)
        assertNotEquals(PushRegistrationPolicy.marker(server, "same-token"), PushRegistrationPolicy.marker(relay, "same-token"))
        assertFalse(PushRegistrationPolicy.acceptsCompletion(server, relay))
    }

    @Test fun lateTokenFetchAndOldRegistrationCannotReplaceARotation() {
        val fence = PushTokenFence()
        val fetchStarted = fence.capture()
        val old = fence.observe("old-token", fetchStarted)!!
        assertTrue(fence.isCurrent(old))
        val anotherFetchStarted = fence.capture()
        val rotated = fence.observe("new-token")!!
        assertFalse(fence.isCurrent(old))
        assertTrue(fence.isCurrent(rotated))
        assertNull(fence.observe("old-token", anotherFetchStarted))
        assertEquals(rotated, fence.observe("new-token", fence.capture()))
    }

    @Test fun rejectedExpiredAndIndeterminateHistoryNeverBecomeExecutionFailure() {
        for (state in listOf("REJECTED", "EXPIRED", "INDETERMINATE", "NEEDS_REVIEW", "CANCELLED")) {
            assertEquals(state, TaskLifecycleState.normalize(state.lowercase()))
            assertTrue(state in TaskLifecycleState.terminal)
        }
        assertEquals("FAILED", TaskLifecycleState.normalize("FAILED"))
        assertEquals("UNKNOWN", TaskLifecycleState.normalize("new-future-state"))
        val event = mapOf<String, Any>("task_id" to task, "status" to TaskLifecycleState.normalize("REJECTED"), "event_id" to "decision-1")
        assertEquals("REJECTED", TaskNotificationPolicy.notificationBatch(listOf(event), emptySet(), true).eventsToNotify.single().state)
        assertEquals("Expired", TaskStates.statusLabel("EXPIRED"))
        assertEquals("Outcome unconfirmed", TaskStates.statusLabel("INDETERMINATE"))
    }

    @Test fun latestActualStateWinsBeforeNotificationEligibilityIsChecked() {
        val running = mapOf<String, Any>("task_id" to task, "state" to "RUNNING", "event_seq" to 1L)
        for (state in listOf("EXPIRED", "INDETERMINATE", "NEEDS_REVIEW", "WAITING_APPROVAL", "UNKNOWN")) {
            val latest = mapOf<String, Any>("task_id" to task, "state" to state, "event_seq" to 2L)
            val batch = TaskNotificationPolicy.notificationBatch(listOf(running, latest), emptySet(), true)
            assertFalse("$state must not leave a stale in-progress alert", batch.eventsToNotify.any { it.state == "RUNNING" })
            assertTrue(TaskNotificationPolicy.notificationBatch(listOf(running, latest), batch.seenKeys, true).eventsToNotify.isEmpty())
        }
    }

    @Test fun exactTaskLookupCannotFreezeNewerListOrStreamProgress() {
        val fetched = JarvisTask(task, "Requested task", "RUNNING", updatedAt = "2023-11-14T22:13:20Z")
        val newer = mapOf<String, Any?>("task_id" to task, "message_id" to "request-000000000001", "state" to "COMPLETED", "updated_at_unix_ms" to 1_700_000_001_000L)
        assertEquals("COMPLETED", mergeNotificationTaskSnapshot(listOf(newer), fetched).single()["state"])
        val older = newer + mapOf("state" to "RUNNING", "updated_at_unix_ms" to 1_699_999_999_000L)
        val completed = fetched.copy(state = "COMPLETED")
        assertEquals("COMPLETED", mergeNotificationTaskSnapshot(listOf(older), completed).single()["state"])
        val outsideHistory = mergeNotificationTaskSnapshot(emptyList(), fetched).single()
        assertEquals(task, outsideHistory["task_id"])
        assertEquals("mac_snapshot", outsideHistory["transport"])
        assertEquals("RUNNING", outsideHistory["state"])
    }
}
