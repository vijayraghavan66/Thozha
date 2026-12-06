package com.jarvis.companion.revenue

import com.jarvis.companion.model.Approval
import com.jarvis.link.ApprovalReview
import java.io.File
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class RevenueContractTest {
    private fun golden(): JSONObject = JSONObject(File(requireNotNull(System.getProperty("thozha.revenue.fixture"))).readText())
    private fun approval(item: JSONObject) = Approval(
        item.getString("id"), item.getString("task_id"), item.getString("operation"), item.getString("target_resource"),
        item.getString("reason"), item.getString("risk"), item.getString("operation_digest"), item.getString("created_at"), item.getString("expires_at"),
    )
    private fun fails(block: () -> Unit) { assertTrue("Malformed or stale business data must be refused", runCatching(block).isFailure) }
    private fun copy(item: JSONObject) = JSONObject(item.toString())
    private fun details(): JSONObject = golden().getJSONObject("approval").getJSONObject("revenue_details")

    /** This fixture was emitted by the real Python RevenueStore in a disposable DB; it authorizes no action. */
    @Test fun backendGoldenBindsCompleteUnicodeOutgoingTextAndBothDigests() {
        val fixture = golden()
        assertEquals("protocol_test_fixture_only", fixture.getString("classification"))
        assertFalse(fixture.getBoolean("approval_decided"))
        assertFalse(fixture.getBoolean("execution_performed"))
        val envelope = fixture.getJSONObject("approval")
        val result = RevenueContract.approval(envelope.getJSONObject("revenue_details"), approval(envelope))!!
        assertEquals("test", result.recordMode)
        assertEquals("6e2a2f7eab654a45aa886400a216572d25876467ed70b754b95fea6345666dc3", result.payloadDigest)
        assertEquals("80d7fca879db4e9235d988a26256f21c57f5e350221086c2a4c89c7760b3f6de", result.operationDigest)
        val outgoing = result.review().getString("outgoing_message")
        assertEquals(2040, outgoing.length)
        assertTrue(outgoing.startsWith("வணக்கம்."))
        assertTrue(outgoing.endsWith("\n"))
        assertEquals(outgoing, RevenuePresentation.fields(result.review()).single { it.label == "Exact outgoing message" }.value)
        assertEquals(envelope.getJSONObject("revenue_details").getString("canonical_review_json"), RevenueContract.canonical(result.review()))
    }

    @Test fun pythonCanonicalJsonPreservesCodePointOrderingEscapesAndIntegersBeyondDoublePrecision() {
        val value = JSONObject().put("\uE000", 1).put("😀", 2).put("தமிழ்", "line\n\t\b\u000C\r\"\\\u0001😀")
            .put("a", JSONArray().put(true).put(JSONObject.NULL).put(-2).put(9007199254740993L))
        assertEquals("9772daf8b30e895cec32bbebcb05e5baa7133f23fcc2bf2e0b1e9067b9aabec8", RevenueContract.sha256(RevenueContract.canonical(value)))
    }

    @Test fun changingAnyExactSupervisorIdentityRefusesTheGoldenReview() {
        val raw = golden().getJSONObject("approval"); val original = approval(raw); val data = raw.getJSONObject("revenue_details")
        for (changed in listOf(
            original.copy(id = "0".repeat(32)), original.copy(taskId = "0".repeat(32)),
            original.copy(operationDigest = "0".repeat(64)), original.copy(targetResource = "another-recipient.invalid"),
            original.copy(operation = "revenue:delivery"),
        )) fails { RevenueContract.approval(copy(data), changed) }
    }

    @Test fun staleBusinessRevisionModeAndRecordCannotReuseTheSameApproval() {
        val raw = golden().getJSONObject("approval"); val original = approval(raw)
        for ((key, value) in listOf("entity_id" to "0".repeat(32), "revision" to 2, "record_mode" to "live", "payload_digest" to "0".repeat(64))) {
            fails { RevenueContract.approval(copy(raw.getJSONObject("revenue_details")).put(key, value), original) }
        }
    }

    @Test fun changedScopePriceMessageFilesAndWhitespaceCannotReuseReviewDigest() {
        val raw = golden().getJSONObject("approval"); val original = approval(raw)
        for ((key, value) in listOf(
            "scope" to "A different job", "amount_minor" to 1, "outgoing_message" to "Different message",
            "attachments" to JSONArray().put(JSONObject().put("filename", "patch.zip").put("sha256", "a".repeat(64))),
            "deadline_at" to "2027-01-01T00:00:00Z",
        )) {
            val changed = copy(raw.getJSONObject("revenue_details"))
            changed.getJSONObject("review").put(key, value)
            fails { RevenueContract.approval(changed, original) }
        }
        val trimmed = copy(raw.getJSONObject("revenue_details"))
        trimmed.getJSONObject("review").put("outgoing_message", trimmed.getJSONObject("review").getString("outgoing_message").trim())
        fails { RevenueContract.approval(trimmed, original) }
    }

    @Test fun redactedSummariesCannotReplaceTheCompleteBusinessPayload() {
        val raw = golden().getJSONObject("approval")
        fails { RevenueContract.approval(null, approval(raw)) }
        val missing = copy(raw.getJSONObject("revenue_details")); missing.remove("review")
        fails { RevenueContract.approval(missing, approval(raw)) }
        val incomplete = copy(raw.getJSONObject("revenue_details")); incomplete.getJSONObject("review").remove("outgoing_message")
        fails { RevenueContract.approval(incomplete, approval(raw)) }
    }

    @Test fun digestBoundCompleteReviewRemainsImmutableAfterCallerInspectsIt() {
        val raw = golden().getJSONObject("approval")
        val result = RevenueContract.approval(raw.getJSONObject("revenue_details"), approval(raw))!!
        result.review().put("amount_minor", 1)
        raw.getJSONObject("revenue_details").getJSONObject("review").put("amount_minor", 2)
        assertEquals(90000, result.review().getInt("amount_minor"))
        assertEquals(result.payloadDigest, RevenueContract.sha256(RevenueContract.canonical(result.review())))
    }

    @Test fun ordinaryNonBusinessApprovalRemainsUnaffected() {
        val original = approval(golden().getJSONObject("approval")).copy(operation = "filesystem:read")
        assertNull(RevenueContract.approval(null, original))
    }

    @Test fun sameApprovalIdDoesNotAuthorizeAChangedDisplayedReview() {
        val a = ApprovalReview("a".repeat(32), "b".repeat(32), "revenue:proposal", "customer.invalid", "c".repeat(64), 2000, "summary")
        assertTrue(RevenueContract.displayedReviewMatches(a, a.copy(redactedSummary = "Changed unbound display summary")))
        for (changed in listOf(a.copy(taskId = "d".repeat(32)), a.copy(operation = "revenue:delivery"), a.copy(target = "other.invalid"), a.copy(canonicalArgumentsDigest = "e".repeat(64)), a.copy(expiresAtUnixMs = 3000))) {
            assertFalse(RevenueContract.displayedReviewMatches(a, changed))
        }
    }

    @Test fun staleReviewCannotBePairedWithANewerSupervisorRecordByIdAlone() {
        val original = approval(golden().getJSONObject("approval"))
        val review = ApprovalReview(original.id, original.taskId, original.operation, original.targetResource,
            original.operationDigest, java.time.OffsetDateTime.parse(original.expiresAt).toInstant().toEpochMilli(), "summary")
        assertTrue(RevenueContract.supervisorReviewMatches(original, review))
        for (changed in listOf(original.copy(operationDigest = "f".repeat(64)), original.copy(targetResource = "different.invalid"),
            original.copy(taskId = "e".repeat(32)), original.copy(expiresAt = "2026-12-08T00:00:00Z"))) {
            assertFalse(RevenueContract.supervisorReviewMatches(changed, review))
        }
    }

    @Test fun floatsExcessiveNestingAndBrokenUnicodeHaveNoAmbiguousCanonicalForm() {
        for (bad in listOf(1.0, 1.5, Float.NaN, "\uD800", "\uDC00")) fails { RevenueContract.canonical(bad) }
        var nested: Any = "leaf"
        repeat(18) { nested = JSONArray().put(nested) }
        fails { RevenueContract.canonical(nested) }
        fails { RevenueContract.canonical(JSONArray((0..1000).toList())) }
    }

    @Test fun moneyIsExactAndAvailableFundsAreNeverInventedFromMissingEvidence() {
        assertEquals("₹900.01", RevenueContract.money(90001))
        assertEquals("₹-0.01", RevenueContract.money(-1))
        val metrics = RevenueTestData.dashboard().getJSONObject("metrics")
        assertEquals("Not reported", RevenuePresentation.actualMetrics(metrics).last().value)
        metrics.put("available_funds_minor", 0)
        assertEquals("₹0.00", RevenuePresentation.actualMetrics(metrics).last().value)
    }

    @Test fun requestedChangesUseTheServersBoundAndPreserveTheOwnersText() {
        assertEquals(" Scope change\n", RevenueContract.changeReason(" Scope change\n"))
        assertEquals(1000, RevenueContract.changeReason("x".repeat(1000)).length)
        fails { RevenueContract.changeReason("x".repeat(1001)) }
        fails { RevenueContract.changeReason(" \n ") }
    }

    @Test fun beginningANewProfileRequestCannotRelabelThePreviousStoredProjection() {
        val stored = RevenueProfileValue(7L, "profile A private proposal")
        var activeGeneration = 7L
        assertEquals("profile A private proposal", stored.visible { it == activeGeneration })
        activeGeneration = 8L // The profile-clear observer has not run; a new request may already be in flight.
        assertNull(stored.visible { it == activeGeneration })
        val newResult = RevenueProfileValue(8L, "profile B proposal")
        assertEquals("profile B proposal", newResult.visible { it == activeGeneration })
        assertNull(stored.visible { it == activeGeneration })
        activeGeneration = 9L // Even switching back to the same endpoint uses a fresh profile generation.
        assertNull(newResult.visible { it == activeGeneration })
    }

    @Test fun dashboardRequiresItsExactDeviceExplicitModesAndIntegerInrAmounts() {
        val valid = RevenueTestData.dashboard()
        val result = RevenueContract.dashboard(valid, RevenueTestData.device)
        assertEquals(RevenueTestData.device, result.requesterDeviceId)
        fails { RevenueContract.dashboard(copy(valid), "b".repeat(32)) }
        fails { RevenueContract.dashboard(copy(valid).put("schema_version", 2), RevenueTestData.device) }
        for ((key, value) in listOf("currency" to "USD", "weekly_revenue_minor" to 1.2, "test_record_count" to -1)) {
            val changed = copy(valid); changed.getJSONObject("metrics").put(key, value)
            fails { RevenueContract.dashboard(changed, RevenueTestData.device) }
        }
        val missing = copy(valid); missing.getJSONObject("metrics").remove("available_funds_minor")
        fails { RevenueContract.dashboard(missing, RevenueTestData.device) }
    }

    @Test fun refundsFromEarlierPaymentsCanMakeCurrentNetRevenueNegativeWithoutDroppingTheDashboard() {
        val snapshot = RevenueTestData.dashboard()
        snapshot.getJSONObject("metrics").put("weekly_revenue_minor", -50001).put("monthly_revenue_minor", -25000)
            .put("weekly_profit_minor", -50001).put("monthly_profit_minor", -25000)
        val parsed = RevenueContract.dashboard(snapshot, RevenueTestData.device)
        val metrics = JSONObject(parsed.metricsJson)
        assertEquals(-50001L, RevenueContract.integer(metrics, "weekly_revenue_minor", Long.MIN_VALUE))
        assertEquals(-25000L, RevenueContract.integer(metrics, "monthly_revenue_minor", Long.MIN_VALUE))
        val displayed = RevenuePresentation.actualMetrics(metrics)
        assertEquals("₹-500.01", displayed.single { it.label == "This week · received revenue" }.value)
        assertEquals("₹-250.00", displayed.single { it.label == "This month · received revenue" }.value)
        for (key in listOf("weekly_expenses_minor", "monthly_expenses_minor", "pending_payment_minor", "confirmed_bank_credits_minor")) {
            val invalid = copy(snapshot); invalid.getJSONObject("metrics").put(key, -1)
            fails { RevenueContract.dashboard(invalid, RevenueTestData.device) }
        }
        val fractional = copy(snapshot); fractional.getJSONObject("metrics").put("weekly_revenue_minor", -1.5)
        fails { RevenueContract.dashboard(fractional, RevenueTestData.device) }
    }

    @Test fun exactEntityReadsRejectDifferentIdsDuplicateRowsAndUnlabeledTests() {
        val record = RevenueTestData.entity("job")
        assertEquals("test", RevenueContract.entity(RevenueKind.JOB, record, record.getString("id")).recordMode)
        fails { RevenueContract.entity(RevenueKind.JOB, record, "b".repeat(32)) }
        val missing = copy(record); missing.remove("record_mode")
        fails { RevenueContract.entity(RevenueKind.JOB, missing) }
        val dashboard = RevenueTestData.dashboard().put("jobs", JSONArray().put(record).put(record))
        fails { RevenueContract.dashboard(dashboard, RevenueTestData.device) }
    }

    @Test fun allReviewFieldsIncludingFutureBoundFieldsAreVisibleWithoutTruncation() {
        val review = details().getJSONObject("review").put("new_contract_condition", "A new explicit restriction")
        val presented = RevenuePresentation.fields(review)
        assertEquals(review.length(), presented.size)
        assertEquals("A new explicit restriction", presented.single { it.label == "New contract condition" }.value)
        assertTrue(presented.single { it.label == "Exact outgoing message" }.value.length > 2000)
        assertTrue(RevenuePresentation.modeLabel("test").contains("excluded"))
    }

    @Test fun completeDeliveryUsesTheSameImmutableSupervisorBinding() {
        val data = details().put("kind", "delivery")
        val review = JSONObject().put("recipient", "test-customer.invalid").put("scope", "Verified patch only")
            .put("outgoing_message", " Exact reviewed delivery\n").put("limitations", JSONArray())
            .put("attachments", JSONArray().put(JSONObject().put("filename", "patch.zip").put("sha256", "a".repeat(64))))
            .put("candidate_digest", "b".repeat(64)).put("input_revision", "revision-1")
            .put("verification", JSONObject().put("success", true).put("test_count", 2).put("duration_ms", 420))
        val payload = RevenueContract.sha256(RevenueContract.canonical(review))
        data.put("review", review).put("payload_digest", payload).put("canonical_review_json", RevenueContract.canonical(review))
        val metadata = JSONObject().put("kind", "delivery").put("entity_id", data.getString("entity_id")).put("revision", 1).put("record_mode", "test").put("payload_digest", payload)
        val operationDigest = RevenueContract.sha256(RevenueContract.canonical(JSONObject().put("operation", "revenue:delivery").put("target", "test-customer.invalid").put("arguments", JSONObject().put("revenue", metadata).put("review", review))))
        data.put("operation_digest", operationDigest)
        val original = approval(golden().getJSONObject("approval")).copy(operation = "revenue:delivery", operationDigest = operationDigest)
        val result = RevenueContract.approval(data, original)!!
        assertEquals(RevenueKind.DELIVERY, result.entityKind)
        assertEquals(" Exact reviewed delivery\n", result.review().getString("outgoing_message"))
        review.getJSONObject("verification").put("test_count", 99)
        fails { RevenueContract.approval(data, original) }
    }
}

