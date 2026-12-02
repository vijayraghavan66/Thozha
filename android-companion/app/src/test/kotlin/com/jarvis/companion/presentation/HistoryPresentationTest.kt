package com.jarvis.companion.presentation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HistoryPresentationTest {
    @Test
    fun distinguishOfflineAuthenticationAndServerFailures() {
        assertEquals(HistoryAvailability.OFFLINE, historyFailure(null, true))
        assertEquals(HistoryAvailability.AUTHENTICATION_REQUIRED, historyFailure(401, false))
        assertEquals(HistoryAvailability.SERVER_ERROR, historyFailure(503, false))
        assertEquals(HistoryAvailability.SERVER_ERROR, historyFailure(null, false))
        assertTrue(HistoryAvailability.OFFLINE.message(true).orEmpty().contains("Showing saved history"))
        assertFalse(HistoryAvailability.OFFLINE.message(false).orEmpty().contains("No tasks"))
        assertNull(HistoryAvailability.READY.message(false))
    }

    @Test
    fun presentOnlyReadableSummaryFromAResultEnvelope() {
        assertEquals("Inspected the page.", readableTaskSummary("""{"message":"Inspected the page.","events":[1,2]}"""))
        assertFalse(readableTaskSummary("""{"recovery_json":"metadata"}""").contains("recovery_json"))
        assertFalse(readableTaskSummary("""{"recovery_json":"truncated""").contains("recovery_json"))
        assertEquals("Check the value {x}.", readableTaskSummary("Check the value {x}."))
    }

    @Test
    fun showReviewNeededAsAResultWithoutAskingForApproval() {
        assertEquals("Review needed", TaskStates.statusLabel("NEEDS_REVIEW"))
        val reply = ConversationPresentation.replyFor("NEEDS_REVIEW", TaskTone.WAITING, "Only the setup was verified.")
        assertEquals("Only the setup was verified." to false, reply)
    }
}
