package com.jarvis.companion.data

import android.content.Context
import android.util.Log
import com.jarvis.companion.BuildConfig
import android.os.Build
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URI
import java.net.URLEncoder
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import java.time.OffsetDateTime
import java.time.Instant
import com.jarvis.companion.model.Approval
import com.jarvis.companion.model.ApiException
import com.jarvis.companion.model.JarvisTask
import com.jarvis.companion.model.LinkTaskResult
import com.jarvis.companion.model.PairingInvitation
import com.jarvis.companion.model.PairingSession
import com.jarvis.companion.model.PairingStatus
import com.jarvis.companion.model.PairedDevice
import com.jarvis.companion.model.TaskDetail
import com.jarvis.companion.model.TaskEvent
import com.jarvis.companion.model.TaskArtifact
import com.jarvis.companion.model.GoalSnapshot
import com.jarvis.companion.model.GoalProgressEvent
import com.jarvis.companion.model.GoalActionDetails
import com.jarvis.companion.model.BookingApprovalDetails
import com.jarvis.companion.model.BookingCharge
import com.jarvis.companion.ui.PerformanceTrace
import com.jarvis.companion.link.LinkMode
import com.jarvis.companion.link.LinkSettings
import com.jarvis.link.ApprovalReview
import com.jarvis.link.DevelopmentPlanReview

class JarvisApi(private val context: Context, private val secureStore: SecureStore) {
    /** Fixed read-only status fields from the paired Mac; this is not a shell or general command endpoint. */
    fun getMacSystemInfo(traceId: String? = null): String {
        val token = secureStore.token()?.takeIf { it.isNotBlank() }
            ?: throw ApiException("This phone is not paired with the Mac. Open Settings and check the connection.", 401)
        val response = request(
            requireLoopbackBaseUrl(),
            "/v1/jarvis/system/info",
            "GET",
            null,
            token,
            allowLocalWifi = true,
            traceId = traceId,
        )
        if (!response.optBoolean("online", false)) throw ApiException("The Mac did not confirm its online status.")
        val battery = if (response.has("battery_percent") && !response.isNull("battery_percent")) {
            "Battery ${response.getInt("battery_percent")}%" + when {
                response.optBoolean("charging", false) -> " and charging"
                response.has("charging") && !response.isNull("charging") -> " and not charging"
                else -> ""
            }
        } else "Battery status unavailable"
        val uptime = response.optString("uptime").takeIf { it.isNotBlank() }
            ?: throw ApiException("The Mac response did not include its uptime.")
        return "Mac is online. $battery. System uptime: $uptime."
    }

    /** Runs one read-only free-text turn through the Mac supervisor and configured Codex engine. */
    fun submitLinkTask(
        objective: String,
        idempotencyKey: String,
        capabilityScope: String = "assistant",
        traceId: String? = null,
        conversationId: String? = null,
    ): LinkTaskResult {
        val cleaned = objective.trim()
        if (cleaned.isEmpty() || cleaned.toByteArray(Charsets.UTF_8).size > 4096) {
            throw ApiException("Write a request under 4096 bytes.")
        }
        if (!idempotencyKey.matches(Regex("[A-Za-z0-9._~-]{16,128}"))) {
            throw ApiException("This request could not be identified safely. Try again.")
        }
        if (capabilityScope !in setOf("assistant", "development")) {
            throw ApiException("This request has an unsupported authorization scope.")
        }
        val token = secureStore.token()?.takeIf { it.isNotBlank() }
            ?: throw ApiException("This phone is not paired with the Mac. Open Settings and check the connection.", 401)
        val requesterDeviceId = secureStore.deviceId().takeIf { it.matches(Regex("[0-9a-f]{32}")) }
            ?: throw ApiException("This phone's pairing identity is incomplete. Pair it with the Mac again.", 401)
        val body = JSONObject()
            .put("objective", cleaned)
            .put("capability_scope", JSONArray().put(capabilityScope))
            .put("idempotency_key", idempotencyKey)
            .put("requester_device_id", requesterDeviceId)
        if (!conversationId.isNullOrBlank()) {
            if (!conversationId.matches(Regex("[0-9a-f]{32}"))) {
                throw ApiException("This conversation could not be identified safely.")
            }
            body.put("conversation_id", conversationId)
        }
        val json = request(
            requireLoopbackBaseUrl(),
            "/v1/jarvis/link/tasks?mode=async",
            "POST",
            body,
            token,
            readTimeoutMs = 180_000,
            allowLocalWifi = true,
            traceId = traceId,
        )
        return parseLinkTaskResult(json)
    }

    /** Resolves an uncertain or interrupted request without creating a second task. */
    fun getLinkTaskStatus(idempotencyKey: String): LinkTaskResult {
        val profile = secureStore.requestProfileSnapshot() ?: throw ApiException("The paired profile is unavailable.")
        return getLinkTaskStatusForProfile(idempotencyKey, profile, requireLoopbackBaseUrl())
    }

    internal fun getLinkTaskStatusForProfile(idempotencyKey: String, profile: SecureStore.RequestProfileSnapshot, base: String = profile.baseUrl): LinkTaskResult {
        if (!idempotencyKey.matches(Regex("[A-Za-z0-9._~-]{16,128}"))) {
            throw ApiException("This request could not be identified safely. Try again.")
        }
        val json = request(
            base,
            "/v1/jarvis/link/tasks/" + pathSegment(idempotencyKey),
            "GET",
            null,
            profile.bearerToken,
            allowLocalWifi = true,
            expectedRequestProfile = profile,
        )
        return parseLinkTaskResult(json)
    }

    /** Cancels one owned Link task and revokes any approval that has not been consumed. */
    fun cancelLinkTask(idempotencyKey: String): LinkTaskResult {
        if (!idempotencyKey.matches(Regex("[A-Za-z0-9._~-]{16,128}"))) {
            throw ApiException("This request could not be identified safely.")
        }
        val token = secureStore.token()?.takeIf { it.isNotBlank() }
            ?: throw ApiException("This phone is not paired with the Mac. Open Settings and check the connection.", 401)
        val json = request(
            requireLoopbackBaseUrl(),
            "/v1/jarvis/link/tasks/" + pathSegment(idempotencyKey) + "/cancel",
            "POST",
            JSONObject(),
            token,
            allowLocalWifi = true,
        )
        return parseLinkTaskResult(json)
    }

    /** Pins the Mac's Wi-Fi TLS certificate using a nonce-bound signature obtained over USB. */
    fun pinLocalGatewayIdentity(): LocalGatewayPin {
        val loopback = requireLoopbackBaseUrl()
        val bearer = secureStore.token()?.takeIf { it.isNotBlank() }
            ?: throw ApiException("Pair this phone with the Mac before enabling local Wi-Fi.", 401)
        val pinned = secureStore.pinnedServerIdentity() ?: bootstrapPinnedServerIdentity()
        val nonce = newMigrationNonce()
        val response = request(
            loopback,
            "/v1/jarvis/local-gateway/identity",
            "POST",
            JSONObject().put("nonce", nonce),
            bearer,
        )
        val serverPublicKey = response.requiredString("server_public_key")
        val serverFingerprint = response.requiredString("server_fingerprint")
        val identity = try {
            ServerMigrationIdentity.verifyLocalGatewayIdentity(
                pinned = pinned,
                expectedNonce = nonce,
                protocol = response.requiredString("protocol"),
                responseNonce = response.requiredString("nonce"),
                hostname = response.requiredString("hostname"),
                portText = response.requiredString("port"),
                certificateSha256 = response.requiredString("certificate_sha256"),
                serverPublicKeyBase64 = serverPublicKey,
                serverFingerprint = serverFingerprint,
                signatureBase64 = response.requiredString("signature"),
            )
        } catch (failure: ServerMigrationIdentity.VerificationException) {
            throw ApiException("The Mac Wi-Fi identity failed verification (${failure.reason.name}).")
        }
        val presentedKey = Base64.getDecoder().decode(serverPublicKey)
        if (!MessageDigest.isEqual(pinned.publicKeyDer, presentedKey) || pinned.fingerprint != serverFingerprint) {
            throw ApiException("The Wi-Fi gateway is not the paired Mac.")
        }
        val pin = LocalGatewayPin(identity.hostname, identity.port, identity.certificateSha256)
        val addressNonce = newMigrationNonce()
        val addressResponse = request(
            loopback,
            "/v1/jarvis/local-gateway/address",
            "POST",
            JSONObject().put("nonce", addressNonce),
            bearer,
        )
        val addressKey = addressResponse.requiredString("server_public_key")
        val addressFingerprint = addressResponse.requiredString("server_fingerprint")
        val address = try {
            ServerMigrationIdentity.verifyLocalGatewayAddress(
                pinned = pinned,
                pin = pin,
                expectedNonce = addressNonce,
                protocol = addressResponse.requiredString("protocol"),
                responseNonce = addressResponse.requiredString("nonce"),
                hostname = addressResponse.requiredString("hostname"),
                portText = addressResponse.requiredString("port"),
                addressText = addressResponse.requiredString("address"),
                certificateSha256 = addressResponse.requiredString("certificate_sha256"),
                serverPublicKeyBase64 = addressKey,
                serverFingerprint = addressFingerprint,
                signatureBase64 = addressResponse.requiredString("signature"),
            )
        } catch (failure: ServerMigrationIdentity.VerificationException) {
            throw ApiException("The Mac Wi-Fi address failed verification (${failure.reason.name}).")
        }
        val addressPin = pin.copy(address = address)
        try {
            secureStore.saveLocalGatewayPin(addressPin)
        } catch (failure: SecurityException) {
            throw ApiException(failure.message ?: "The Mac Wi-Fi certificate changed.")
        }
        return addressPin
    }

