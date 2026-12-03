package com.jarvis.companion.data

import android.content.Context
import android.content.ContextWrapper
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.jarvis.companion.link.LinkMode
import com.jarvis.companion.link.LinkSettings
import com.jarvis.companion.model.ApiException
import com.jarvis.companion.model.Approval
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.net.InetAddress
import java.net.ServerSocket
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.spec.ECGenParameterSpec
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** Device tests for app-private pairing persistence and the fixed Link cancellation endpoint. */
@RunWith(AndroidJUnit4::class)
class TaskLifecycleInstrumentedTest {
    @Test
    fun profileSwitchRejectsStaleRequestAndSerializesConnectBeforeCommit() {
        val context = isolatedPreferencesContext()
        val preferences = context.getSharedPreferences("jarvis_companion", Context.MODE_PRIVATE)
        preferences.edit().clear().commit()
        val store = SecureStore(context)
        val profileA = profileIdentity()
        val profileB = profileIdentity()
        try {
            store.savePairingWithServerIdentity(
                deviceId = "a".repeat(32), token = "profile-a-token",
                serverPublicKeyDer = profileA.first, serverFingerprint = profileA.second,
                baseUrl = "https://mac-a.local:8443",
            )
            store.savePairingWithServerIdentity(
                deviceId = "b".repeat(32), token = "profile-b-token",
                serverPublicKeyDer = profileB.first, serverFingerprint = profileB.second,
                baseUrl = "https://mac-b.local:8443",
            )
            val staleB = store.requestProfileSnapshot()!!
            var profileBeforeChange = ""
            var profileAfterChange = ""
            val observer = store.observeProfileChanges(object : SecureStore.ProfileChangeObserver {
                override fun beforeProfileChange() {
                    profileBeforeChange = store.requestProfileSnapshot()?.serverFingerprint.orEmpty()
                }

                override fun afterProfileChange(generation: Long) {
                    profileAfterChange = store.requestProfileSnapshot()?.serverFingerprint.orEmpty()
                }
            })
            store.activateServerProfile(profileA.second)
            assertEquals(profileB.second, profileBeforeChange)
            assertEquals(profileA.second, profileAfterChange)
            observer.close()
            var staleSendStarted = false
            val stale = runCatching {
                store.withCurrentRequestProfile(staleB) { staleSendStarted = true }
            }.exceptionOrNull()
            assertTrue(stale is SecureStore.StaleRequestProfileException)
            assertFalse("a stale profile must fail before the network send starts", staleSendStarted)

            val activeA = store.requestProfileSnapshot()!!
            assertTrue(activeA.matchesRequest("https://mac-a.local:8443", "profile-a-token"))
            assertFalse(activeA.matchesRequest("https://mac-b.local:8443", "profile-a-token"))
            assertFalse(activeA.matchesRequest("https://mac-a.local:8443", "profile-b-token"))

            val sendEntered = CountDownLatch(1)
            val allowSendStartToFinish = CountDownLatch(1)
            val profileSwitchFinished = CountDownLatch(1)
            val sendStarted = java.util.concurrent.atomic.AtomicBoolean(false)
            val startThread = thread(name = "profile-bound-request-start") {
                store.withCurrentRequestProfile(activeA) {
                    sendEntered.countDown()
                    check(allowSendStartToFinish.await(3, TimeUnit.SECONDS))
                    sendStarted.set(true)
                }
            }
            assertTrue(sendEntered.await(3, TimeUnit.SECONDS))
            val switchThread = thread(name = "profile-switch") {
                store.activateServerProfile(profileB.second)
                profileSwitchFinished.countDown()
            }
            assertFalse("profile commit waits until the request has atomically started", profileSwitchFinished.await(150, TimeUnit.MILLISECONDS))
            allowSendStartToFinish.countDown()
            startThread.join(3_000)
            assertTrue(profileSwitchFinished.await(3, TimeUnit.SECONDS))
            switchThread.join(3_000)
            assertTrue(sendStarted.get())
            assertEquals("b".repeat(32), store.requestProfileSnapshot()?.deviceId)

            var staleEventPersisted = false
            assertTrue(runCatching {
                store.withCurrentProfileGeneration(activeA.generation) { staleEventPersisted = true }
            }.exceptionOrNull() is SecureStore.StaleRequestProfileException)
            assertFalse("an old WSS session cannot persist after profile activation", staleEventPersisted)
        } finally {
            preferences.edit().clear().commit()
        }
    }

