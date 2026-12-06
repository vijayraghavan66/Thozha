package com.jarvis.companion.notifications

import com.google.firebase.messaging.FirebaseMessaging
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import com.jarvis.companion.link.LinkBackgroundSync
import com.jarvis.companion.link.LinkAlerts
import com.jarvis.companion.link.LinkSettings
import com.jarvis.companion.link.LinkMode
import com.jarvis.companion.link.LinkService
import com.jarvis.companion.data.JarvisApi
import com.jarvis.companion.data.SecureStore
import com.jarvis.companion.link.NotificationBindings
import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.link.PushNotifications
import com.jarvis.companion.link.PushRegistrationPolicy
import com.jarvis.companion.link.PushRegistrationTicket
import com.jarvis.companion.link.PushTokenFence
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * FCM carries only an opaque approval ID or a Link wake-up. The app fetches each approval through its
 * authenticated Mac connection before displaying a notification; push payloads never authorize actions.
 */
class JarvisMessagingService : FirebaseMessagingService() {

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        // Token rotation: register the new token through the current authenticated transport.
        PushRegistration.register(applicationContext, token)
    }

    override fun onMessageReceived(message: RemoteMessage) {
        super.onMessageReceived(message)
        if (!PushNotifications.allowed(this)) return
        val data = message.data
        if (data == mapOf("type" to WAKE_TYPE)) {
            if (LinkSettings(this).mode == LinkMode.TEST_RELAY) {
                val scope = NotificationBindings.current(this, NotificationPolicy.LINK) ?: return
                val consent = SecureStore(this).pushConsentVersion()
                Thread {
                    if (PushNotifications.allowed(this) && SecureStore(this).pushConsentVersion() == consent &&
                        NotificationBindings.current(this, NotificationPolicy.LINK) == scope && LinkSettings(this).mode == LinkMode.TEST_RELAY
                    ) runCatching { LinkBackgroundSync.run(applicationContext) }
                }.start()
            }
            return
        }
        if (data.keys != setOf("approval_id", "type") || data["type"] != APPROVAL_TYPE) return
        val approvalId = data["approval_id"] ?: return
        if (!approvalId.matches(Regex("[0-9a-f]{32}"))) return
        runCatching {
            val secure = SecureStore(this)
            val profile = secure.requestProfileSnapshot() ?: return
            val ticket = secure.pushTicket(profile) ?: return
            val approval = JarvisApi(this, secure).getNotificationApproval(approvalId, profile)
            if (PushNotifications.allowed(this) && PushRegistrationPolicy.acceptsCompletion(ticket, secure.pushTicket(profile))) {
                LinkAlerts.notifySupervisorApproval(applicationContext, approval, profile)
            }
        }.onFailure { failure ->
            android.util.Log.w("JarvisFcm", "Authenticated approval fetch failed: ${failure::class.java.simpleName}")
        }
    }

    companion object {
        const val WAKE_TYPE = "link_wakeup"
        const val APPROVAL_TYPE = "approval_pending"
    }
}

/** Registration is opt-in and bound to captured authenticated destinations. Failures retry on app resume. */
object PushRegistration {
    private val fetching = AtomicBoolean(false)
    private val revoking = AtomicBoolean(false)
    private val tokens = PushTokenFence()
    private val worker = Executors.newSingleThreadExecutor { runnable -> Thread(runnable, "thozha-push-registration").apply { isDaemon = true } }
    private data class Destination(
        val ticket: PushRegistrationTicket,
        val profile: SecureStore.RequestProfileSnapshot? = null,
        val relayUrl: String? = null,
        val linkIdentity: String? = null,
    )

    fun reconcile(context: android.content.Context) {
        if (!PushNotifications.allowed(context) || revoking.get()) {
            // SDK auto-init is persisted; revoke it again when permission/consent/local-only changes.
            FirebaseMessaging.getInstance().isAutoInitEnabled = false
            return
        }
        requestTokenAndRegister(context)
    }

    private fun destinations(context: android.content.Context): List<Destination> {
        if (!PushNotifications.allowed(context)) return emptyList()
        val secure = SecureStore(context)
        val result = mutableListOf<Destination>()
        runCatching {
            secure.requestProfileSnapshot()?.let { profile ->
                secure.pushTicket(profile)?.let { result += Destination(it, profile = profile) }
            }
        }
        val settings = LinkSettings(context)
        if (settings.mode == LinkMode.TEST_RELAY) {
            val scope = NotificationBindings.current(context, NotificationPolicy.LINK)
            val identity = runCatching { LinkService.runtime(context).notificationIdentity() }.getOrNull()
            if (scope != null && identity != null) result += Destination(
                PushRegistrationTicket(scope, secure.pushConsentVersion()), relayUrl = settings.relayUrl, linkIdentity = identity,
            )
        }
        return result
    }