    private fun parseLinkTaskResult(json: JSONObject): LinkTaskResult {
        val state = json.requiredString("state").uppercase()
        val resultText = json.optString("result_text").takeUnless { json.isNull("result_text") || it == "null" }
        val summary = json.optString("summary").takeUnless { json.isNull("summary") || it == "null" }
        return LinkTaskResult(
            taskId = json.requiredString("task_id"),
            state = state,
            summary = linkTaskSummary(state, resultText, summary),
            resultDigest = json.optString("result_digest").takeUnless { json.isNull("result_digest") || it == "null" }.orEmpty(),
            finalResultAvailable = !resultText.isNullOrBlank(),
        )
    }

    fun parseInvitationPayload(rawPayload: String): PairingInvitation = PairingInvitationParser.parse(rawPayload)

    fun deviceName(): String {
        val manufacturer = Build.MANUFACTURER?.trim().orEmpty()
        val model = Build.MODEL?.trim().orEmpty()
        return listOf(manufacturer, model).filter { it.isNotBlank() }.distinct().joinToString(" ")
            .ifBlank { "Android device" }
    }

    fun completePairing(invitation: PairingInvitation): PairingSession {
        if (!secureStore.canSaveServerIdentity(invitation.serverFingerprint)) {
            throw ApiException("This phone has no space for another saved Mac profile. Existing pairings were left unchanged.")
        }
        val base = pairingBase(invitation)
        val body = JSONObject()
            .put("device_name", deviceName())
            .put("public_key", secureStore.publicSigningKey())
            .put("signature", secureStore.signChallenge(invitation.challenge))
        if (invitation.gatewayAddress == null) body.put("invitation_id", invitation.invitationId)
        val path = if (invitation.gatewayAddress == null) "/v1/jarvis/pair/complete"
        else "/v1/jarvis/pair/${invitation.invitationId}/complete"
        val json = request(base, path, "POST", body, token = null, localGatewayPin = pairingGatewayPin(invitation))
        if (json.has("access_token")) throw ApiException("The Mac returned a token before local confirmation. Pairing stopped.")
        val status = json.requiredString("status").uppercase()
        if (status != "PENDING_CONFIRMATION") throw ApiException("The Mac did not place this device in pending confirmation.")
        val id = json.optString("invitation_id", json.optString("pairing_id", invitation.invitationId))
        if (id != invitation.invitationId) throw ApiException("The Mac returned a different invitation ID.")
        return PairingSession(invitation)
    }

    fun getPairingStatus(invitation: PairingInvitation): PairingStatus {
        val base = pairingBase(invitation)
        val path = if (invitation.gatewayAddress == null) "/v1/jarvis/pair/status/${pathSegment(invitation.invitationId)}"
        else "/v1/jarvis/pair/${invitation.invitationId}/status"
        val json = request(base, path, "GET", null, token = null, localGatewayPin = pairingGatewayPin(invitation))
        val status = json.requiredString("status").uppercase()
        if (json.has("access_token")) throw ApiException("The Mac returned a token before the claim step. Pairing stopped.")
        return when (status) {
            "PENDING", "PENDING_CONFIRMATION" -> PairingStatus.Pending
            "REJECTED" -> PairingStatus.Rejected
            "EXPIRED" -> PairingStatus.Expired
            "APPROVED" -> PairingStatus.Approved(json.requiredString("claim_challenge"))
            else -> throw ApiException("The Mac returned an unknown pairing status.")
        }
    }

    fun claimPairing(invitation: PairingInvitation, claimChallenge: String): PairedDevice {
        val body = JSONObject()
            .put("signature", secureStore.signChallenge(claimChallenge))
        if (invitation.gatewayAddress == null) body.put("invitation_id", invitation.invitationId)
        val path = if (invitation.gatewayAddress == null) "/v1/jarvis/pair/claim"
        else "/v1/jarvis/pair/${invitation.invitationId}/claim"
        val json = request(
            pairingBase(invitation), path, "POST", body, token = null,
            localGatewayPin = pairingGatewayPin(invitation),
        )
        val token = json.requiredString("access_token")
        val deviceId = json.optString("device_id", invitation.invitationId)
        val expiresAt = json.optString("expires_at", "")
        val wifiPin = invitation.gatewayAddress?.let { address ->
            LocalGatewayPin(
                hostname = runCatching { URI(invitation.serverUrl).host.orEmpty() }.getOrDefault(""),
                port = invitation.gatewayPort ?: 0,
                certificateSha256 = invitation.gatewayCertificateSha256.orEmpty(),
                address = address,
            )
        }
        secureStore.savePairingWithServerIdentity(
            deviceId = deviceId,
            token = token,
            serverPublicKeyDer = Base64.getDecoder().decode(invitation.serverPublicKeyBase64),
            serverFingerprint = invitation.serverFingerprint,
            // Keep the established loopback base as the USB recovery route. The signed Wi-Fi pin
            // separately selects HTTPS when reverse is absent; it never replaces the credential.
            baseUrl = if (wifiPin != null) invitation.loopbackBaseUrl ?: "http://127.0.0.1:8000" else invitation.serverUrl,
            localGatewayPin = wifiPin,
        )
        return PairedDevice(deviceId, token, expiresAt)
    }

    private fun pairingBase(invitation: PairingInvitation): String = if (invitation.gatewayAddress == null) {
        validateBaseUrl(invitation.serverUrl)
    } else {
        PairingInvitationParser.validateLocalWifi(
            invitation.serverUrl,
            invitation.gatewayAddress,
            invitation.gatewayPort.toString(),
            invitation.gatewayCertificateSha256.orEmpty(),
        )
        invitation.serverUrl
    }

    private fun pairingGatewayPin(invitation: PairingInvitation): LocalGatewayPin? = invitation.gatewayAddress?.let {
        LocalGatewayPin(
            hostname = runCatching { URI(invitation.serverUrl).host.orEmpty() }.getOrDefault(""),
            port = invitation.gatewayPort ?: 0,
            certificateSha256 = invitation.gatewayCertificateSha256.orEmpty(),
            address = it,
        )
    }