    @Test
    fun profileMutationFailsClosedWhenOldTransportCannotClose() {
        val context = isolatedPreferencesContext()
        val preferences = context.getSharedPreferences("jarvis_companion", Context.MODE_PRIVATE)
        preferences.edit().clear().commit()
        val store = SecureStore(context)
        val profileA = profileIdentity()
        val profileB = profileIdentity()
        var refreshObservedOldGeneration = false
        val registration = try {
            store.savePairingWithServerIdentity(
                deviceId = "a".repeat(32), token = "profile-a-token",
                serverPublicKeyDer = profileA.first, serverFingerprint = profileA.second,
                baseUrl = "https://mac-a.local:8443",
            )
            store.savePairingWithServerIdentity(
                deviceId = "b".repeat(32), token = "profile-b-token",
                serverPublicKeyDer = profileB.first, serverFingerprint = profileB.second,
                baseUrl = "https://mac-b.local:8443",
            )
            store.observeProfileChanges(object : SecureStore.ProfileChangeObserver {
                override fun beforeProfileChange() {
                    throw IllegalStateException("test close failure")
                }

                override fun afterProfileChange(generation: Long) {
                    refreshObservedOldGeneration = store.requestProfileSnapshot()?.generation == generation
                }
            })
        } catch (failure: Throwable) {
            preferences.edit().clear().commit()
            throw failure
        }
        try {
            val failure = runCatching { store.activateServerProfile(profileA.second) }.exceptionOrNull()
            assertTrue("profile mutation must fail closed", failure is SecurityException)
            val active = store.requestProfileSnapshot()!!
            assertEquals(profileB.second, active.serverFingerprint)
            assertEquals("b".repeat(32), active.deviceId)
            assertEquals("profile-b-token", active.bearerToken)
            assertTrue("the old profile should refresh after the failed change", refreshObservedOldGeneration)
        } finally {
            registration.close()
            preferences.edit().clear().commit()
        }
    }

    @Test
    fun encryptedPairingSurvivesStoreRecreationAndHostChangeClearsCredential() {
        val context = isolatedPreferencesContext()
        val preferences = context.getSharedPreferences("jarvis_companion", Context.MODE_PRIVATE)
        preferences.edit().clear().commit()
        val keyPair = KeyPairGenerator.getInstance("EC").apply {
            initialize(ECGenParameterSpec("secp256r1"))
        }.generateKeyPair()
        val fingerprint = "sha256:" + MessageDigest.getInstance("SHA-256")
            .digest(keyPair.public.encoded).joinToString("") { "%02x".format(it) }
        val deviceId = "a1b2c3d4".repeat(4)
        val token = "instrumented-session-token-${UUID.randomUUID()}"

        try {
            SecureStore(context).savePairingWithServerIdentity(
                deviceId = deviceId,
                token = token,
                serverPublicKeyDer = keyPair.public.encoded,
                serverFingerprint = fingerprint,
                baseUrl = "https://thozha-test.local:8443",
            )

            // A new store object is what a recreated activity/process uses to restore the credential.
            val restored = SecureStore(context)
            assertEquals(deviceId, restored.deviceId())
            assertEquals(token, restored.token())
            assertEquals("https://thozha-test.local:8443", restored.baseUrl())
            assertEquals(fingerprint, restored.pinnedServerIdentity()?.fingerprint)
            assertFalse("the token must not be stored as readable SharedPreferences text",
                preferences.all.values.any { it == token })

            // Changing the selected host must invalidate the old bearer and device binding.
            restored.setBaseUrl("https://another-test.local:8443")
            val afterHostChange = SecureStore(context)
            assertEquals("", afterHostChange.deviceId())
            assertEquals(null, afterHostChange.token())
        } finally {
            preferences.edit().clear().commit()
        }
    }

