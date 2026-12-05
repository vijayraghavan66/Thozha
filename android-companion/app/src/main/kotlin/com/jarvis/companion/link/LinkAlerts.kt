package com.jarvis.companion.link

import android.annotation.SuppressLint
import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.net.Uri
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.jarvis.companion.MainActivity
import com.jarvis.companion.R
import com.jarvis.link.ApprovalReview
import com.jarvis.companion.model.Approval
import com.jarvis.companion.model.JarvisTask
import com.jarvis.companion.data.SecureStore
import java.time.OffsetDateTime

/**
 * Notifications for Jarvis Link. Channel sound and vibration are set here as defaults; the user can change
 * sound, vibration, and importance per channel in Android settings, and Android enforces those choices.
 * Nothing is sent to a notification except the approval ID; details are read from the app after a tap.
 */
object LinkAlerts {
    const val CHANNEL_APPROVALS = "jarvis_link_approvals"
    const val CHANNEL_UPDATES = "jarvis_link_updates"
    const val EXTRA_APPROVAL_ID = "jarvis_link_approval_id"
    const val EXTRA_APPROVAL_SOURCE = "jarvis_approval_source"
    const val ACTION_OPEN_NOTIFICATION = "com.jarvis.companion.OPEN_NOTIFICATION_V2"
    const val EXTRA_TARGET = "thozha_notification_target_v2"
    private val approvalVibration = longArrayOf(0L, 350L, 200L, 350L)

    fun ensureChannels(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        manager.createNotificationChannel(NotificationChannel(
            CHANNEL_APPROVALS, "Approval requests", NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "A task on your Mac is waiting for your approval"
            enableVibration(true)
            vibrationPattern = approvalVibration
            setShowBadge(true)
        })
        manager.createNotificationChannel(NotificationChannel(
            CHANNEL_UPDATES, "Task updates", NotificationManager.IMPORTANCE_DEFAULT,
        ).apply {
            description = "Progress and completion of tasks you approved"
            enableVibration(false)
        })
    }

    /** POST_NOTIFICATIONS is a runtime permission on Android 13 (API 33) and later. */
    fun canPost(context: Context): Boolean {
        val permitted = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        return permitted && NotificationManagerCompat.from(context).areNotificationsEnabled()
    }

    fun notifyApproval(context: Context, review: ApprovalReview, scope: NotificationScope): Boolean {
        if (review.expiresAtUnixMs <= System.currentTimeMillis()) return false
        val target = NotificationPolicy.target(scope, NotificationPolicy.APPROVAL, review.approvalId) ?: return false
        return notifyApprovalPointer(context, target)
    }

    internal fun notifySupervisorApproval(context: Context, approval: Approval, profile: SecureStore.RequestProfileSnapshot): Boolean {
        if (!NotificationPolicy.pendingApproval(approval.status, approval.expiresAt, System.currentTimeMillis())) return false
        return runCatching {
            SecureStore(context).withCurrentRequestProfile(profile) {
                val scope = NotificationBindings.supervisor(profile) ?: return@withCurrentRequestProfile false
                val target = NotificationPolicy.target(scope, NotificationPolicy.APPROVAL, approval.id) ?: return@withCurrentRequestProfile false
                notifyApprovalPointer(context, target)
            }
        }.getOrDefault(false)
    }