    /** Authenticate the server pin once over the current USB/loopback device-token route. */
    fun bootstrapPinnedServerIdentity(): PinnedServerIdentity {
        secureStore.pinnedServerIdentity()?.let { return it }
        val currentLoopbackUrl = requireBaseUrl()
        val bearer = secureStore.token() ?: throw ApiException("Pair this phone before pinning the Mac identity.")
        val deviceId = secureStore.deviceId()
        if (deviceId.isBlank()) throw ApiException("The paired-device identity is missing.")
        val nonce = newMigrationNonce()
        val response = request(
            currentLoopbackUrl,
            "/v1/jarvis/devices/migration-bootstrap",
            "POST",
            JSONObject().put("nonce", nonce),
            token = bearer,
        )
        val pin = try {
            ServerMigrationIdentity.verifyBootstrap(
                bearerToken = bearer,
                expectedDeviceId = deviceId,
                expectedNonce = nonce,
                responseDeviceId = response.requiredString("device_id"),
                responseNonce = response.requiredString("nonce"),
                serverPublicKeyBase64 = response.requiredString("server_public_key"),
                serverFingerprint = response.requiredString("server_fingerprint"),
                proofHmacHex = response.requiredString("proof_hmac"),
            )
        } catch (failure: ServerMigrationIdentity.VerificationException) {
            throw ApiException("The current USB Mac identity could not be authenticated (" + failure.reason.name + ").")
        }
        secureStore.saveServerIdentityPin(pin.publicKeyDer, pin.fingerprint)
        return pin
    }

    /** Uses no bearer on the candidate host; its URL changes only after pin verification. */
    fun migrateBaseUrlToTailscale(candidateUrl: String): String {
        val target = try {
            ServerMigrationIdentity.validateTailscaleTarget(candidateUrl)
        } catch (failure: IllegalArgumentException) {
            throw ApiException(failure.message ?: "The candidate is not an allowed Tailscale address.")
        }
        val pin = secureStore.pinnedServerIdentity() ?: bootstrapPinnedServerIdentity()
        val nonce = newMigrationNonce()
        val response = request(
            target.baseUrl,
            "/v1/jarvis/identity/challenge",
            "POST",
            JSONObject().put("nonce", nonce).put("target_origin", target.origin),
            token = null,
        )
        val fields = listOf("protocol", "nonce", "target_origin", "server_public_key", "server_fingerprint")
            .associateWith { response.requiredString(it) }
        val failure = ServerMigrationIdentity.verifyIdentityChallenge(
            pinned = pin,
            expectedNonce = nonce,
            expectedOrigin = target.origin,
            protocol = fields.getValue("protocol"),
            responseNonce = fields.getValue("nonce"),
            responseOrigin = fields.getValue("target_origin"),
            serverPublicKeyBase64 = fields.getValue("server_public_key"),
            serverFingerprint = fields.getValue("server_fingerprint"),
            signatureBase64 = response.requiredString("signature"),
        )
        if (failure != null) {
            throw ApiException("The candidate host failed pinned Mac identity verification (" + failure.name + ").")
        }
        secureStore.updateBaseUrlAfterPinnedIdentityVerification(
            value = target.baseUrl,
            serverPublicKeyDer = pin.publicKeyDer,
            serverFingerprint = pin.fingerprint,
        )
        return target.baseUrl
    }

    private fun newMigrationNonce(): String {
        val bytes = ByteArray(32)
        java.security.SecureRandom().nextBytes(bytes)
        return Base64.getUrlEncoder().withoutPadding().encodeToString(bytes)
    }

    fun getTasks(state: String): List<JarvisTask> {
        val base = requireBaseUrl()
        val query = "?state=" + URLEncoder.encode(state, "UTF-8")
        val json = request(
            base, "/v1/jarvis/tasks$query", "GET", null, pairedToken(),
            connectTimeoutMs = 3_000, readTimeoutMs = 8_000, allowLocalWifi = true,
        )
        val tasks = json.requiredArrayOf("tasks").map { task ->
            val id = task.requiredString("id", "task_id")
            JarvisTask(
                id = id,
                title = task.optString("title").ifBlank {
                    task.optString("task").ifBlank { task.optString("objective").ifBlank { "Task " + id.take(8) } }
                },
                state = task.optString("state", task.optString("status", "unknown")),
                currentStep = task.optString("current_step", ""),
                updatedAt = task.optString("updated_at", task.optString("created_at", "")),
                progress = if (task.has("progress") && !task.isNull("progress")) task.optInt("progress") else null,
                lastEvent = task.optString("last_event", ""),
                summary = task.optString("summary", "").takeUnless { it == "null" }.orEmpty(),
            )
        }
        if (BuildConfig.DEBUG) {
            val idPrefixes = tasks.take(5).joinToString(",") { it.id.take(8) }
            Log.i("JarvisTasks", "event=mac_task_list_received state=$state count=${tasks.size} id_prefixes=$idPrefixes")
        }
        return tasks
    }

    fun getGoals(): List<GoalSnapshot> {
        val json = request(
            requireBaseUrl(), "/v1/jarvis/goals", "GET", null, pairedToken(),
            connectTimeoutMs = 3_000, readTimeoutMs = 8_000, allowLocalWifi = true,
        )
        return GoalApiParser.parseGoalList(json)
    }

    fun createGoal(
        idempotencyKey: String,
        title: String,
        objective: String,
        deadlineAt: String,
    ): GoalSnapshot {
        if (!idempotencyKey.matches(Regex("[A-Za-z0-9._~-]{16,128}"))) throw ApiException("This goal could not be identified safely.")
        val cleanTitle = title.trim().takeIf { it.isNotBlank() && it.length <= 96 }
            ?: throw ApiException("Add a short title for this goal.")
        val cleanObjective = objective.trim().takeIf { it.isNotBlank() && it.length <= 20_000 }
            ?: throw ApiException("Describe what you want completed.")
        runCatching { OffsetDateTime.parse(deadlineAt) }.getOrElse { throw ApiException("Choose a valid goal deadline.") }
        val body = JSONObject()
            .put("idempotency_key", idempotencyKey)
            .put("title", cleanTitle)
            .put("objective", cleanObjective)
            .put("deadline_at", deadlineAt)
        val json = request(requireBaseUrl(), "/v1/jarvis/goals", "POST", body, pairedToken(), allowLocalWifi = true)
        return GoalApiParser.parseGoalResponse(json)
    }

    fun getGoal(goalId: String): GoalSnapshot {
        validateGoalId(goalId)
        val json = request(
            requireBaseUrl(), "/v1/jarvis/goals/${pathSegment(goalId)}", "GET", null,
            pairedToken(), allowLocalWifi = true,
        )
        return GoalApiParser.parseGoalResponse(json)
    }

    fun getGoalEvents(goalId: String, afterSequence: Long = 0L, limit: Int = 100): List<GoalProgressEvent> {
        validateGoalId(goalId)
        if (afterSequence < 0 || limit !in 1..200) throw ApiException("The goal progress cursor is invalid.")
        val query = "?after_seq=$afterSequence&limit=$limit"
        val json = request(
            requireBaseUrl(), "/v1/jarvis/goals/${pathSegment(goalId)}/events$query", "GET", null,
            pairedToken(), allowLocalWifi = true,
        )
        return GoalApiParser.parseEventList(json)
    }

    fun cancelGoal(goalId: String): GoalSnapshot {
        validateGoalId(goalId)
        val json = request(
            requireBaseUrl(), "/v1/jarvis/goals/${pathSegment(goalId)}/cancel", "POST", JSONObject(),
            pairedToken(), allowLocalWifi = true,
        )
        return GoalApiParser.parseGoalResponse(json)
    }

    fun resumeGoal(goalId: String, eventId: String, confirmedState: Boolean = false): GoalSnapshot {
        validateGoalId(goalId)
        if (!eventId.matches(Regex("[A-Za-z0-9_.:-]{1,120}"))) throw ApiException("The goal resume request is invalid.")
        val json = request(
            requireBaseUrl(), "/v1/jarvis/goals/${pathSegment(goalId)}/resume", "POST",
            goalResumeRequestBody(eventId, confirmedState), pairedToken(), allowLocalWifi = true,
        )
        return GoalApiParser.parseGoalResponse(json)
    }

    /** Resolves a goal's bound approval only after the supervisor decision was submitted separately. */
    fun resolveGoalApproval(goalId: String, approvalId: String): GoalSnapshot = resolveGoalApprovalForProfile(
        goalId, approvalId, secureStore.requestProfileSnapshot() ?: throw ApiException("The paired profile is unavailable."),
    )