    @Test
    fun interruptedCancellationRequiresExplicitRetryAndUsesAuthenticatedFixedRoute() {
        val context = isolatedPreferencesContext()
        val preferences = context.getSharedPreferences("jarvis_companion", Context.MODE_PRIVATE)
        preferences.edit().clear().commit()
        val store = SecureStore(context)
        val deviceId = "12345678".repeat(4)
        // This mock server is bound to the device's own loopback socket. Use the explicit
        // debug-only Local USB mode so the authenticated cleartext request is allowed only
        // for the reachable test socket; TEST_RELAY must remain fail-closed for loopback.
        LinkSettings(context).mode = LinkMode.LOCAL_USB
        val requestId = "cancel-request-123456"
        val server = OneRequestAtATimeServer(
            actions = listOf(
                ServerAction.CloseWithoutResponse,
                ServerAction.Respond(
                    200,
                    """{"task_id":"${"9".repeat(32)}","state":"CANCELLED","summary":"The Mac confirmed cancellation."}""",
                ),
            ),
        )
        store.setBaseUrl("http://127.0.0.1:${server.port}")
        store.savePairing(deviceId, "instrumented-token")
        val api = JarvisApi(context, store)

        try {
            val first = runCatching { api.cancelLinkTask(requestId) }.exceptionOrNull()
            assertTrue("a dropped connection is surfaced as an API error", first is ApiException)
            assertEquals("the API must not silently replay a cancellation", 1, server.capturedRequests.size)

            val recovered = api.cancelLinkTask(requestId)
            assertEquals("CANCELLED", recovered.state)
            assertTrue(recovered.summary.contains("cancellation"))
            assertTrue("both attempts reach the same fixed cancellation path", server.capturedRequests.all {
                it.requestLine == "POST /v1/jarvis/link/tasks/$requestId/cancel HTTP/1.1"
            })
            assertTrue("the pairing bearer is attached", server.capturedRequests.all {
                it.headers.contains("authorization: bearer instrumented-token")
            })
            assertTrue("the request body is the empty cancel command", server.capturedRequests.all {
                JSONObject(it.body).length() == 0
            })
            assertEquals("usb", store.lastMacConnection().second)
        } finally {
            server.close()
            server.awaitStopped()
            preferences.edit().clear().commit()
        }
    }

    @Test
    fun rejectedApprovalNetworkFailureIsNotAutoReplayedAndExplicitRetryKeepsIdempotencyKey() {
        val context = isolatedPreferencesContext()
        val preferences = context.getSharedPreferences("jarvis_companion", Context.MODE_PRIVATE)
        preferences.edit().clear().commit()
        val store = SecureStore(context)
        LinkSettings(context).mode = LinkMode.LOCAL_USB
        val approval = Approval(
            id = "a".repeat(32),
            taskId = "b".repeat(32),
            operation = "mcp:tool",
            targetResource = "fixture:target",
            reason = "Review this operation.",
            risk = "requires_user_approval",
            operationDigest = "c".repeat(64),
            createdAt = "2026-12-03T10:00:00Z",
            expiresAt = "2026-12-03T10:30:00Z",
            parametersSummary = "fixture operation",
        )
        val server = OneRequestAtATimeServer(
            actions = listOf(
                ServerAction.CloseWithoutResponse,
                ServerAction.Respond(200, """{"status":"REJECTED"}"""),
            ),
        )
        store.setBaseUrl("http://127.0.0.1:${server.port}")
        store.savePairing("12345678".repeat(4), "instrumented-token")
        val api = JarvisApi(context, store)

        try {
            val first = runCatching { api.decide(approval, "reject") }.exceptionOrNull()
            assertTrue("a dropped response is an uncertain API error", first is ApiException)
            assertEquals("a single decision tap must not trigger a transport-level replay", 1, server.capturedRequests.size)

            val response = api.decide(approval, "reject")
            assertEquals("REJECTED", response.optString("status"))
            assertEquals(2, server.capturedRequests.size)
            val requests = server.capturedRequests.toList()
            assertTrue("both attempts use the fixed authenticated decision endpoint", requests.all {
                it.requestLine == "POST /v1/jarvis/approvals/${approval.id}/decision HTTP/1.1"
            })
            assertTrue("retry preserves the same decision idempotency key", requests.map {
                JSONObject(it.body).optString("idempotency_key")
            }.let { it.size == 2 && it[0].isNotBlank() && it[0] == it[1] })
            assertTrue("the exact rejection is bound to the approval and task", requests.all {
                val body = JSONObject(it.body)
                body.optString("decision") == "reject" &&
                    body.optString("task_id") == approval.taskId &&
                    body.optString("expected_operation_digest") == approval.operationDigest &&
                    !body.has("continuation_objective")
            })
            assertTrue("the existing pairing bearer is used", requests.all {
                it.headers.contains("authorization: bearer instrumented-token")
            })
        } finally {
            server.close()
            server.awaitStopped()
            preferences.edit().clear().commit()
        }
    }

    @Test
    fun expiredApprovalLikeIdentifierFailsBeforeAnyNetworkRequest() {
        val context = isolatedPreferencesContext()
        val preferences = context.getSharedPreferences("jarvis_companion", Context.MODE_PRIVATE)
        preferences.edit().clear().commit()
        val store = SecureStore(context)
        val unusedPort = ServerSocket(0).use { it.localPort }
        store.setBaseUrl("http://127.0.0.1:$unusedPort")
        store.savePairing("12345678".repeat(4), "instrumented-token")
        val api = JarvisApi(context, store)
        try {
            val failure = runCatching { api.cancelLinkTask("short") }.exceptionOrNull()
            assertTrue(failure is ApiException)
            assertTrue("invalid IDs fail at validation before network access", failure?.message?.contains("could not be identified safely") == true)
        } finally {
            preferences.edit().clear().commit()
        }
    }

