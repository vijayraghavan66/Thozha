package com.jarvis.companion.revenue

import com.jarvis.companion.presentation.ApprovalDecisionPhase
import com.jarvis.companion.presentation.ApprovalDecisionPresentation
import com.jarvis.companion.presentation.ApprovalDecisionStatus
import org.junit.Assert.*
import org.junit.Test

class RevenueApprovalLifecycleTest {
    private fun previous(operation: String = "revenue:proposal", decision: String = "approve") = ApprovalDecisionStatus(
        "a".repeat(32), "b".repeat(32), decision, ApprovalDecisionPhase.INDETERMINATE, 10L, operation, "fixture-customer.invalid",
    )
    private fun result(status: String, decision: String = "approve") = mapOf<String, Any?>(
        "approval_id" to "a".repeat(32), "task_id" to "b".repeat(32), "decision" to decision,
        "status" to status, "executed" to false,
    )

    @Test fun businessApprovalIsAuthorizationAndNeverPromisesAnAutomaticSubmission() {
        for (operation in RevenueContract.operations) {
            val updated = RevenueDecisionResult(previous(operation), result("APPROVED"))
            assertEquals(ApprovalDecisionPhase.APPROVED, updated.phase)
            val label = ApprovalDecisionPresentation.label(updated)
            assertTrue(label.contains("authorization recorded"))
            assertFalse(label.contains("Execution is pending"))
        }
    }

    @Test fun receiptConsumptionAndCompletedReviewTasksCannotInventJobExecution() {
        val consumed = result("CONSUMED") + mapOf("execution_state" to "COMPLETED", "executed" to true, "success" to true)
        assertEquals(ApprovalDecisionPhase.APPROVED, RevenueDecisionResult(previous(), consumed).phase)
        assertEquals(ApprovalDecisionPhase.UNKNOWN, RevenueDecisionResult(previous(), result("UNKNOWN") + ("execution_state" to "COMPLETED")).phase)
        assertNull(ApprovalDecisionPresentation.taskState(previous().copy(phase = ApprovalDecisionPhase.APPROVED), "COMPLETED", 30))
    }

    @Test fun uncertainAndRefusedBusinessDecisionsDoNotClaimAnApprovedOperationRan() {
        for (phase in listOf(ApprovalDecisionPhase.FAILED, ApprovalDecisionPhase.INDETERMINATE, ApprovalDecisionPhase.UNKNOWN)) {
            val label = ApprovalDecisionPresentation.label(previous().copy(phase = phase))
            assertFalse(label.contains("operation failed"))
            assertFalse(label.contains("was consumed"))
            assertTrue(label.contains("confirm"))
        }
    }

    @Test fun rejectedExpiredAndWrongIdentityDecisionsRemainDistinct() {
        assertEquals(ApprovalDecisionPhase.REJECTED, RevenueDecisionResult(previous(decision = "reject"), result("REJECTED", "reject")).phase)
        assertEquals(ApprovalDecisionPhase.EXPIRED, RevenueDecisionResult(previous(), result("EXPIRED")).phase)
        assertNull(ApprovalDecisionPresentation.authoritative(previous(), result("APPROVED") + ("task_id" to "c".repeat(32)), 20))
        assertNull(ApprovalDecisionPresentation.authoritative(previous(), result("REJECTED", "reject"), 20))
    }

    @Test fun existingNonBusinessExecutionStillRequiresSuccessAndExecutedEvidence() {
        val evidence = result("CONSUMED") + mapOf("execution_state" to "COMPLETED", "executed" to true, "success" to true)
        assertEquals(ApprovalDecisionPhase.COMPLETED, RevenueDecisionResult(previous("mcp:jarvis_dev:run_tests"), evidence).phase)
    }

    private fun RevenueDecisionResult(previous: ApprovalDecisionStatus, evidence: Map<String, Any?>): ApprovalDecisionStatus =
        requireNotNull(ApprovalDecisionPresentation.authoritative(previous, evidence, 20))
}