    internal fun resolveGoalApprovalForProfile(goalId: String, approvalId: String, profile: SecureStore.RequestProfileSnapshot): GoalSnapshot {
        validateGoalId(goalId)
        if (!approvalId.matches(Regex("[0-9a-f]{32}"))) throw ApiException("The approval identity is invalid.")
        val eventId = "goal-approval-$approvalId"
        val json = request(
            profile.baseUrl,
            "/v1/jarvis/goals/${pathSegment(goalId)}/approvals/${pathSegment(approvalId)}/resolve",
            "POST",
            JSONObject().put("event_id", eventId),
            profile.bearerToken,
            allowLocalWifi = true,
            expectedRequestProfile = profile,
        )
        return GoalApiParser.parseGoalResponse(json)
    }

    private fun validateGoalId(value: String) {
        if (!value.matches(Regex("[0-9a-f]{32}"))) throw ApiException("The goal identity is invalid.")
    }

    private fun pairedToken(): String = secureStore.token()?.takeIf { it.isNotBlank() }
        ?: throw ApiException("This phone is not paired with the Mac. Open Settings and check the connection.", 401)

    fun getApprovals(): List<Approval> {
        val base = requireBaseUrl()
        val json = request(base, "/v1/jarvis/approvals/pending", "GET", null, secureStore.token(), allowLocalWifi = true)
        return json.requiredArrayOf("approvals").map(::parseApproval)
    }

    /** Reads supervisor approvals and verifies full development-plan details before the UI can display them. */
    fun getApprovalReviews(): List<Pair<Approval, ApprovalReview>> {
        val base = requireBaseUrl()
        val json = request(base, "/v1/jarvis/approvals/pending", "GET", null, secureStore.token(), allowLocalWifi = true)
        return json.requiredArrayOf("approvals").map { item ->
            val approval = parseApproval(item)
            approval to parseSupervisorApprovalReview(item.toKotlinMap(), approval)
        }
    }

    fun getApproval(approvalId: String, connectTimeoutMs: Int = 10_000, readTimeoutMs: Int = 25_000): Approval {
        val base = requireBaseUrl()
        val json = request(
            base,
            "/v1/jarvis/approvals/" + pathSegment(approvalId),
            "GET",
            null,
            secureStore.token(),
            connectTimeoutMs = connectTimeoutMs,
            readTimeoutMs = readTimeoutMs,
            allowLocalWifi = true,
        )
        return parseApproval(json.optJSONObject("approval") ?: json)
    }

    /** Push supplies only an opaque ID. Fetch against the exact profile captured at receipt. */
    internal fun getNotificationApproval(approvalId: String, profile: SecureStore.RequestProfileSnapshot): Approval =
        readNotificationApproval(approvalId, profile).first

    internal fun getNotificationApprovalReview(approvalId: String, profile: SecureStore.RequestProfileSnapshot): Pair<Approval, ApprovalReview> {
        val (approval, record) = readNotificationApproval(approvalId, profile)
        return approval to parseSupervisorApprovalReview(record.toKotlinMap(), approval)
    }

    private fun readNotificationApproval(approvalId: String, profile: SecureStore.RequestProfileSnapshot): Pair<Approval, JSONObject> {
        require(approvalId.matches(Regex("[0-9a-f]{32}")))
        val json = request(
            profile.baseUrl, "/v1/jarvis/approvals/" + pathSegment(approvalId), "GET", null, profile.bearerToken,
            connectTimeoutMs = 5_000, readTimeoutMs = 8_000, allowLocalWifi = true, expectedRequestProfile = profile,
        )
        val record = json.optJSONObject("approval") ?: json
        if (record.opt("status") !is String) throw ApiException("Approval response has no authoritative status.")
        val approval = parseApproval(record)
        if (approval.id != approvalId) throw ApiException("Approval response identity did not match the notification.")
        return approval to record
    }

    private fun parseApproval(item: JSONObject): Approval {
        val arguments = item.opt("canonical_arguments")
            ?: item.opt("arguments")
            ?: item.opt("parameters_summary")
            ?: throw ApiException("Approval response is missing canonical arguments.")
        val parsed = Approval(
            id = item.requiredString("id", "request_id"),
            taskId = item.optString("task_id", ""),
            operation = item.requiredString("operation", "action_type"),
            targetResource = item.requiredString("target_resource", "target"),
            reason = item.optString("reason", item.optString("description", "")),
            risk = item.optString("risk", item.optString("tier", "unspecified")),
            operationDigest = item.requiredString("operation_digest", "expected_operation_digest"),
            createdAt = item.optString("created_at", ""),
            expiresAt = item.optString("expires_at", ""),
            parametersSummary = if (arguments is String) arguments else arguments.toString(),
            status = item.optString("status", "PENDING").uppercase(),
            goalAction = GoalApiParser.parseGoalAction(item.optJSONObject("goal_action")),
            bookingDetails = GoalApiParser.parseBookingDetails(item.optJSONObject("booking_details")),
        )
        val business = runCatching { com.jarvis.companion.revenue.RevenueContract.approval(item.optJSONObject("revenue_details"), parsed) }
        return parsed.copy(
            revenueDetails = business.getOrNull(),
            revenueReviewError = business.exceptionOrNull()?.message.orEmpty(),
        )
    }

    internal fun revenueDashboard(profile: SecureStore.RequestProfileSnapshot): com.jarvis.companion.revenue.RevenueDashboard {
        val result = revenueRequest(profile, "/dashboard", "GET")
        return com.jarvis.companion.revenue.RevenueContract.dashboard(result, profile.deviceId)
    }

    internal fun revenueEntity(kind: com.jarvis.companion.revenue.RevenueKind, id: String, profile: SecureStore.RequestProfileSnapshot): com.jarvis.companion.revenue.RevenueEntity {
        com.jarvis.companion.revenue.RevenueContract.id(id)
        return com.jarvis.companion.revenue.RevenueContract.entity(kind, revenueRequest(profile, "/${kind.resource}/$id", "GET"), id)
    }

    internal fun revenueRequestChanges(kind: com.jarvis.companion.revenue.RevenueKind, id: String, revision: Long, payloadDigest: String, reason: String, profile: SecureStore.RequestProfileSnapshot): com.jarvis.companion.revenue.RevenueEntity {
        require(kind in setOf(com.jarvis.companion.revenue.RevenueKind.PROPOSAL, com.jarvis.companion.revenue.RevenueKind.DELIVERY))
        com.jarvis.companion.revenue.RevenueContract.id(id)
        com.jarvis.companion.revenue.RevenueContract.digest(payloadDigest)
        require(revision > 0)
        com.jarvis.companion.revenue.RevenueContract.changeReason(reason)
        val body = JSONObject().put("expected_revision", revision).put("expected_payload_digest", payloadDigest).put("reason", reason)
        val result = revenueRequest(profile, "/${kind.resource}/$id/request-changes", "POST", body)
        return com.jarvis.companion.revenue.RevenueContract.entity(kind, result, id)
    }

    internal fun cancelRevenueJob(id: String, profile: SecureStore.RequestProfileSnapshot): com.jarvis.companion.revenue.RevenueEntity {
        com.jarvis.companion.revenue.RevenueContract.id(id)
        return com.jarvis.companion.revenue.RevenueContract.entity(com.jarvis.companion.revenue.RevenueKind.JOB, revenueRequest(profile, "/jobs/$id/cancel", "POST", JSONObject()), id)
    }

    private fun revenueRequest(profile: SecureStore.RequestProfileSnapshot, path: String, method: String, body: JSONObject? = null): JSONObject {
        val route = "/v1/jarvis/revenue" + path
        val supplied = body?.let { JSONObject(it.toString()).put("requester_device_id", profile.deviceId) }
        if (supplied != null) {
            // The same exact mutation retains one key across uncertain responses/reconnects.
            val bound = JSONObject().put("base", profile.baseUrl).put("server", profile.serverFingerprint)
                .put("device", profile.deviceId).put("path", path).put("body", supplied)
            supplied.put("idempotency_key", "android-revenue-" + com.jarvis.companion.revenue.RevenueContract.sha256(com.jarvis.companion.revenue.RevenueContract.canonical(bound)))
        }
        return request(profile.baseUrl, if (method == "GET") "$route?requester_device_id=${pathSegment(profile.deviceId)}" else route,
            method, supplied, profile.bearerToken, connectTimeoutMs = 5_000, readTimeoutMs = 12_000,
            allowLocalWifi = true, expectedRequestProfile = profile, maxResponseBytes = 2 * 1024 * 1024)
    }

