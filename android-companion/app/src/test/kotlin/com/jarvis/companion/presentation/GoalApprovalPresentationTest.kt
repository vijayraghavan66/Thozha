package com.jarvis.companion.presentation

import com.jarvis.companion.model.BookingApprovalDetails
import com.jarvis.companion.model.BookingCharge
import com.jarvis.companion.model.GoalActionDetails
import com.jarvis.companion.presentation.ApprovalDecisionPhase
import com.jarvis.companion.presentation.ApprovalDecisionStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class GoalApprovalPresentationTest {
    private val action = GoalActionDetails(
        goalId = "a".repeat(32), goalTitle = "Book movie seats", stepKey = "booking.confirm",
        providerId = "district", providerName = "District", operation = "movie_book",
        actionDigest = "b".repeat(64), actionSummary = "Book the selected seats.", expiresAt = "2026-12-01T00:00:00Z",
    )

    @Test
    fun finalBookingRequiresCompleteQuoteSeatsAndItemizedAmounts() {
        assertFalse(GoalApprovalPresentation.canApprove(action, null, 10_000, 1_000))
        val incomplete = completeDetails().copy(quoteComplete = false)
        assertFalse(GoalApprovalPresentation.canApprove(action, incomplete, 10_000, 1_000))
        assertFalse(GoalApprovalPresentation.canApprove(action, completeDetails().copy(seats = emptyList()), 10_000, 1_000))
        assertFalse(GoalApprovalPresentation.canApprove(action, completeDetails().copy(totalMinor = null), 10_000, 1_000))
        assertTrue(GoalApprovalPresentation.canApprove(action, completeDetails(), 10_000, 1_000))
    }

    @Test
    fun expiryAlwaysBlocksApproval(): Unit {
        assertFalse(GoalApprovalPresentation.canApprove(null, null, 1_000, 1_000))
    }

    @Test
    fun nonBookingGoalActionKeepsGenericApprovalBehavior(): Unit {
        val read = action.copy(operation = "movie_showtimes")
        assertTrue(GoalApprovalPresentation.canApprove(read, null, 10_000, 1_000))
    }

    @Test
    fun missingProviderValuesAreDisplayedAsMissingAndCurrencyIsFormatted(): Unit {
        val incomplete = completeDetails().copy(venue = null, totalMinor = null, quoteComplete = false)
        val fields = GoalApprovalPresentation.fields(incomplete).associate { it.label to it.value }
        assertEquals("Not provided", fields["Venue"])
        assertEquals("Not provided", fields["Total"])
        assertTrue(fields["Quote completeness"].orEmpty().startsWith("Incomplete"))
        assertEquals("421.96", GoalApprovalPresentation.formatMinor(42_196))
    }

    @Test
    fun goalSubmissionKeyIsStableForRetryAndChangesWhenRequestChanges(): Unit {
        val first = GoalSubmissionPolicy.idempotencyKey("Trip", "Find a route", "2026-12-01T00:00:00Z")
        val retry = GoalSubmissionPolicy.idempotencyKey("Trip", "Find a route", "2026-12-01T00:00:00Z")
        val changed = GoalSubmissionPolicy.idempotencyKey("Trip", "Book a route", "2026-12-01T00:00:00Z")
        assertEquals(first, retry)
        assertTrue(first != changed)
        assertEquals(64, first.length)
    }

    @Test
    fun resumeEventIdIsStableForSameCheckpointAndChangesForNewState(): Unit {
        val first = GoalSubmissionPolicy.resumeEventId("a".repeat(32), 3, "needs_user")
        assertEquals(first, GoalSubmissionPolicy.resumeEventId("a".repeat(32), 3, "NEEDS_USER"))
        assertTrue(first != GoalSubmissionPolicy.resumeEventId("a".repeat(32), 4, "needs_user"))
    }

    @Test
    fun acceptedApprovalDecisionBlocksAnotherTapUntilSupervisorResolution(): Unit {
        val awaiting = ApprovalDecisionStatus(
            approvalId = "c".repeat(32), taskId = "d".repeat(32), decision = "approve",
            phase = ApprovalDecisionPhase.APPROVED, updatedAtUnixMs = 100L,
            operation = "goal action", target = "district",
        )
        assertTrue(ApprovalDecisionPresentation.blocksAnotherTap(awaiting))
        val rejected = awaiting.copy(phase = ApprovalDecisionPhase.REJECTED)
        assertTrue(ApprovalDecisionPresentation.blocksAnotherTap(rejected))
    }

    @Test
    fun approvalBadgesRequireFreshPendingSupervisorState(): Unit {
        assertTrue(ApprovalDecisionPresentation.isActionable(2_000, 1_000, null, false))
        assertFalse(ApprovalDecisionPresentation.isActionable(1_000, 1_000, null, false))
        assertFalse(ApprovalDecisionPresentation.isActionable(2_000, 1_000, null, true))
        val rejected = ApprovalDecisionStatus(
            approvalId = "e".repeat(32), taskId = "f".repeat(32), decision = "reject",
            phase = ApprovalDecisionPhase.REJECTED, updatedAtUnixMs = 900,
        )
        assertFalse(ApprovalDecisionPresentation.isActionable(2_000, 1_000, rejected, false))
    }

    private fun completeDetails() = BookingApprovalDetails(
        title = "Avengers: Doomsday", venue = "EGA Cinemas", location = "Kilpauk, Chennai",
        date = "2026-12-18", showtime = "09:30", seats = listOf("F12", "F13"),
        ticketCount = 2, currency = "INR", charges = listOf(BookingCharge("Tickets", 42_196)),
        totalMinor = 42_196, conditions = listOf("No payment is made."), source = "District MCP",
        quoteComplete = true, expiresAt = "2026-12-18T10:00:00+05:30",
    )
}
