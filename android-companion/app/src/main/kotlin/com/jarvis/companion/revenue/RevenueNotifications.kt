package com.jarvis.companion.revenue

import android.content.Context
import com.jarvis.companion.data.JarvisApi
import com.jarvis.companion.data.SecureStore
import com.jarvis.companion.link.LinkAlerts
import com.jarvis.companion.link.LinkSyncJob
import com.jarvis.companion.link.NotificationBindings
import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.link.PushNotifications

/** Optional business alerts use authenticated records and opaque profile-bound pointers only. */
object RevenueNotifications {
    private const val PREFS = "thozha_revenue_alerts_v1"
    fun enabled(context: Context): Boolean = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean("enabled", false)
    fun setEnabled(context: Context, value: Boolean) {
        check(context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean("enabled", value).commit())
        LinkSyncJob.ensureScheduled(context)
    }

    internal fun poll(context: Context) {
        if (!enabled(context) || !LinkAlerts.canPost(context) || PushNotifications.isLocalOnly(context)) return
        val secure = SecureStore(context)
        val profile = secure.requestProfileSnapshot() ?: return
        val snapshot = JarvisApi(context, secure).revenueDashboard(profile)
        observe(context, secure, profile, snapshot)
    }

    internal fun observe(context: Context, secure: SecureStore, profile: SecureStore.RequestProfileSnapshot, snapshot: RevenueDashboard) {
        if (!enabled(context) || !LinkAlerts.canPost(context) || PushNotifications.isLocalOnly(context)) return
        secure.withCurrentRequestProfile(profile) {
            if (!enabled(context) || PushNotifications.isLocalOnly(context)) return@withCurrentRequestProfile
            val scope = NotificationBindings.supervisor(profile) ?: return@withCurrentRequestProfile
            val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            val key = "seen_${scope.binding}"
            val seen = prefs.getStringSet(key, emptySet()).orEmpty().toSet()
            val initialized = prefs.getBoolean("initialized_${scope.binding}", false)
            val batch = RevenueNotificationPolicy.batch(snapshot, seen, initialized)
            // Commit the receipt baseline before posting; retries do not recreate an alert burst.
            check(prefs.edit().putStringSet(key, batch.seen).putBoolean("initialized_${scope.binding}", true).commit())
            batch.alerts.forEach { alert ->
                val target = NotificationPolicy.target(scope, alert.targetKind, alert.id) ?: return@forEach
                LinkAlerts.notifyRevenuePointer(context, target, alert.title, alert.message)
            }
        }
    }
}