    internal fun registerFcmToken(registrationToken: String, profile: SecureStore.RequestProfileSnapshot) {
        require(registrationToken.isNotBlank() && registrationToken.length <= 4096)
        val body = JSONObject().put("token", registrationToken)
        request(
            profile.baseUrl,
            "/v1/jarvis/devices/fcm-token",
            "POST",
            body,
            profile.bearerToken,
            allowLocalWifi = true,
            connectTimeoutMs = 5_000,
            readTimeoutMs = 8_000,
            expectedRequestProfile = profile,
        )
    }

    internal fun unregisterFcmToken(profile: SecureStore.RequestProfileSnapshot) {
        request(
            profile.baseUrl,
            "/v1/jarvis/devices/fcm-token",
            "DELETE",
            null,
            profile.bearerToken,
            allowLocalWifi = true,
            connectTimeoutMs = 5_000,
            readTimeoutMs = 8_000,
            expectedRequestProfile = profile,
        )
    }

    fun getTaskDetail(taskId: String): TaskDetail = fetchTaskDetail(taskId)

    internal fun getNotificationTaskDetail(taskId: String, profile: SecureStore.RequestProfileSnapshot): TaskDetail {
        require(taskId.matches(Regex("[0-9a-f]{32}")))
        return fetchTaskDetail(taskId, profile)
    }