    private fun isolatedPreferencesContext(): Context {
        val base = InstrumentationRegistry.getInstrumentation().context
        val suffix = "_instrumented_test"
        return object : ContextWrapper(base) {
            override fun getSharedPreferences(name: String, mode: Int) =
                base.getSharedPreferences(name + suffix, mode)
        }
    }

    private fun profileIdentity(): Pair<ByteArray, String> {
        val keyPair = KeyPairGenerator.getInstance("EC").apply {
            initialize(ECGenParameterSpec("secp256r1"))
        }.generateKeyPair()
        val fingerprint = "sha256:" + MessageDigest.getInstance("SHA-256")
            .digest(keyPair.public.encoded).joinToString("") { "%02x".format(it) }
        return keyPair.public.encoded to fingerprint
    }

    private sealed interface ServerAction {
        data object CloseWithoutResponse : ServerAction
        data class Respond(val status: Int, val body: String) : ServerAction
    }

    private data class CapturedRequest(val requestLine: String, val headers: String, val body: String)

    private class OneRequestAtATimeServer(private val actions: List<ServerAction>) : Closeable {
        private val socket = ServerSocket(0, actions.size, InetAddress.getByName("127.0.0.1"))
        val port: Int = socket.localPort
        val capturedRequests = java.util.Collections.synchronizedList(mutableListOf<CapturedRequest>())
        private val stopped = CountDownLatch(1)
        private val worker = thread(name = "thozha-instrumented-http", isDaemon = true) {
            try {
                var actionIndex = 0
                while (actionIndex < actions.size) {
                    val action = actions[actionIndex]
                    socket.accept().use { client ->
                        client.soTimeout = 4_000
                        val request = readRequest(client.getInputStream())
                        // LOCAL_USB performs an explicit loopback reachability probe before
                        // sending its authenticated request. That probe closes without HTTP
                        // headers; ignore it and keep the same scripted response.
                        if (request == null) return@use
                        actionIndex++
                        capturedRequests += request
                        when (action) {
                            ServerAction.CloseWithoutResponse -> Unit
                            is ServerAction.Respond -> {
                                val bytes = action.body.toByteArray(Charsets.UTF_8)
                                val reason = if (action.status in 200..299) "OK" else "Service Unavailable"
                                val header = "HTTP/1.1 ${action.status} $reason\r\n" +
                                    "Content-Type: application/json\r\n" +
                                    "Content-Length: ${bytes.size}\r\n" +
                                    "Connection: close\r\n\r\n"
                                client.getOutputStream().apply {
                                    write(header.toByteArray(Charsets.US_ASCII))
                                    write(bytes)
                                    flush()
                                }
                            }
                        }
                    }
                }
            } catch (failure: java.net.SocketException) {
                if (!socket.isClosed) throw failure
            } finally {
                stopped.countDown()
            }
        }

        override fun close() {
            runCatching { socket.close() }
            if (worker.isAlive) worker.interrupt()
        }

        fun awaitStopped() {
            assertTrue("test HTTP server should stop", stopped.await(5, TimeUnit.SECONDS))
        }

        private fun readRequest(input: java.io.InputStream): CapturedRequest? {
            val bytes = ByteArrayOutputStream()
            val ending = byteArrayOf(13, 10, 13, 10)
            while (bytes.size() < 32_768) {
                val next = input.read()
                if (next < 0) {
                    if (bytes.size() == 0) return null
                    throw AssertionError("HTTP request ended before headers")
                }
                bytes.write(next)
                val header = bytes.toByteArray()
                if (header.size >= ending.size && ending.indices.all { header[header.size - ending.size + it] == ending[it] }) break
            }
            val headerText = bytes.toString(Charsets.US_ASCII.name())
            val lines = headerText.removeSuffix("\r\n\r\n").split("\r\n")
            val contentLength = lines.drop(1).firstOrNull { it.startsWith("content-length:", ignoreCase = true) }
                ?.substringAfter(':')?.trim()?.toIntOrNull() ?: 0
            val body = ByteArray(contentLength)
            var offset = 0
            while (offset < body.size) {
                val count = input.read(body, offset, body.size - offset)
                if (count < 0) throw AssertionError("HTTP request body was truncated")
                offset += count
            }
            return CapturedRequest(
                requestLine = lines.firstOrNull().orEmpty(),
                headers = lines.drop(1).joinToString("\n").lowercase(),
                body = body.toString(Charsets.UTF_8),
            )
        }
    }
}
