package com.jarvis.companion.link

import java.net.URI
import java.security.MessageDigest
import java.time.OffsetDateTime

/** An opaque, non-secret binding. It is navigation context, never authority to execute an action. */
data class NotificationScope(val source: String, val binding: String)

data class NotificationTarget(
    val scope: NotificationScope,
    val kind: String,
    val id: String,
    val requestId: String = "",
) {
    fun encode(): String = listOf("2", scope.source, scope.binding, kind, id, requestId).joinToString("|")
    /** Intent extras do not distinguish PendingIntents. Use this digest in Intent.data as well. */
    fun identity(): String = NotificationPolicy.digest(encode())
}

/** Pure rules shared by notification creation, cold/warm navigation, and JVM contract tests. */
object NotificationPolicy {
    const val APPROVAL = "approval"
    const val TASK = "task"
    const val SUPERVISOR = "supervisor"
    const val LINK = "link"
    const val PHONE = "phone"
    private val sources = setOf(SUPERVISOR, LINK, PHONE)
    private val bindingPattern = Regex("[0-9a-f]{64}")
    private val approvalPattern = Regex("[0-9a-f]{32}")
    private val taskPattern = Regex("[A-Za-z0-9._~-]{16,128}")
    val revenueKinds = setOf("revenue:opportunity", "revenue:job", "revenue:delivery", "revenue:payment")

    fun digest(value: String): String = MessageDigest.getInstance("SHA-256")
        .digest(value.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }

    /** Length-prefix every field; endpoints, pinned server identity, and device identity all matter. */
    fun profileScope(source: String, endpoint: String, serverIdentity: String, deviceId: String): NotificationScope? {
        if (source !in setOf(SUPERVISOR, LINK)) return null
        if (serverIdentity.isBlank() || serverIdentity.length > 4096 || deviceId.isBlank() || deviceId.length > 256) return null
        val uri = runCatching { URI(endpoint.trim().trimEnd('/')) }.getOrNull() ?: return null
        if (uri.scheme !in setOf("https", "http") || uri.host.isNullOrBlank() || uri.rawUserInfo != null ||
            uri.rawQuery != null || uri.rawFragment != null || endpoint.length > 2048
        ) return null
        if (source == SUPERVISOR && !serverIdentity.matches(Regex("sha256:[0-9a-f]{64}"))) return null
        val normalized = uri.normalize().toASCIIString()
        val framed = listOf("thozha.notification.v2", source, normalized, serverIdentity, deviceId)
            .joinToString("") { "${it.toByteArray(Charsets.UTF_8).size}:$it" }
        return NotificationScope(source, digest(framed))
    }

    fun phoneScope(installationId: String): NotificationScope? = installationId
        .takeIf { it.matches(Regex("[0-9a-f-]{36}")) }
        ?.let { NotificationScope(PHONE, digest("thozha.phone.notification.v2:$it")) }

    fun target(scope: NotificationScope, kind: String, id: String, requestId: String = ""): NotificationTarget? {
        if (scope.source !in sources || !bindingPattern.matches(scope.binding)) return null
        if (kind !in setOf(APPROVAL, TASK) && kind !in revenueKinds) return null
        if (kind in revenueKinds && (scope.source != SUPERVISOR || !approvalPattern.matches(id) || requestId.isNotEmpty())) return null
        if (kind == APPROVAL && (scope.source == PHONE || !approvalPattern.matches(id) || requestId.isNotEmpty())) return null
        if (kind == TASK && (!taskPattern.matches(id) || (requestId.isNotEmpty() && !taskPattern.matches(requestId)))) return null
        return NotificationTarget(scope, kind, id, requestId)
    }

    fun decode(value: String?): NotificationTarget? {
        if (value == null || value.length > 512) return null
        val fields = value.split('|')
        if (fields.size != 6 || fields[0] != "2") return null
        return target(NotificationScope(fields[1], fields[2]), fields[3], fields[4], fields[5])
    }

    fun matchesCurrent(target: NotificationTarget, current: NotificationScope?): Boolean =
        current != null && target.scope == current && decode(target.encode()) == target

    fun matchesTask(target: NotificationTarget, taskId: String, requestId: String): Boolean =
        target.kind == TASK && (target.id == taskId || target.id == requestId) &&
            (target.requestId.isEmpty() || target.requestId == requestId)

    fun pendingApproval(status: String, expiresAt: String, nowMs: Long): Boolean =
        status == "PENDING" && runCatching { OffsetDateTime.parse(expiresAt).toInstant().toEpochMilli() > nowMs }
            .getOrDefault(false)
}

data class PushRegistrationTicket(val scope: NotificationScope, val consentVersion: Long)

/** Push is an independent, explicit opt-in; OS permission alone never enables cloud registration. */
object PushRegistrationPolicy {
    fun enabled(configured: Boolean, optedIn: Boolean, notificationsAllowed: Boolean, localOnly: Boolean): Boolean =
        configured && optedIn && notificationsAllowed && !localOnly

    fun validToken(token: String): Boolean = token.isNotBlank() && token.length <= 4096 &&
        token.none { it.isWhitespace() || it.code < 0x20 || it.code == 0x7f }

    fun marker(ticket: PushRegistrationTicket, token: String): String? = if (validToken(token)) {
        NotificationPolicy.digest("fcm.v2:${ticket.scope.source}:${ticket.scope.binding}:$token")
    } else null

    fun acceptsCompletion(started: PushRegistrationTicket, current: PushRegistrationTicket?): Boolean =
        current != null && started == current
}

/** A late getToken callback cannot replace a newer onNewToken registration in this process. */
class PushTokenFence {
    private var generation = 0L
    private var tokenHash: String? = null
    @Synchronized fun capture(): Long = generation
    @Synchronized fun observe(token: String, expectedGeneration: Long? = null): Long? {
        if (!PushRegistrationPolicy.validToken(token) || (expectedGeneration != null && expectedGeneration != generation)) return null
        val hash = NotificationPolicy.digest(token)
        if (hash != tokenHash) { generation += 1L; tokenHash = hash }
        return generation
    }
    @Synchronized fun isCurrent(version: Long): Boolean = generation == version
}