    private fun fetchTaskDetail(taskId: String, profile: SecureStore.RequestProfileSnapshot? = null): TaskDetail {
        val base = profile?.baseUrl ?: requireBaseUrl()
        val json = request(base, "/v1/jarvis/tasks/${pathSegment(taskId)}", "GET", null, profile?.bearerToken ?: secureStore.token(),
            allowLocalWifi = true, connectTimeoutMs = if (profile != null) 5_000 else 10_000,
            readTimeoutMs = if (profile != null) 8_000 else 25_000, expectedRequestProfile = profile)
        val taskJson = json.optJSONObject("task") ?: json
        val id = taskJson.requiredString("id", "task_id")
        if (profile != null && id != taskId) throw ApiException("Task response identity did not match the notification.")
        val task = JarvisTask(
            id = id,
            title = taskJson.optString("title").ifBlank {
                taskJson.optString("objective").ifBlank { "Task " + id.take(8) }
            },
            state = taskJson.optString("state", taskJson.optString("status", "unknown")),
            currentStep = taskJson.optString("current_step", ""),
            updatedAt = taskJson.optString("updated_at", taskJson.optString("created_at", "")),
            progress = if (taskJson.has("progress") && !taskJson.isNull("progress")) taskJson.optInt("progress") else null,
            lastEvent = taskJson.optString("last_event", ""),
            summary = taskJson.optString("summary", json.optString("summary", ""))
                .takeUnless { it == "null" }.orEmpty(),
        )
        val events = json.optionalArrayOf("events").mapIndexed { index, event ->
            val payload = event.optJSONObject("payload")
            val details = listOf(
                payload?.optString("to")?.takeIf { !it.isNullOrBlank() }?.let { "State: " + it },
                payload?.optString("step")?.takeIf { !it.isNullOrBlank() }?.let { "Step: " + it },
                payload?.optString("operation")?.takeIf { !it.isNullOrBlank() }?.let { "Operation: " + it },
                payload?.optString("target")?.takeIf { !it.isNullOrBlank() }?.let { "Target: " + it },
                payload?.optString("reason")?.takeIf { !it.isNullOrBlank() }?.let { "Reason: " + it },
            ).filterNotNull().joinToString("\n")
            val eventType = event.optString("event_type", event.optString("state", event.optString("type", "event")))
            val fallbackLabel = eventType
                .substringAfterLast('.')
                .replace('_', ' ')
                .replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }
            TaskEvent(
                id = event.optString("seq", event.optString("id", "event-$index")),
                at = event.optString("at", event.optString("created_at", "")),
                state = event.optString("label").ifBlank { fallbackLabel },
                message = event.optString("message").ifBlank {
                    event.optString("description").ifBlank { details.ifBlank { "Event recorded." } }
                },
                toolName = event.optString("tool_name", payload?.optString("tool_name", "") ?: ""),
                durationMs = if (event.has("duration_ms") && !event.isNull("duration_ms")) event.optLong("duration_ms") else null,
            )
        }
        return TaskDetail(task, events)
    }

    /** Lists only archives already associated with this authenticated device's completed task. */
    fun getTaskArtifacts(taskId: String, traceId: String? = null): List<TaskArtifact> {
        require(taskId.matches(Regex("[0-9a-f]{32}")))
        val token = secureStore.token()?.takeIf { it.isNotBlank() }
            ?: throw ApiException("This phone is not paired with the Mac.", 401)
        val json = request(
            requireBaseUrl(), "/v1/jarvis/tasks/${pathSegment(taskId)}/artifacts", "GET", null,
            token, connectTimeoutMs = 10_000, readTimeoutMs = 25_000, allowLocalWifi = true,
            traceId = traceId,
        )
        return json.requiredArrayOf("artifacts").map { item ->
            val artifactId = item.requiredString("artifact_id")
            val fileName = item.requiredString("file_name")
            val size = item.optLong("size_bytes", -1)
            val archiveDigest = item.requiredString("archive_sha256")
            val manifestDigest = item.requiredString("manifest_sha256")
            if (!artifactId.matches(Regex("[0-9a-f]{64}")) ||
                !fileName.matches(Regex("[A-Za-z0-9][A-Za-z0-9._-]{0,100}\\.zip")) ||
                size !in 1..5_242_880 ||
                !archiveDigest.matches(Regex("[0-9a-f]{64}")) ||
                !manifestDigest.matches(Regex("[0-9a-f]{64}"))
            ) throw ApiException("The Mac returned invalid project archive metadata.")
            TaskArtifact(
                taskId = taskId, artifactId = artifactId, fileName = fileName,
                sizeBytes = size, archiveSha256 = archiveDigest, manifestSha256 = manifestDigest,
                downloadPath = "/v1/jarvis/tasks/${pathSegment(taskId)}/artifacts/$artifactId/download",
            )
        }
    }

    /** Downloads an archive with the paired TLS identity, then verifies size and SHA-256 before returning bytes. */
    fun downloadTaskArtifact(artifact: TaskArtifact, traceId: String? = null): ByteArray {
        val startedNs = System.nanoTime()
        traceId?.let { PerformanceTrace.mark(it, "artifact_download_start") }
        require(artifact.taskId.matches(Regex("[0-9a-f]{32}")))
        require(artifact.artifactId.matches(Regex("[0-9a-f]{64}")))
        require(artifact.sizeBytes in 1..5_242_880)
        val token = secureStore.token()?.takeIf { it.isNotBlank() }
            ?: throw ApiException("This phone is not paired with the Mac.", 401)
        val base = requireBaseUrl()
        // The explicit test-relay preference is now a fallback, not a reason to bypass an
        // available pinned LAN gateway. Local USB remains the only mode that prefers ADB reverse.
        val baseIsLoopback = isLoopbackHost(runCatching { URI(base).host.orEmpty() }.getOrDefault(""))
        val explicitDebugUsb = BuildConfig.DEBUG && baseIsLoopback &&
            LinkSettings(context).mode == LinkMode.LOCAL_USB && loopbackEndpointReachable(base)
        val wifiPin = if (explicitDebugUsb) null else runCatching { secureStore.localGatewayPin() }.getOrNull()
        if (shouldFailClosedLoopbackBearer(
                baseIsLoopback = baseIsLoopback,
                bearerPresent = true,
                explicitDebugUsb = explicitDebugUsb,
                pinnedHttpsEndpointAvailable = false,
            ) && wifiPin == null
        ) {
            throw ApiException("No pinned HTTPS gateway is available. Refusing an unpinned localhost artifact request.")
        }
        if (wifiPin != null && !LocalGatewayDiscovery.localNetworkPermissionGranted(context)) {
            throw ApiException("Allow local network access for Thozha, then scan the Mac QR again.")
        }
        val wifiCandidate = if (explicitDebugUsb) null else wifiPin?.let { pin ->
            endpointFromSignedAddress(pin) ?: LocalGatewayDiscovery.discoverOrWait(context, pin)
        }
        val wifiEndpoint = selectLocalGatewayEndpoint(
            loopbackReachable = explicitDebugUsb,
            cachedOrDiscovered = wifiCandidate,
            allowCleartextLoopback = explicitDebugUsb,
        )
        if (shouldFailClosedLoopbackBearer(
                baseIsLoopback = baseIsLoopback,
                bearerPresent = true,
                explicitDebugUsb = explicitDebugUsb,
                pinnedHttpsEndpointAvailable = wifiEndpoint != null,
            )
        ) {
            throw ApiException("The pinned Mac HTTPS gateway is unavailable. Refusing an unpinned localhost artifact request.")
        }
        val effectiveBase = wifiEndpoint?.httpsBaseUrl() ?: base
        val connection = (URL(effectiveBase + artifact.downloadPath).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            instanceFollowRedirects = false
            connectTimeout = 10_000
            readTimeout = 60_000
            setRequestProperty("Accept", "application/zip")
            setRequestProperty("X-Jarvis-Client", "android-companion/0.1")
            if (traceId != null && traceId.matches(Regex("[0-9a-f]{12}"))) {
                setRequestProperty("X-Jarvis-Trace-ID", traceId)
            }
            setRequestProperty("Authorization", "Bearer $token")
        }
        if (wifiPin != null && wifiEndpoint != null) {
            val tls = connection as? javax.net.ssl.HttpsURLConnection
                ?: throw ApiException("The discovered Mac gateway did not use HTTPS.")
            LocalGatewayTls.configure(tls, wifiPin)
        }
        try {
            val status = connection.responseCode
            if (status !in 200..299) {
                val detail = connection.errorStream?.bufferedReader()?.use { it.readText() }.orEmpty()
                val message = runCatching { JSONObject(detail).optString("detail", "HTTP $status") }.getOrDefault("HTTP $status")
                throw ApiException(message.take(240), status)
            }
            if (connection.getHeaderField("X-Content-SHA256") != artifact.archiveSha256) {
                throw ApiException("The project archive identity changed during download.")
            }
            val declaredLength = connection.contentLengthLong
            if (declaredLength != artifact.sizeBytes) throw ApiException("The project archive size did not match its listing.")
            val transferStartedNs = System.nanoTime()
            val data = connection.inputStream.use { input ->
                val output = java.io.ByteArrayOutputStream(artifact.sizeBytes.toInt())
                val buffer = ByteArray(32 * 1024)
                var total = 0
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    total += count
                    if (total > 5_242_880 || total > artifact.sizeBytes) throw ApiException("The project archive exceeded its verified size.")
                    output.write(buffer, 0, count)
                }
                output.toByteArray()
            }
            val digest = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }
            if (data.size.toLong() != artifact.sizeBytes || digest != artifact.archiveSha256) {
                throw ApiException("The downloaded project archive failed its SHA-256 check.")
            }
            traceId?.let {
                PerformanceTrace.mark(it, "artifact_download_verified", java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - transferStartedNs), "bytes=${data.size}")
            }
            return data
        } catch (error: ApiException) {
            throw error
        } catch (error: Exception) {
            throw ApiException(error.message ?: "The project archive could not be downloaded safely.")
        } finally {
            traceId?.let {
                PerformanceTrace.mark(it, "artifact_download_finished", java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startedNs))
            }
            connection.disconnect()
        }
    }

    fun decide(approval: Approval, decision: String, continuationObjective: String? = null): JSONObject =
        decideForProfile(approval, decision, continuationObjective, secureStore.requestProfileSnapshot() ?: throw ApiException("The paired profile is unavailable."))

    internal fun decideForProfile(approval: Approval, decision: String, continuationObjective: String?, profile: SecureStore.RequestProfileSnapshot): JSONObject {
        require(decision == "approve" || decision == "reject")
        val body = JSONObject()
            .put("decision", decision)
            .put("task_id", approval.taskId)
            .put("expected_operation_digest", approval.operationDigest)
            .put("requester_device_id", profile.deviceId)
            .put("idempotency_key", secureStore.decisionIdempotencyKey(approval.id, approval.operationDigest, decision))
        if (decision == "approve" && !continuationObjective.isNullOrBlank()) {
            body.put("continuation_objective", continuationObjective.trim())
        }
        val result = request(
            profile.baseUrl,
            "/v1/jarvis/approvals/" + pathSegment(approval.id) + "/decision",
            "POST",
            body,
            profile.bearerToken,
            readTimeoutMs = if (decision == "approve" && !continuationObjective.isNullOrBlank()) 960_000 else 25_000,
            allowLocalWifi = true,
            expectedRequestProfile = profile,
        )
        secureStore.withCurrentRequestProfile(profile) { secureStore.clearDecisionIdempotencyKey(approval.id, approval.operationDigest, decision) }
        return result
    }

    private fun requireBaseUrl(): String {
        val value = secureStore.baseUrl()
        if (value.isBlank()) throw ApiException("Pair Jarvis with this Mac first.")
        val uri = try { URI(value.trim().trimEnd('/')) } catch (_: Exception) {
            throw ApiException("The saved Jarvis server URL is invalid.")
        }
        val gatewayPin = secureStore.localGatewayPin()
        val savedIsPinnedLocalGateway = isPinnedLocalGatewayBase(uri, gatewayPin)
        val validatedSavedBase = when {
            isLoopbackHost(uri.host.orEmpty()) -> validateBaseUrl(value)
            savedIsPinnedLocalGateway -> uri.toString().trimEnd('/')
            secureStore.pinnedServerIdentity() == null -> throw ApiException(
                "This server URL has no pinned Mac identity. Reconnect over USB and verify it first."
            )
            else -> try {
                ServerMigrationIdentity.validateTailscaleTarget(value).baseUrl
            } catch (failure: IllegalArgumentException) {
                throw ApiException(failure.message ?: "The saved Jarvis server URL is outside the pinned Tailscale range.")
            }
        }

        val pairedCredentialPresent = !secureStore.token().isNullOrBlank() &&
            secureStore.deviceId().matches(Regex("[0-9a-f]{32}")) &&
            secureStore.pinnedServerIdentity() != null
        val localUsbSelected = BuildConfig.DEBUG && LinkSettings(context).mode == LinkMode.LOCAL_USB
        val savedBaseIsLoopback = isLoopbackHost(runCatching { URI(validatedSavedBase).host.orEmpty() }.getOrDefault(""))
        val canUseUsb = localUsbSelected && pairedCredentialPresent
        val savedLoopbackReachable = canUseUsb && savedBaseIsLoopback && loopbackEndpointReachable(validatedSavedBase)
        val selectedBase = selectCompanionApiBaseUrl(
            savedBaseUrl = validatedSavedBase,
            localUsbSelected = localUsbSelected,
            savedBaseIsPinnedLocalGateway = savedIsPinnedLocalGateway,
            savedBaseIsLoopback = savedBaseIsLoopback,
            pairedCredentialPresent = pairedCredentialPresent,
            usbReverseReachable = canUseUsb && !savedLoopbackReachable &&
                (savedBaseIsLoopback || savedIsPinnedLocalGateway) &&
                validatedSavedBase != USB_REVERSE_API_BASE_URL && loopbackEndpointReachable(USB_REVERSE_API_BASE_URL),
            savedLoopbackReachable = savedLoopbackReachable,
        )
        if (savedLoopbackReachable || (canUseUsb && selectedBase != validatedSavedBase)) {
            Log.i("JarvisWifi", "event=api_transport_selected route=usb mode=local_usb")
        }
        return selectedBase
    }

    private fun requireLoopbackBaseUrl(): String {
        val value = secureStore.baseUrl()
        if (value.isBlank()) throw ApiException("Pair this phone with the Mac before sending a request.")
        return requireBaseUrl()
    }

    private fun isPinnedLocalGatewayBase(uri: URI, pin: LocalGatewayPin?): Boolean {
        if (pin == null || pin.address.isNullOrBlank()) return false
        val host = uri.host?.lowercase().orEmpty()
        val port = uri.port.takeIf { it in 1..65535 } ?: if (uri.scheme.equals("https", true)) 443 else 80
        return uri.scheme.equals("https", true) && host == pin.hostname && port == pin.port &&
            uri.userInfo == null && uri.query == null && uri.fragment == null &&
            (uri.path.isNullOrBlank() || uri.path == "/")
    }

    private fun validateBaseUrl(value: String): String {
        val uri = try { URI(value.trim().trimEnd('/')) } catch (_: Exception) { throw ApiException("Enter a valid private server URL.") }
        val scheme = uri.scheme?.lowercase().orEmpty()
        val host = uri.host?.lowercase().orEmpty()
        if (uri.userInfo != null || uri.query != null || uri.fragment != null || host.isBlank() ||
            (!uri.path.isNullOrBlank() && uri.path != "/")
        ) {
            throw ApiException("The invitation server URL is malformed.")
        }
        if (scheme != "http" && scheme != "https") throw ApiException("The invitation must use HTTP or HTTPS.")
        if (!isLoopbackHost(host)) {
            throw ApiException("This build accepts only USB-reverse localhost invitations. LAN, public, VPN, and tunnel hosts are blocked.")
        }
        return uri.toString().trimEnd('/')
    }

    private fun isLoopbackHost(host: String): Boolean {
        val normalized = host.removePrefix("[").removeSuffix("]").lowercase()
        return normalized == "localhost" || normalized == "127.0.0.1"
    }

    /** Detect the already-forwarded USB endpoint quickly so optional Wi-Fi discovery stays off the hot path. */
    private fun loopbackEndpointReachable(base: String): Boolean = runCatching {
        val uri = URI(base)
        if (!isLoopbackHost(uri.host.orEmpty())) return false
        val port = uri.port.takeIf { it in 1..65535 } ?: if (uri.scheme.equals("https", ignoreCase = true)) 443 else 80
        Socket().use { socket ->
            socket.connect(InetSocketAddress(uri.host, port), 120)
            true
        }
    }.getOrDefault(false)

    private fun pathSegment(value: String): String = URLEncoder.encode(value, "UTF-8").replace("+", "%20")

    private fun request(
        base: String,
        path: String,
        method: String,
        body: JSONObject?,
        token: String?,
        connectTimeoutMs: Int = 10_000,
        readTimeoutMs: Int = 25_000,
        allowLocalWifi: Boolean = false,
        localGatewayPin: LocalGatewayPin? = null,
        traceId: String? = null,
        expectedRequestProfile: SecureStore.RequestProfileSnapshot? = null,
        maxResponseBytes: Int? = null,
    ): JSONObject {
        val requestStartedNs = System.nanoTime()
        val requestProfile = if (!token.isNullOrBlank()) {
            expectedRequestProfile ?: secureStore.requestProfileSnapshot()
                ?: throw ApiException("The active Mac pairing is incomplete. Reconnect to the selected server.")
        } else null
        val alternateUsbBase = if (BuildConfig.DEBUG && LinkSettings(context).mode == LinkMode.LOCAL_USB) {
            USB_REVERSE_API_BASE_URL
        } else null
        if (requestProfile != null && !requestProfile.matchesRequest(base, token.orEmpty(), alternateUsbBase)) {
            throw ApiException("The active Mac profile changed before this request started. Retry on the selected server.")
        }
        val baseHost = runCatching { URI(base).host.orEmpty() }.getOrDefault("")
        val baseIsLoopback = isLoopbackHost(baseHost)
        val usbLoopbackSelected = BuildConfig.DEBUG && localGatewayPin == null &&
            LinkSettings(context).mode == LinkMode.LOCAL_USB &&
            baseIsLoopback &&
            loopbackEndpointReachable(base)
        val wifiPin = localGatewayPin ?: if (allowLocalWifi && requestProfile != null && !usbLoopbackSelected) {
            requestProfile.localGatewayPin
        } else null
        if (wifiPin != null && !LocalGatewayDiscovery.localNetworkPermissionGranted(context)) {
            throw ApiException("Allow local network access for Thozha, then scan the Mac QR again.")
        }
        val discoveryStartedNs = System.nanoTime()
        // A reachable localhost port may belong to another app. It is allowed to
        // win routing only for the explicit debug-only Local USB/ADB-reverse mode.
        val loopbackReady = usbLoopbackSelected
        val wifiCandidate = if (usbLoopbackSelected) null else wifiPin?.let { pin ->
            if (localGatewayPin != null) endpointFromSignedAddress(pin)
            else LocalGatewayDiscovery.discoverOrWait(context, pin)
        }
        val wifiEndpoint = selectLocalGatewayEndpoint(
            loopbackReachable = loopbackReady,
            cachedOrDiscovered = wifiCandidate,
            allowCleartextLoopback = usbLoopbackSelected,
        )
        if (shouldFailClosedLoopbackBearer(
                baseIsLoopback = baseIsLoopback,
                bearerPresent = !token.isNullOrBlank(),
                explicitDebugUsb = usbLoopbackSelected,
                pinnedHttpsEndpointAvailable = wifiEndpoint != null,
            )
        ) {
            throw ApiException(
                "The paired Mac route is unavailable.",
                transportUnavailable = true,
            )
        }
        val parsedBase = runCatching { URI(base) }.getOrNull()
        if (parsedBase != null && wifiPin != null && parsedBase.host.equals(wifiPin.hostname, ignoreCase = true) &&
            wifiEndpoint == null
        ) {
            throw ApiException("The signed local Mac address is unavailable.", transportUnavailable = true)
        }
        if (traceId != null) {
            PerformanceTrace.mark(
                traceId,
                "gateway_discovery_checked",
                java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - discoveryStartedNs),
                "wifi_cached=${wifiEndpoint != null}",
            )
        }
        val effectiveBase = wifiEndpoint?.httpsBaseUrl() ?: base
        var wifiPhase = "url"
        val connection = (URL(effectiveBase + path).openConnection() as HttpURLConnection).apply {
            requestMethod = method
            instanceFollowRedirects = false
            connectTimeout = connectTimeoutMs
            readTimeout = readTimeoutMs
            setRequestProperty("Accept", "application/json")
            setRequestProperty("X-Jarvis-Client", "android-companion/0.1")
            if (traceId != null && traceId.matches(Regex("[0-9a-f]{12}"))) {
                setRequestProperty("X-Jarvis-Trace-ID", traceId)
            }
            if (body != null) {
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
            }
            if (requestProfile != null) setRequestProperty("Authorization", "Bearer ${requestProfile.bearerToken}")
            else if (!token.isNullOrBlank()) setRequestProperty("Authorization", "Bearer $token")
        }
        if (wifiPin != null && wifiEndpoint != null) {
            val tls = connection as? javax.net.ssl.HttpsURLConnection
                ?: throw ApiException("The discovered Mac gateway did not use HTTPS.")
            wifiPhase = "tls_configure"
            LocalGatewayTls.configure(tls, wifiPin)
            wifiPhase = "tls_configured"
        }
        try {
            val startNetworkRequest = {
                connection.connect()
                if (body != null) {
                    wifiPhase = "write_body"
                    connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
                }
            }
            if (requestProfile != null) {
                // Active-profile mutations share this lock. A stale DNS/TLS preparation cannot
                // send after profile activation; once connect/write starts, this immutable request
                // remains bound to exactly one host, bearer and certificate pin.
                secureStore.withCurrentRequestProfile(requestProfile, startNetworkRequest)
            } else {
                startNetworkRequest()
            }
            wifiPhase = "response"
            val status = connection.responseCode
            val stream = if (status in 200..299) connection.inputStream else connection.errorStream
            val text = if (maxResponseBytes == null) stream?.bufferedReader()?.use { it.readText() }.orEmpty() else stream?.use { input ->
                val output = java.io.ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    if (output.size() + count > maxResponseBytes) throw ApiException("The business response exceeded its safe size limit.")
                    output.write(buffer, 0, count)
                }
                output.toString("UTF-8")
            }.orEmpty()
            if (requestProfile != null && !secureStore.isCurrentProfileGeneration(requestProfile.generation)) {
                throw ApiException("The active Mac profile changed during this request. The old server response was discarded.")
            }
            if (traceId != null && traceId.matches(Regex("[0-9a-f]{12}"))) {
                val serverTrace = connection.getHeaderField("X-Jarvis-Trace-ID")
                if (serverTrace == traceId) {
                    val backendMs = connection.getHeaderField("X-Jarvis-Backend-Duration-Ms")?.toDoubleOrNull()
                    val serverWallMs = connection.getHeaderField("X-Jarvis-Server-Wall-Ms")?.toLongOrNull()
                    val detail = listOfNotNull(
                        "status=$status",
                        backendMs?.let { "backend_ms=${"%.3f".format(java.util.Locale.US, it)}" },
                        serverWallMs?.let { "server_wall_ms=$it" },
                    ).joinToString(",")
                    PerformanceTrace.mark(
                        traceId,
                        "http_response_received",
                        java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - requestStartedNs),
                        detail,
                    )
                }
            }
            if (status in 300..399) {
                val redirect = ApiException("The server redirected this request. Check the private HTTPS URL.", status)
                if (requestProfile != null) secureStore.withCurrentRequestProfile(requestProfile) { throw redirect }
                throw redirect
            }
            if (status !in 200..299) {
                val message = runCatching {
                    JSONObject(text).optString("detail", JSONObject(text).optString("error", "HTTP $status"))
                        .replace(Regex("[\\u0000-\\u001f]"), " ")
                        .take(240)
                }.getOrDefault("HTTP $status")
                val serverError = ApiException(message, status)
                if (requestProfile != null) secureStore.withCurrentRequestProfile(requestProfile) { throw serverError }
                throw serverError
            }
            if (allowLocalWifi && !token.isNullOrBlank()) {
                val transport = when {
                    wifiEndpoint != null -> "wifi"
                    isLoopbackHost(runCatching { URI(base).host.orEmpty() }.getOrDefault("")) -> "usb"
                    else -> "tailscale"
                }
                if (requestProfile != null) {
                    secureStore.withCurrentRequestProfile(requestProfile) { secureStore.recordMacConnection(transport) }
                } else secureStore.recordMacConnection(transport)
                if (BuildConfig.DEBUG) {
                    val elapsedMs = java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - requestStartedNs)
                    Log.i("JarvisWifi", "request_success route=$transport status=$status elapsed_ms=$elapsedMs")
                }
            }
            val parsed = if (text.isBlank()) JSONObject() else JSONObject(text)
            return if (requestProfile != null) secureStore.withCurrentRequestProfile(requestProfile) { parsed } else parsed
        } catch (e: ApiException) {
            throw e
        } catch (e: SecureStore.StaleRequestProfileException) {
            throw ApiException("The active Mac profile changed before this request started. Retry on the selected server.")
        } catch (e: Exception) {
            if (BuildConfig.DEBUG && wifiEndpoint != null) {
                val chain = generateSequence(e as Throwable?) { it.cause }.take(5).toList()
                val causes = chain
                    .take(5)
                    .joinToString(">") { it.javaClass.simpleName.take(40) }
                val failureStage = classifyGatewayFailure(chain)
                Log.w("JarvisWifi", "request_failed route=signed_private_ip phase=$wifiPhase failure_stage=$failureStage causes=$causes")
            }
            val networkFailure = generateSequence(e as Throwable?) { it.cause }.take(5).any {
                it is java.io.IOException && it !is javax.net.ssl.SSLException
            }
            throw ApiException(
                e.message ?: "Could not reach Jarvis on the private network",
                transportUnavailable = networkFailure,
            )
        } finally {
            connection.disconnect()
        }
    }
}

