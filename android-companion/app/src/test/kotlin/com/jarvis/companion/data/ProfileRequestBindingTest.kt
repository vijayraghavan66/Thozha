package com.jarvis.companion.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ProfileRequestBindingTest {
    @Test
    fun requestSnapshotBindsBearerToHostAndTlsIdentity(): Unit {
        val profile = SecureStore.RequestProfileSnapshot(
            generation = 8,
            baseUrl = "https://mac-a.local:8443",
            deviceId = "a".repeat(32),
            bearerToken = "token-from-profile-a",
            serverFingerprint = "sha256:" + "b".repeat(64),
            localGatewayPin = LocalGatewayPin("mac-a.local", 8443, "sha256:" + "c".repeat(64), "192.168.1.10"),
        )
        assertTrue(profile.matchesRequest("https://mac-a.local:8443/", "token-from-profile-a"))
        assertFalse(profile.matchesRequest("https://mac-b.local:8443", "token-from-profile-a"))
        assertFalse(profile.matchesRequest("https://mac-a.local:8443", "token-from-profile-b"))
        assertTrue(profile.matchesRequest("http://127.0.0.1:8000", "token-from-profile-a", "http://127.0.0.1:8000"))
        assertFalse(profile.toString().contains("token-from-profile-a"))
    }

    @Test
    fun staleProfileGenerationDoesNotRunWssEventPersister(): Unit {
        var persisted = false
        val stale = runCatching {
            executeForProfileGeneration(expected = 11L, current = 12L) { persisted = true }
        }.exceptionOrNull()
        assertTrue(stale is SecureStore.StaleRequestProfileException)
        assertFalse(persisted)
        executeForProfileGeneration(expected = 12L, current = 12L) { persisted = true }
        assertTrue(persisted)
    }

    @Test
    fun profileGenerationGuardReturnsBoundActionResult(): Unit {
        val value = executeForProfileGeneration(expected = 4L, current = 4L) { "persisted" }
        assertEquals("persisted", value)
    }
}
