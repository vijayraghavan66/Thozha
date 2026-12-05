package com.jarvis.companion.revenue

import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.link.NotificationScope
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test

class RevenueNotificationTest {
    private fun scope(host: String = "https://owner.invalid", device: String = RevenueTestData.device) = NotificationPolicy.profileScope(NotificationPolicy.SUPERVISOR, host, "sha256:" + "a".repeat(64), device)!!
    private fun snapshot(vararg entities: Pair<RevenueKind, org.json.JSONObject>): RevenueDashboard {
        val raw = RevenueTestData.dashboard()
        entities.forEach { (kind, entity) -> raw.getJSONArray(if (kind == RevenueKind.DELIVERY) "deliverables" else kind.resource).put(entity) }
        return RevenueContract.dashboard(raw, RevenueTestData.device)
    }

    @Test fun revenuePointersSelectExactOpaqueRecordsOnlyOnTheOriginalSupervisorProfile() {
        for (kind in NotificationPolicy.revenueKinds) {
            val target = NotificationPolicy.target(scope(), kind, "b".repeat(32))!!
            assertEquals(target, NotificationPolicy.decode(target.encode()))
            assertNotNull(RevenueNotificationPolicy.kind(target))
            assertFalse(NotificationPolicy.matchesCurrent(target, scope("https://another.invalid")))
            assertFalse(NotificationPolicy.matchesCurrent(target, scope(device = "c".repeat(32))))
            assertNull(NotificationPolicy.target(NotificationScope(NotificationPolicy.LINK, scope().binding), kind, target.id))
            assertNull(RevenueNotificationPolicy.kind(target.copy(scope = NotificationScope(NotificationPolicy.LINK, scope().binding))))
            assertNull(NotificationPolicy.target(scope(), kind, target.id, "a".repeat(32)))
        }
    }

    @Test fun initialSnapshotIsAPersistedBaselineAndDoesNotNotifyHistoricalJobs() {
        val initial = snapshot(RevenueKind.JOB to RevenueTestData.entity("job"))
        val batch = RevenueNotificationPolicy.batch(initial, emptySet(), false)
        assertTrue(batch.alerts.isEmpty())
        assertEquals(1, batch.seen.size)
        assertTrue(RevenueNotificationPolicy.batch(initial, batch.seen, true).alerts.isEmpty())
    }

    @Test fun newRecordsAndChangedJobsAlertOnceWithoutCustomerTextOrMoney() {
        val initial = snapshot(RevenueKind.JOB to RevenueTestData.entity("job"))
        val baseline = RevenueNotificationPolicy.batch(initial, emptySet(), false)
        val changed = snapshot(RevenueKind.JOB to RevenueTestData.entity("job", status = "verified", version = "2026-12-05T00:01:00Z"))
        val batch = RevenueNotificationPolicy.batch(changed, baseline.seen, true)
        val alert = batch.alerts.single()
        assertEquals("revenue:job", alert.targetKind)
        assertTrue(alert.title.startsWith("Test · "))
        assertFalse((alert.title + alert.message).contains("Private fixture"))
        assertFalse((alert.title + alert.message).contains("900"))
        assertTrue(RevenueNotificationPolicy.batch(changed, batch.seen, true).alerts.isEmpty())
    }

    @Test fun onlyConfirmedPaymentOrBankCreditRecordsArePaymentAlerts() {
        for (kind in listOf("customer_payment", "bank_credit", "platform_fee", "available_funds", "withdrawal")) {
            for (status in listOf("unverified", "confirmed")) {
                val record = RevenueTestData.entity(kind, status = status)
                val batch = RevenueNotificationPolicy.batch(snapshot(RevenueKind.PAYMENT to record), emptySet(), true)
                assertEquals(status == "confirmed" && kind in setOf("customer_payment", "bank_credit"), batch.alerts.isNotEmpty())
            }
        }
    }

    @Test fun simultaneousUpdatesAreBoundedAndSuppressedOverflowIsNotReplayedOnNextPoll() {
        val raw = RevenueTestData.dashboard()
        repeat(30) { raw.getJSONArray("jobs").put(RevenueTestData.entity("job", id = it.toString(16).padStart(32, '0'))) }
        val snapshot = RevenueContract.dashboard(raw, RevenueTestData.device)
        val batch = RevenueNotificationPolicy.batch(snapshot, (1..1100).map { it.toString() }.toSet(), true)
        assertEquals(8, batch.alerts.size)
        assertTrue(batch.seen.size <= 1000)
        assertTrue(RevenueNotificationPolicy.batch(snapshot, batch.seen, true).alerts.isEmpty())
    }

    @Test fun liveAndTestRecordTransitionsHaveDistinctNotificationIdentity() {
        val live = snapshot(RevenueKind.JOB to RevenueTestData.entity("job", mode = "live"))
        val test = snapshot(RevenueKind.JOB to RevenueTestData.entity("job", mode = "test"))
        val first = RevenueNotificationPolicy.batch(live, emptySet(), true)
        assertFalse(first.alerts.single().title.startsWith("Test"))
        assertTrue(RevenueNotificationPolicy.batch(test, first.seen, true).alerts.single().title.startsWith("Test"))
    }

    @Test fun approvalHistorySeparatesServerDeviceAndLinkIdentityAndNeverCreatesAnUnboundKey() {
        assertNull(ApprovalHistoryBinding.key(null, null))
        val server = scope()
        val link = NotificationPolicy.profileScope(NotificationPolicy.LINK, "https://relay.invalid", "pinned-link-a", "link-device")!!
        val keys = setOf(
            ApprovalHistoryBinding.key(server, null), ApprovalHistoryBinding.key(server, link),
            ApprovalHistoryBinding.key(scope("https://other.invalid"), link),
            ApprovalHistoryBinding.key(scope(device = "b".repeat(32)), link),
            ApprovalHistoryBinding.key(server, link.copy(binding = "f".repeat(64))),
        )
        assertEquals(5, keys.size)
        assertTrue(keys.all { it!!.startsWith("records.v2.") && !it.contains("owner") })
    }

    @Test fun historyScopeCannotBeAccidentallyRelabeledAsAnotherTransport() {
        assertTrue(runCatching { ApprovalHistoryBinding.key(NotificationScope(NotificationPolicy.LINK, scope().binding), null) }.isFailure)
        assertTrue(runCatching { ApprovalHistoryBinding.key(null, scope()) }.isFailure)
    }
}