internal fun classifyGatewayFailure(causes: List<Throwable>): String = when {
    causes.any { it is java.net.UnknownHostException } -> "dns_resolution"
    causes.any { it is java.net.ConnectException } -> "tcp_connect"
    causes.any { it is javax.net.ssl.SSLException || it is java.security.cert.CertificateException } -> "tls_validation_or_handshake"
    causes.any { it is java.net.SocketTimeoutException } -> "network_timeout"
    else -> "http_or_transport_io"
}

private fun JSONObject.toKotlinMap(): Map<String, Any?> = buildMap {
    val names = keys()
    while (names.hasNext()) {
        val name = names.next()
        put(name, opt(name).toKotlinValue())
    }
}

private fun Any?.toKotlinValue(): Any? = when (this) {
    is JSONObject -> toKotlinMap()
    is JSONArray -> (0 until length()).map { opt(it).toKotlinValue() }
    JSONObject.NULL -> null
    else -> this
}

internal fun parseSupervisorApprovalReview(item: Map<String, Any?>, approval: Approval): ApprovalReview {
    val plan = if (approval.operation == "mcp:jarvis_dev:approve_plan") {
        val canonical = (item["canonical_arguments"] as? Map<*, *>)
            ?: (item["arguments"] as? Map<*, *>)
            ?: throw ApiException("The pending development approval omitted its canonical plan.")
        @Suppress("UNCHECKED_CAST")
        val canonicalFields = canonical as Map<String, Any?>
        val planFields = (canonicalFields["plan"] as? Map<*, *>)
            ?: throw ApiException("The pending development approval omitted its complete plan.")
        @Suppress("UNCHECKED_CAST")
        val completePlanFields = (planFields as Map<String, Any?>).toMutableMap().apply {
            put(
                "plan_digest",
                (canonicalFields["plan_digest"] as? String)?.takeIf { it.isNotBlank() }
                    ?: throw ApiException("The pending development approval omitted its plan digest."),
            )
        }
        runCatching { DevelopmentPlanReview.fromMap(completePlanFields) }
            .getOrElse { throw ApiException("The pending development plan could not be verified.") }
    } else null
    val expiresAtMs = runCatching { OffsetDateTime.parse(approval.expiresAt).toInstant().toEpochMilli() }
        .getOrElse { throw ApiException("The pending approval has an invalid expiry.") }
    return runCatching {
        ApprovalReview(
            approvalId = approval.id,
            taskId = approval.taskId,
            operation = approval.operation,
            target = approval.targetResource,
            canonicalArgumentsDigest = approval.operationDigest,
            expiresAtUnixMs = expiresAtMs,
            redactedSummary = approval.reason.ifBlank { approval.parametersSummary },
            developmentPlan = plan,
        )
    }.getOrElse { throw ApiException("The pending approval details could not be verified.") }
}

