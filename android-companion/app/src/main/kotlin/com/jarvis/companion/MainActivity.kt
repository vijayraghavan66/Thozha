package com.jarvis.companion

import android.Manifest
import android.os.Build
import android.os.Bundle
import android.content.Intent
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import com.jarvis.companion.data.JarvisApi
import com.jarvis.companion.data.SecureStore
import com.jarvis.companion.link.LinkAlerts
import com.jarvis.companion.link.LinkBackgroundSync
import com.jarvis.companion.link.LinkSettings
import com.jarvis.companion.link.LinkSyncJob
import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.link.PushNotifications
import com.jarvis.companion.telegram.TelegramBootstrap
import com.jarvis.companion.telegram.TelegramSession
import com.jarvis.companion.telegram.TelegramSnapshot
import com.jarvis.companion.ui.JarvisApp
import com.jarvis.companion.ui.JarvisStore

/**
 * Jarvis 3.0 host activity. The interface is native Compose (see the ui package). Link, Telegram and pairing
 * behaviour is unchanged: this activity only starts the same services and forwards their state to the store.
 */
class MainActivity : ComponentActivity() {
    private var store: JarvisStore? = null
    private var permissionInFlight: String? = null
    @Volatile private var pinning = false
    private val telegramListener: (TelegramSnapshot) -> Unit = { snapshot -> store?.onTelegramSnapshot(snapshot) }

    private val permissionLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val requested = permissionInFlight
        permissionInFlight = null
        if (requested == Manifest.permission.RECORD_AUDIO) {
            store?.notice = if (granted) {
                "Microphone ready. Hold the mic button to dictate; review the words before sending."
            } else {
                "Microphone permission wasn't granted. You can still type your request."
            }
        }
        store?.refreshLocal()
        if (requested == Manifest.permission.POST_NOTIFICATIONS) PushNotifications.reconcile(applicationContext)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        LinkAlerts.ensureChannels(this)
        // Restores the existing Telegram session in the background (no login prompts; never resets).
        TelegramBootstrap.ensureRunning(this)
        val jarvis = JarvisStore(applicationContext)
        jarvis.permissionRequester = { permission -> requestPermission(permission) }
        store = jarvis
        val restored = NotificationPolicy.decode(savedInstanceState?.getString(LinkAlerts.EXTRA_TARGET))
        val restoredError = savedInstanceState?.getString("notification_route_error").orEmpty()
        if (restored != null) jarvis.openNotification(restored)
        else if (restoredError.isNotBlank()) jarvis.rejectNotification(restoredError)
        else openNotificationFrom(intent)
        setContent { JarvisApp(jarvis) }
        askForNotificationsOnce()
    }

    override fun onResume() {
        super.onResume()
        TelegramSession.listener = telegramListener
        TelegramSession.controller?.let { telegramListener(it.snapshot()) }
        LinkSyncJob.ensureScheduled(applicationContext)
        pinLocalGatewayIfNeeded()
        store?.refreshLocal()
        PushNotifications.reconcile(applicationContext)
        if (LinkBackgroundSync.canRun(applicationContext)) store?.syncNow()
    }

    override fun onPause() {
        if (TelegramSession.listener === telegramListener) TelegramSession.listener = null
        super.onPause()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        openNotificationFrom(intent)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        store?.notificationTarget?.let { outState.putString(LinkAlerts.EXTRA_TARGET, it.encode()) }
        store?.notificationRouteError?.takeIf { it.isNotBlank() }?.let { outState.putString("notification_route_error", it) }
        super.onSaveInstanceState(outState)
    }

    private fun openNotificationFrom(incoming: Intent?) {
        if (incoming == null || incoming.action != LinkAlerts.ACTION_OPEN_NOTIFICATION && incoming.action != "com.jarvis.link.OPEN_APPROVAL") return
        val target = LinkAlerts.targetFromIntent(incoming)
        if (target != null) store?.openNotification(target)
        else store?.rejectNotification("This notification has no valid server identity. Open Tasks to review current records.")
        // Rotation must not replay a target the owner has already dismissed in the current activity.
        incoming.action = Intent.ACTION_MAIN
        incoming.data = null
        incoming.removeExtra(LinkAlerts.EXTRA_TARGET)
    }

    override fun onDestroy() {
        store?.destroy()
        store = null
        super.onDestroy()
    }

    /** Asks for notification permission once, on the first launch; later it is requested from Settings on tap. */
    private fun askForNotificationsOnce() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU || LinkAlerts.canPost(this)) return
        if (LinkSettings(this).markNotificationsAskedOnce()) {
            requestPermission(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    private fun requestPermission(permission: String) {
        permissionInFlight = permission
        permissionLauncher.launch(permission)
    }

    /** Verifies the Mac's Wi-Fi identity once over the already paired route. Failures stay silent, as before. */
    private fun pinLocalGatewayIfNeeded() {
        val secure = SecureStore(this)
        if (pinning || secure.token().isNullOrBlank() || secure.localGatewayPin()?.address != null) return
        pinning = true
        Thread {
            val verified = runCatching { JarvisApi(applicationContext, secure).pinLocalGatewayIdentity() }.isSuccess
            pinning = false
            if (verified) {
                runOnUiThread { Toast.makeText(this, "Mac Wi-Fi identity verified.", Toast.LENGTH_SHORT).show() }
            }
        }.start()
    }
}