    private fun current(context: android.content.Context, destination: Destination): Boolean {
        if (!PushNotifications.allowed(context)) return false
        val secure = SecureStore(context)
        if (secure.pushConsentVersion() != destination.ticket.consentVersion) return false
        if (destination.profile != null) return runCatching {
            PushRegistrationPolicy.acceptsCompletion(destination.ticket, secure.pushTicket(destination.profile))
        }.getOrDefault(false)
        val settings = LinkSettings(context)
        return settings.mode == LinkMode.TEST_RELAY && settings.relayUrl == destination.relayUrl &&
            NotificationBindings.current(context, NotificationPolicy.LINK) == destination.ticket.scope &&
            LinkService.runtime(context).notificationIdentity() == destination.linkIdentity
    }

    fun requestTokenAndRegister(context: android.content.Context) {
        if (revoking.get()) return
        val app = context.applicationContext
        val captured = destinations(app)
        val messaging = FirebaseMessaging.getInstance()
        if (captured.isEmpty()) { messaging.isAutoInitEnabled = false; return }
        if (!fetching.compareAndSet(false, true)) return
        val tokenVersion = tokens.capture()
        messaging.isAutoInitEnabled = true
        try {
            messaging.token.addOnSuccessListener { token ->
                val observed = tokens.observe(token, tokenVersion)
                if (observed != null && !revoking.get()) enqueue(app, token, captured, observed)
            }.addOnCompleteListener { fetching.set(false) }
        } catch (failure: Exception) {
            fetching.set(false)
            android.util.Log.w("JarvisFcm", "Push token unavailable: ${failure.javaClass.simpleName}")
        }
    }

    fun register(context: android.content.Context, token: String) {
        val observed = tokens.observe(token) ?: return
        if (!revoking.get()) enqueue(context.applicationContext, token, destinations(context), observed)
    }

    private fun enqueue(context: android.content.Context, token: String, captured: List<Destination>, tokenVersion: Long) {
        if (!PushRegistrationPolicy.validToken(token) || captured.isEmpty()) return
        worker.execute {
            captured.forEach { destination ->
                if (!tokens.isCurrent(tokenVersion) || !current(context, destination)) return@forEach
                val secure = SecureStore(context)
                val profile = destination.profile
                runCatching {
                    if (profile != null) {
                        if (!secure.isFcmTokenRegistered(profile, destination.ticket, token)) {
                            JarvisApi(context, secure).registerFcmToken(token, profile)
                            if (tokens.isCurrent(tokenVersion) && current(context, destination)) secure.markFcmTokenRegistered(profile, destination.ticket, token)
                        }
                    } else {
                        val prefs = context.getSharedPreferences("thozha_relay_push_registration", android.content.Context.MODE_PRIVATE)
                        val marker = PushRegistrationPolicy.marker(destination.ticket, token) ?: return@runCatching
                        if (prefs.getString("marker_v2", null) != marker && current(context, destination) &&
                            LinkService.runtime(context).registerPushToken(destination.relayUrl!!, token, destination.linkIdentity)
                        ) {
                            if (tokens.isCurrent(tokenVersion) && current(context, destination)) prefs.edit().putString("marker_v2", marker).commit()
                        }
                    }
                }.onFailure { failure ->
                    android.util.Log.w("JarvisFcm", "Push registration deferred: ${failure.javaClass.simpleName}")
                }
            }
        }
    }

    /** Best-effort cleanup after an explicit opt-out. No stored credential/profile is silently activated. */
    fun revoke(context: android.content.Context) {
        val app = context.applicationContext
        val secure = SecureStore(app)
        val consent = secure.pushConsentVersion()
        val profile = secure.requestProfileSnapshot()
        val messaging = FirebaseMessaging.getInstance()
        messaging.isAutoInitEnabled = false
        if (!revoking.compareAndSet(false, true)) return
        worker.execute {
            if (secure.pushNotificationsEnabled() || secure.pushConsentVersion() != consent) {
                revoking.set(false)
                reconcile(app)
                return@execute
            }
            if (profile != null) runCatching { JarvisApi(app, secure).unregisterFcmToken(profile) }
            try {
                messaging.deleteToken().addOnCompleteListener {
                    if (secure.pushConsentVersion() == consent) {
                        secure.clearFcmTokenRegistration()
                        app.getSharedPreferences("thozha_relay_push_registration", android.content.Context.MODE_PRIVATE)
                            .edit().remove("marker_v2").apply()
                    }
                    revoking.set(false)
                    reconcile(app)
                }
            } catch (_: Exception) {
                revoking.set(false)
            }
        }
    }
}