internal object RevenueTestData {
    const val device = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    fun entity(kind: String, id: String = "c".repeat(32), mode: String = "test", status: String = "running", version: String = "2026-12-05T00:00:00Z"): JSONObject = JSONObject()
        .put("id", id).put("record_mode", mode).put("status", status).put("title", "Private fixture customer text")
        .put("kind", kind).put("created_at", "2026-12-04T00:00:00Z").put("updated_at", version)
        .put("currency", "INR").put("amount_minor", 90000)
    fun dashboard(): JSONObject {
        val metrics = JSONObject().put("currency", "INR").put("available_funds_minor", JSONObject.NULL)
        for (key in listOf("weekly_target_minor", "weekly_revenue_minor", "weekly_expenses_minor", "weekly_profit_minor", "monthly_revenue_minor", "monthly_expenses_minor", "monthly_profit_minor", "forecast_profit_minor", "pending_payment_minor", "confirmed_bank_credits_minor", "test_record_count")) metrics.put(key, 0)
        val result = JSONObject().put("schema_version", 1).put("requester_device_id", device).put("generated_at", "2026-12-05T00:00:00Z")
            .put("metrics", metrics).put("service", JSONObject()).put("policy", JSONObject()).put("health", JSONObject()).put("truncated", false)
        for (key in listOf("customers", "opportunities", "proposals", "jobs", "deliverables", "approvals", "ledger", "activity", "deadlines")) result.put(key, JSONArray())
        return result
    }
}
