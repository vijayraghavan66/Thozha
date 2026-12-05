package com.jarvis.companion.revenue

import android.content.Context
import android.os.Handler
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.jarvis.companion.data.JarvisApi
import com.jarvis.companion.data.SecureStore
import java.util.concurrent.Executors

/** Business projections are bound to one immutable authenticated profile. No locally invented job or balance. */
class RevenueWorkspaceState internal constructor(
    private val context: Context, private val secure: SecureStore, private val api: JarvisApi,
    private val main: Handler, private val refreshApprovals: () -> Unit,
) {
    private val lane = Executors.newSingleThreadExecutor { Thread(it, "thozha-revenue").apply { isDaemon = true } }
    private var storedDashboard by mutableStateOf<RevenueProfileValue<RevenueDashboard>?>(null)
    private var storedDetail by mutableStateOf<RevenueProfileValue<RevenueEntity>?>(null)
    private var pendingProfileGeneration: Long? = null
    private var generation = 0L
    private var readTicket = 0L
    private var closed = false
    private var lastRefreshMs = 0L
    var selection by mutableStateOf<Pair<RevenueKind, String>?>(null); private set
    var loading by mutableStateOf(false); private set
    var mutating by mutableStateOf(false); private set
    var error by mutableStateOf(""); private set
    var notice by mutableStateOf(""); private set
    var notificationsEnabled by mutableStateOf(RevenueNotifications.enabled(context)); private set

    val dashboard: RevenueDashboard? get() = storedDashboard?.visible(secure::isVisibleProfileGeneration)
    val detail: RevenueEntity? get() = storedDetail?.visible(secure::isVisibleProfileGeneration)?.takeIf { selection == (it.kind to it.id) }
    val verifiedCurrent: Boolean get() = dashboard != null && error.isBlank() &&
        System.currentTimeMillis() - lastRefreshMs in 0..30_000L

    fun clearProfile() {
        generation += 1
        readTicket += 1
        storedDashboard = null; storedDetail = null; pendingProfileGeneration = null
        selection = null; loading = false; mutating = false; lastRefreshMs = 0
        error = ""; notice = ""
    }

    fun select(kind: RevenueKind, id: String) {
        RevenueContract.id(id)
        selection = kind to id
        storedDetail = null
        loading = false
        refresh(force = true)
    }

    fun clearSelection() { selection = null; storedDetail = null; readTicket += 1; loading = false; pendingProfileGeneration = null }

    fun refresh(force: Boolean = false) {
        if (closed) return
        val profile = secure.requestProfileSnapshot() ?: run {
            clearProfile(); error = "Connect the selected paired host to load Revenue Mode."; return
        }
        val boundGeneration = storedDashboard?.generation ?: pendingProfileGeneration
        if (boundGeneration != null && boundGeneration != profile.generation) clearProfile()
        if (loading || (!force && System.currentTimeMillis() - lastRefreshMs < 8_000L)) return
        val ticket = generation
        val request = ++readTicket
        val selected = selection
        pendingProfileGeneration = profile.generation
        loading = true
        lane.execute {
            val result = runCatching {
                val snapshot = api.revenueDashboard(profile)
                val exact = selected?.let { (kind, id) -> api.revenueEntity(kind, id, profile) }
                runCatching { RevenueNotifications.observe(context, secure, profile, snapshot) }
                snapshot to exact
            }
            main.post {
                if (closed || generation != ticket || readTicket != request || !secure.isVisibleProfileGeneration(profile.generation)) return@post
                loading = false
                pendingProfileGeneration = null
                result.onSuccess { (snapshot, exact) ->
                    storedDashboard = RevenueProfileValue(profile.generation, snapshot)
                    if (selection == selected) storedDetail = exact?.let { RevenueProfileValue(profile.generation, it) }
                    lastRefreshMs = System.currentTimeMillis()
                    error = ""
                }.onFailure {
                    // Retain the same requested ID and same-profile history, but disable every mutation.
                    error = it.message?.take(300) ?: "Business state could not be confirmed. Check the paired connection."
                }
            }
        }
    }

    fun setNotifications(enabled: Boolean) {
        RevenueNotifications.setEnabled(context, enabled)
        notificationsEnabled = enabled
        if (enabled) refresh(force = true)
    }

    internal fun requestChanges(details: RevenueApprovalDetails, reason: String, profile: SecureStore.RequestProfileSnapshot) = requestChanges(
        details.entityKind, details.entityId, details.revision, details.payloadDigest, reason, profile,
    )

    fun requestChanges(entity: RevenueEntity, reason: String) {
        if (!verifiedCurrent || detail != entity) { error = "Refresh this exact business record before requesting changes."; return }
        val revision = entity.revision ?: return
        val digest = entity.payloadDigest ?: return
        requestChanges(entity.kind, entity.id, revision, digest, reason)
    }

    private fun requestChanges(kind: RevenueKind, id: String, revision: Long, digest: String, reason: String, expectedProfile: SecureStore.RequestProfileSnapshot? = null) {
        if (runCatching { RevenueContract.changeReason(reason) }.isFailure) { error = "Describe the requested changes (up to 1,000 characters)."; return }
        mutate("Requesting changes to this exact revision…", expectedProfile) { profile ->
            api.revenueRequestChanges(kind, id, revision, digest, reason, profile)
        }
    }

    fun cancelJob(entity: RevenueEntity) {
        if (entity.kind != RevenueKind.JOB || !verifiedCurrent || detail != entity) return
        mutate("Requesting cancellation of the bound Supervisor task…") { api.cancelRevenueJob(entity.id, it) }
    }

    private fun mutate(message: String, expectedProfile: SecureStore.RequestProfileSnapshot? = null, operation: (SecureStore.RequestProfileSnapshot) -> RevenueEntity) {
        if (closed || mutating) return
        val profile = expectedProfile ?: secure.requestProfileSnapshot() ?: run { error = "The paired profile is unavailable."; return }
        if (!secure.isVisibleProfileGeneration(profile.generation)) return
        val ticket = generation
        mutating = true; error = ""; notice = message
        lane.execute {
            val result = runCatching { operation(profile) }
            main.post {
                if (closed || generation != ticket || !secure.isVisibleProfileGeneration(profile.generation)) return@post
                mutating = false
                result.onSuccess { record ->
                    notice = "Host confirmed: ${record.status.replace('_', ' ')}."
                    if (selection == (record.kind to record.id)) storedDetail = RevenueProfileValue(profile.generation, record)
                    refreshApprovals()
                    refresh(force = true)
                }.onFailure {
                    notice = ""
                    error = "Outcome unconfirmed or refused: ${it.message?.take(220).orEmpty()} Check status before retrying."
                    refreshApprovals()
                }
            }
        }
    }

    fun close() { closed = true; generation += 1; lane.shutdownNow() }
}
