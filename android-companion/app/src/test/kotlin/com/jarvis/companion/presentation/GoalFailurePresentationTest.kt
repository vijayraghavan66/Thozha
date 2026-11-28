package com.jarvis.companion.presentation

import com.jarvis.companion.model.ApiException
import org.junit.Assert.assertEquals
import org.junit.Test

class GoalFailurePresentationTest {
    @Test
    fun hidesRawNetworkExceptionDetails() {
        val shown = goalFailureMessage(java.io.IOException("unexpected end of stream on private-host:18445"))
        assertEquals(
            "The paired Mac is temporarily unreachable. Your saved goals remain on the Mac; retry when the connection returns.",
            shown,
        )
    }

    @Test
    fun preservesSafeServerRejection() {
        assertEquals("Approval expired.", goalFailureMessage(ApiException("Approval expired.", 409)))
    }
}