    fun openIntent(context: Context, target: NotificationTarget): Intent = Intent(context, MainActivity::class.java)
        .setAction(ACTION_OPEN_NOTIFICATION)
        .setData(Uri.parse("thozha-notification://pointer/${target.identity()}"))
        .putExtra(EXTRA_TARGET, target.encode())
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)

    fun targetFromIntent(intent: Intent?): NotificationTarget? = runCatching {
        if (intent?.action != ACTION_OPEN_NOTIFICATION) return@runCatching null
        val target = NotificationPolicy.decode(intent.getStringExtra(EXTRA_TARGET)) ?: return@runCatching null
        target.takeIf { intent.dataString == "thozha-notification://pointer/${it.identity()}" }
    }.getOrNull()

    private fun contentIntent(context: Context, target: NotificationTarget): PendingIntent = PendingIntent.getActivity(
        context, 0, openIntent(context, target), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    @SuppressLint("MissingPermission") // canPost checks the runtime permission immediately below.
    internal fun notifyRevenuePointer(context: Context, target: NotificationTarget, title: String, message: String): Boolean {
        if (target.kind !in NotificationPolicy.revenueKinds || !canPost(context) || !NotificationBindings.isCurrent(context, target)) return false
        ensureChannels(context)
        val manager = context.getSystemService(NotificationManager::class.java) ?: return false
        manager.notify(target.identity(), 0, Notification.Builder(context, CHANNEL_UPDATES)
            .setSmallIcon(R.drawable.ic_launcher).setContentTitle(title).setContentText(message)
            .setContentIntent(contentIntent(context, target)).setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE).setOnlyAlertOnce(true).build())
        return true
    }

    @SuppressLint("MissingPermission") // canPost checks POST_NOTIFICATIONS and app-level notification state.
    private fun notifyApprovalPointer(context: Context, target: NotificationTarget): Boolean {
        if (!canPost(context) || !NotificationBindings.isCurrent(context, target)) return false
        ensureChannels(context)
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(context, CHANNEL_APPROVALS)
        } else {
            @Suppress("DEPRECATION") Notification.Builder(context).setPriority(Notification.PRIORITY_HIGH)
        }
        val notification = builder
            .setSmallIcon(R.drawable.ic_stat_jarvis)
            .setContentTitle("Jarvis needs your approval")
            .setContentText("A task on your Mac is waiting for your review. Tap to inspect the exact action.")
            .setContentIntent(contentIntent(context, target))
            .setAutoCancel(true)
            .setCategory(Notification.CATEGORY_MESSAGE)
            .build()
        // Full identity in the notification tag and Intent.data avoids integer-hash/extras collisions.
        NotificationManagerCompat.from(context).notify(target.identity(), 0, notification)
        return true
    }

    internal fun notifySupervisorTaskUpdates(context: Context, profile: SecureStore.RequestProfileSnapshot, tasks: List<JarvisTask>) {
        runCatching {
            SecureStore(context).withCurrentRequestProfile(profile) {
                val scope = NotificationBindings.supervisor(profile) ?: return@withCurrentRequestProfile
                val updates = tasks.mapNotNull { task ->
                    val timestamp = runCatching { OffsetDateTime.parse(task.updatedAt).toInstant().toEpochMilli() }.getOrNull()
                        ?: return@mapNotNull null
                    mapOf<String, Any>("task_id" to task.id, "state" to task.state, "timestamp_unix_ms" to timestamp)
                }.sortedBy { it["timestamp_unix_ms"] as Long }
                notifyTaskUpdates(context, scope, updates)
            }
        }
    }

    fun notifyPhoneTaskUpdates(context: Context, events: List<Map<String, Any>>, registry: List<Map<String, Any>>) {
        val scope = NotificationBindings.current(context, NotificationPolicy.PHONE) ?: return
        val phoneIds = registry.filter { it["execution_target"] == "PHONE" }.mapNotNull { it["request_id"] as? String }.toSet()
        notifyTaskUpdates(context, scope, events.filter { it["task_id"] in phoneIds })
    }

    /** Posts only new, persisted Mac lifecycle events. Stable notification IDs update a task card in place. */
    @SuppressLint("MissingPermission") // canPost checks POST_NOTIFICATIONS and app-level notification state.
    @Synchronized
    fun notifyTaskUpdates(context: Context, scope: NotificationScope, updates: List<Map<String, Any>>) {
        if (!LinkSettings(context).taskNotificationsEnabled || !canPost(context) ||
            NotificationBindings.current(context, scope.source) != scope
        ) return
        ensureChannels(context)
        val prefs = context.getSharedPreferences("thozha_task_notifications_v3_${scope.binding}", Context.MODE_PRIVATE)
        val previousSeen = prefs.getStringSet("seen", emptySet())?.toSet().orEmpty()
        val initialized = prefs.getInt("schema_version", 0) >= 2
        val routable = updates.filter { event ->
            NotificationPolicy.target(scope, NotificationPolicy.TASK, event["task_id"] as? String ?: "") != null
        }
        val batch = TaskNotificationPolicy.notificationBatch(routable, previousSeen, initialized)
        if (!initialized) {
            // Rebaseline on the bounded per-task format. Existing versions could leave an incomplete
            // dedupe set and cause old task history to be replayed as a notification burst.
            prefs.edit()
                .putStringSet("seen", batch.seenKeys)
                .putInt("schema_version", 2)
                .apply()
            return
        }

        batch.eventsToNotify.forEach { event ->
            val target = NotificationPolicy.target(scope, NotificationPolicy.TASK, event.taskId) ?: return@forEach
            if (!NotificationBindings.isCurrent(context, target)) return@forEach
            if (event.state == "RUNNING") {
                val now = System.currentTimeMillis()
                val last = prefs.getLong("progress:${event.taskId}", 0L)
                if (last > 0L && now - last < 120_000L) return@forEach
                prefs.edit().putLong("progress:${event.taskId}", now).apply()
            }
            val title = when (event.state) {
                "RUNNING" -> "Task in progress"
                "COMPLETED" -> "Task completed"
                "FAILED" -> "Task failed"
                "REJECTED" -> "Task rejected"
                "EXPIRED" -> "Approval expired"
                "INDETERMINATE" -> "Task outcome unconfirmed"
                "NEEDS_REVIEW" -> "Task needs review"
                else -> "Task cancelled"
            }
            val text = when (event.state) {
                "RUNNING" -> "Jarvis received a new task update. Open Tasks for details."
                "COMPLETED" -> "A task finished. Open Tasks to review the verified result."
                "FAILED" -> "A task failed. Open Tasks to review the recorded error."
                "REJECTED" -> "A requested operation was rejected. Open Tasks to review its status."
                "EXPIRED" -> "An approval expired. Open Tasks to review the recorded status."
                "INDETERMINATE" -> "A task outcome is unconfirmed. Check its status before retrying."
                "NEEDS_REVIEW" -> "A task needs your review. Open Tasks for the recorded details."
                else -> "A task was cancelled. Open Tasks to review its status."
            }
            val builder = Notification.Builder(context, CHANNEL_UPDATES)
                .setSmallIcon(R.drawable.ic_stat_jarvis)
                .setContentTitle(title)
                .setContentText(text)
                .setContentIntent(contentIntent(context, target))
                .setAutoCancel(true)
                .setCategory(Notification.CATEGORY_STATUS)
            NotificationManagerCompat.from(context).notify(target.identity(), 0, builder.build())
        }
        prefs.edit().putStringSet("seen", batch.seenKeys).apply()
    }

}
