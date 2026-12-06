package com.jarvis.companion.link

import android.content.Context
import com.jarvis.companion.BuildConfig
import com.jarvis.companion.data.SecureStore
import java.util.UUID

/** Reads only the already selected pairing. A notification never activates or enrolls a profile. */
object NotificationBindings {
    internal fun supervisor(profile: SecureStore.RequestProfileSnapshot): NotificationScope? =
        profile.serverFingerprint?.let { pin ->
            NotificationPolicy.profileScope(NotificationPolicy.SUPERVISOR, profile.baseUrl, pin, profile.deviceId)
        }

    fun link(context: Context, capturedIdentity: String): NotificationScope? =
        NotificationPolicy.profileScope(NotificationPolicy.LINK, LinkSettings(context).relayUrl, capturedIdentity, "link-device")

    fun current(context: Context, source: String): NotificationScope? = runCatching {
        when (source) {
            NotificationPolicy.SUPERVISOR -> SecureStore(context).requestProfileSnapshot()?.let(::supervisor)
            NotificationPolicy.LINK -> {
                val identity = LinkService.runtime(context).notificationIdentity() ?: return@runCatching null
                link(context, identity)
            }
            NotificationPolicy.PHONE -> synchronized(this) {
                val prefs = context.getSharedPreferences("thozha_notification_identity", Context.MODE_PRIVATE)
                val existing = prefs.getString("installation", null)
                val id = existing ?: UUID.randomUUID().toString().also {
                    check(prefs.edit().putString("installation", it).commit()) { "Notification identity was not saved" }
                }
                NotificationPolicy.phoneScope(id)
            }
            else -> null
        }
    }.getOrNull()

    fun isCurrent(context: Context, target: NotificationTarget): Boolean =
        NotificationPolicy.matchesCurrent(target, current(context, target.scope.source))
}

/** Optional Firebase code is excluded from builds without google-services.json. */
object PushNotifications {
    fun isLocalOnly(context: Context): Boolean = context.getSharedPreferences("jarvis_ai_routing", Context.MODE_PRIVATE)
        .getString("mode", "AUTO") == "LOCAL_ONLY"

    fun allowed(context: Context): Boolean = PushRegistrationPolicy.enabled(
        configured = BuildConfig.FCM_CONFIGURED,
        optedIn = SecureStore(context).pushNotificationsEnabled(),
        notificationsAllowed = LinkAlerts.canPost(context),
        localOnly = isLocalOnly(context),
    )

    /** Called on lifecycle/settings changes, never to request permission or change a transport choice. */
    fun reconcile(context: Context) {
        invokeOptional(context, "reconcile")
    }

    /** Only the explicit off toggle requests remote token revocation; startup never contacts Firebase to revoke. */
    fun revoke(context: Context) {
        invokeOptional(context, "revoke")
    }

    private fun invokeOptional(context: Context, method: String) {
        if (!BuildConfig.FCM_CONFIGURED) return
        runCatching {
            val type = Class.forName("com.jarvis.companion.notifications.PushRegistration")
            type.getMethod(method, Context::class.java).invoke(type.getField("INSTANCE").get(null), context.applicationContext)
        }.onFailure {
            android.util.Log.w("JarvisFcm", "Optional push activation unavailable: ${it.javaClass.simpleName}")
        }
    }
}