internal fun linkTaskSummary(state: String, resultText: String?, summary: String?): String {
    fun useful(value: String?): String? = value?.trim()?.takeIf { it.isNotEmpty() && it != "null" }
    return useful(resultText) ?: useful(summary) ?: when (state.uppercase()) {
        "PLANNING", "RUNNING", "VERIFYING", "CREATED", "QUEUED" -> "Jarvis is processing this task."
        "WAITING_APPROVAL" -> "Jarvis is waiting for your approval."
        "COMPLETED" -> "Task completed, but the Mac returned no result text."
        "FAILED" -> "The task failed. Check Activity for the recorded error."
        else -> "Task status: ${state.uppercase()}"
    }
}

private fun JSONObject.requiredString(vararg keys: String): String {
    for (key in keys) {
        val value = optString(key, "")
        if (value.isNotBlank() && value != "null") return value
    }
    throw ApiException("Server response is missing ${keys.first()}.")
}

private fun JSONObject.requiredArrayOf(key: String): List<JSONObject> {
    val array = optJSONArray(key) ?: throw ApiException("Server response is missing " + key + ".")
    if ((0 until array.length()).any { array.optJSONObject(it) == null }) {
        throw ApiException("Server response contains an invalid " + key + " item.")
    }
    return (0 until array.length()).mapNotNull { array.optJSONObject(it) }
}

private fun JSONObject.optionalArrayOf(key: String): List<JSONObject> {
    val array = optJSONArray(key) ?: JSONArray()
    return (0 until array.length()).mapNotNull { array.optJSONObject(it) }
}

private fun JSONArray?.stringValues(limit: Int, maxLength: Int): List<String> {
    val array = this ?: return emptyList()
    return (0 until minOf(array.length(), limit)).mapNotNull { index ->
        array.optString(index).takeIf { it.isNotBlank() && it != "null" }?.take(maxLength)
    }
}
