package com.jarvis.companion.ui

import android.content.Context
import android.os.Handler
import android.os.Looper
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.jarvis.companion.BuildConfig
import com.jarvis.companion.presentation.ApprovalDecisionPhase
import com.jarvis.companion.presentation.ApprovalDecisionPresentation
import com.jarvis.companion.presentation.ApprovalDecisionStatus
import com.jarvis.companion.presentation.GoalSubmissionPolicy
import com.jarvis.companion.presentation.HistoryAvailability
import com.jarvis.companion.presentation.goalFailureMessage
import com.jarvis.companion.presentation.historyFailure
import com.jarvis.companion.presentation.MacTransportSelection
import com.jarvis.companion.presentation.shouldReconcileApiTask
import com.jarvis.companion.link.LinkBackgroundSync
import com.jarvis.companion.link.LinkAlerts
import com.jarvis.companion.link.LinkService
import com.jarvis.companion.link.LinkSettings
import com.jarvis.companion.link.AssistantNamePolicy
import com.jarvis.companion.link.OwnerNamePolicy
import com.jarvis.companion.link.NotificationBindings
import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.link.NotificationScope
import com.jarvis.companion.link.NotificationTarget
import com.jarvis.companion.link.PushNotifications
import com.jarvis.companion.fastpath.FastCommand
import com.jarvis.companion.fastpath.FastCommandClassifier
import com.jarvis.companion.fastpath.DevelopmentIntentClassifier
import com.jarvis.companion.localtask.LocalTaskExecutor
import com.jarvis.companion.localai.LocalAiManager
import com.jarvis.companion.localai.LocalAiPhase
import com.jarvis.companion.localai.LocalAiRequestMode
import com.jarvis.companion.localai.RequestRoute
import com.jarvis.companion.localai.RequestRoutingPolicy
import com.jarvis.companion.model.ApiException
import com.jarvis.companion.model.LinkTaskResult
import com.jarvis.companion.model.TaskArtifact
import com.jarvis.companion.model.GoalSnapshot
import com.jarvis.companion.model.GoalProgressEvent
import com.jarvis.companion.model.GoalActionDetails
import com.jarvis.companion.model.BookingApprovalDetails
import com.jarvis.companion.model.JarvisTask
import com.jarvis.companion.model.Approval
import com.jarvis.companion.data.JarvisApi
import com.jarvis.companion.data.CompanionHistory
import com.jarvis.companion.data.SecureStore
import com.jarvis.companion.data.AndroidLocalGatewayTaskEventWssChannel
import com.jarvis.companion.data.AndroidNsdLocalMacDiscovery
import com.jarvis.companion.data.DiscoveredMacGateway
import com.jarvis.companion.data.LocalGatewayDiscovery
import com.jarvis.companion.data.LocalMacDiscoveryListener
import com.jarvis.companion.data.LocalMacDiscoveryProvider
import com.jarvis.companion.data.LocalMacDiscoverySession
import com.jarvis.companion.data.LocalMacDiscoverySnapshot
import com.jarvis.companion.data.LocalMacDiscoveryStatus
import com.jarvis.companion.data.TaskEventChannelListener
import com.jarvis.companion.data.TaskEventChannelSession
import com.jarvis.companion.data.TaskEventChannelState
import com.jarvis.companion.data.TaskEventCursorCheckpoint
import com.jarvis.companion.data.TaskEventEnvelope
import com.jarvis.companion.data.TaskEventPersister
import com.jarvis.companion.telegram.TelegramSession
import com.jarvis.companion.telegram.TelegramBootstrap
import com.jarvis.companion.telegram.TelegramSnapshot
import com.jarvis.link.ApprovalReview
import com.jarvis.link.FastCommandRequest
import com.jarvis.link.LinkStatus
import com.jarvis.link.RelayHttpException
import com.jarvis.link.SafeCapability
import com.jarvis.link.TaskSubmission
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

enum class Tab(val label: String) { HOME("Home"), ACTIVITY("Activity"), APPROVALS("Approvals"), LIVE("Connection") }

enum class Overlay { SETTINGS, HISTORY }

/** States the Mac reports while work is still open. Used for polling and for the presence signal. */
val ActiveStates = LinkSyncPolicy.activeStates
private const val MAX_LOCAL_TASK_EVENT_SESSIONS = 6
private val TERMINAL_SUPERVISOR_TASK_STATES = setOf(
    "COMPLETED", "FAILED", "CANCELLED", "REJECTED", "EXPIRED", "INDETERMINATE", "NEEDS_REVIEW",
)
private val TERMINAL_TASK_EVENT_TYPES = setOf(
    "link_task.completed", "link_task.failed", "link_task.cancelled", "link_task.approval_rejected", "link_task.needs_review",
    "task.cancelled", "approval.expired", "approval.execution_completed", "approval.execution_failed",
)

/**
 * Holds everything the Compose screens show. Mac task snapshots come from the authenticated supervisor API;
 * local events and approvals come from LinkRuntime. Nothing here fabricates a task state or an approval.
 *
 * Local state, outbound submissions, and sync use separate lanes; UI state changes stay on the main thread.
 */
class JarvisStore(private val app: Context) {
    private val main = Handler(Looper.getMainLooper())
    private val lanes = ExecutionLanes()
    private val linkSyncGate = CoalescingSyncGate()
    private val sessions = ChatSessions(app)
    private val localHistory = LocalAiConversationHistory(app)
    private val localAi = LocalAiManager.get(app)
    private val secureStore = SecureStore(app)
    private val jarvisApi = JarvisApi(app, secureStore)
    val revenue = com.jarvis.companion.revenue.RevenueWorkspaceState(app, secureStore, jarvisApi, main) { retryTaskHistory() }
    private val companionHistory = CompanionHistory(secureStore)
    private val localMacDiscovery: LocalMacDiscoveryProvider = AndroidNsdLocalMacDiscovery(app)
    private val localTaskEventChannel = AndroidLocalGatewayTaskEventWssChannel(app, secureStore)
    private val localTaskEventLock = Any()
    private val localTaskEventSessions = linkedMapOf<String, TaskEventChannelSession>()
    private val localTaskEventStarts = mutableSetOf<String>()
    @Volatile private var localMacDiscoverySession: LocalMacDiscoverySession? = null
    @Volatile private var discoveredPinnedMac: DiscoveredMacGateway? = null
    private val approvalDecisionPrefs = app.getSharedPreferences("jarvis_approval_decisions", Context.MODE_PRIVATE)
    private var approvalHistoryBinding = currentApprovalHistoryBinding()
    private val goalApprovalResolutionPrefs = app.getSharedPreferences("jarvis_goal_approval_resolutions", Context.MODE_PRIVATE)
    private var goalApprovalResolutionBinding = NotificationBindings.current(app, NotificationPolicy.SUPERVISOR)?.binding
    /** Written only after LinkRuntime has been read on a worker; Compose polling never parses the store. */
    @Volatile private var runtimeActivitySnapshot: RuntimeActivitySnapshot? = null
    private var destroyed = false
    private val profileChangeRegistration = secureStore.observeProfileChanges(object : SecureStore.ProfileChangeObserver {
        override fun beforeProfileChange() {
            closeProfileBoundTransports()
        }

        override fun afterProfileChange(generation: Long) {
            ui {
                if (destroyed || !secureStore.isVisibleProfileGeneration(generation)) return@ui
                lastMacApiProbeAttemptMs = 0L
                lastMacTaskEventPollMs = 0L
                lastSupervisorApprovalPollMs = 0L
                lastSuccessfulSupervisorApprovalPollMs = 0L
                approvalProfileGeneration = null
                revenue.clearProfile()
                reloadApprovalHistory()
                goalApprovalResolutionBinding = NotificationBindings.current(app, NotificationPolicy.SUPERVISOR)?.binding
                pendingGoalApprovalResolutions = loadPendingGoalApprovalResolutions()
                lastGoalApprovalResolveAttemptMs = 0L
                decisionInFlight = false
                currentDecisionApprovalId = null
                decisionNote = ""
                lastGoalPollAtMs = 0L
                macSupervisorTasks = emptyList()
                goals = emptyList()
                selectedGoal = null
                goalEvents = emptyList()
                lastGoalEventSequenceById.clear()
                goalsLoading = false
                macApiSyncing = false
                macApiLastSyncMs = 0L
                macApiSyncError = ""
                goalError = ""
                goalNotice = ""
                taskHistoryAvailability = HistoryAvailability.LOADING
                goalHistoryAvailability = HistoryAvailability.LOADING
                cachedSupervisorApprovalPairs = emptyList()
                supervisorApprovals = emptyMap()
                supervisorResolvedApprovalIds = emptySet()
                approvals = emptyList()
                if (notificationTarget?.scope?.source == NotificationPolicy.SUPERVISOR) {
                    notificationTaskSnapshot = null
                    notificationTaskLoading = false
                    notificationRouteError = if (notificationTarget?.let { NotificationBindings.isCurrent(app, it) } == true) ""
                        else "The selected server changed. Select the notification's original profile to review it."
                }
                localWifiPin = runCatching { secureStore.localGatewayPin() }.getOrNull()
                lastMacApiTransport = secureStore.lastMacConnection().second
                macApiPaired = hasMacApiPairing()
                PushNotifications.reconcile(app)
                refreshLocal()
            }
        }
    })

    var tab by mutableStateOf(Tab.HOME)
    var overlay by mutableStateOf<Overlay?>(null)
    var entries by mutableStateOf<List<Map<String, Any>>>(emptyList())
    /** Authenticated task-update envelopes persisted by LinkRuntime; rendered as real activity only. */
    var taskUpdates by mutableStateOf<List<Map<String, Any>>>(emptyList())
    var taskRegistry by mutableStateOf<List<Map<String, Any>>>(emptyList())
    var taskEventHistory by mutableStateOf<List<Map<String, Any>>>(emptyList())
    var lanTransportStatus by mutableStateOf("Not connected")
        private set
    /** Read-only task state fetched from the paired Mac supervisor for Activity history. */
    var macSupervisorTasks by mutableStateOf<List<JarvisTask>>(emptyList())
    internal var taskHistoryAvailability by mutableStateOf(HistoryAvailability.LOADING)
        private set
    internal var goalHistoryAvailability by mutableStateOf(HistoryAvailability.LOADING)
        private set
    private var restoredTaskHistoryGeneration: Long? = null
    private var restoredGoalHistoryGeneration: Long? = null
    var approvals by mutableStateOf<List<ApprovalReview>>(emptyList())
    var taskArtifacts by mutableStateOf<Map<String, List<TaskArtifact>>>(emptyMap())
    var goals by mutableStateOf<List<GoalSnapshot>>(emptyList())
    var selectedGoal by mutableStateOf<GoalSnapshot?>(null)
    var goalEvents by mutableStateOf<List<GoalProgressEvent>>(emptyList())
    var goalsLoading by mutableStateOf(false)
    var goalsSubmitting by mutableStateOf(false)
    var goalError by mutableStateOf("")
    var goalNotice by mutableStateOf("")
    var goalOperationsInFlight by mutableStateOf<Set<String>>(emptySet())
    var pendingGoalApprovalResolutions by mutableStateOf(loadPendingGoalApprovalResolutions())
        private set
    private val lastGoalEventSequenceById = mutableMapOf<String, Long>()
    @Volatile private var lastGoalPollAtMs = 0L
    @Volatile private var lastGoalApprovalResolveAttemptMs = 0L
    var artifactLoadingTasks by mutableStateOf<Set<String>>(emptySet())
    var savedArtifacts by mutableStateOf<Map<String, android.net.Uri>>(emptyMap())
    var cancellingRequests by mutableStateOf<Set<String>>(emptySet())
    /** Pending OpenJarvis API approvals, keyed by the authenticated Mac approval ID. */
    private var supervisorApprovals: Map<String, Approval> = emptyMap()
    /** Persisted UI reconciliation only; supervisor remains authoritative for every decision and action. */
    var approvalDecisions by mutableStateOf(loadApprovalDecisions())
    var linkStatus by mutableStateOf<LinkStatus?>(null)
    var lastSyncMs by mutableStateOf(0L)
    var lastSyncError by mutableStateOf("")
    /** Existing loopback OpenJarvis pairing is independent from the experimental Jarvis Link relay identity. */
    var macApiPaired by mutableStateOf(hasMacApiPairing())
    var macApiSyncing by mutableStateOf(false)
    var macApiLastSyncMs by mutableStateOf(0L)
    var macApiSyncError by mutableStateOf("")
    var localWifiPin by mutableStateOf(runCatching { secureStore.localGatewayPin() }.getOrNull())
    var lastMacApiTransport by mutableStateOf(secureStore.lastMacConnection().second)
    var localWifiSetupRunning by mutableStateOf(false)
    var localWifiSetupMessage by mutableStateOf("")
    var assistantName by mutableStateOf(LinkSettings(app).assistantName)
    var ownerName by mutableStateOf(LinkSettings(app).ownerName)
    var telegram by mutableStateOf<TelegramSnapshot?>(null)
    var telegramRemoteEnabled by mutableStateOf(TelegramBootstrap.isRemoteEnabled(app))
    var session by mutableStateOf(sessions.active())
    var sessionList by mutableStateOf(sessions.all())
    var draft by mutableStateOf("")
    var submitting by mutableStateOf(false)
    var syncing by mutableStateOf(false)
    var decisionInFlight by mutableStateOf(false)
    var decisionNote by mutableStateOf(
        approvalDecisions.values.maxByOrNull { it.updatedAtUnixMs }?.let(ApprovalDecisionPresentation::label).orEmpty(),
    )
    private var currentDecisionApprovalId: String? = null
    @Volatile private var lastMacApiProbeAttemptMs = 0L
    @Volatile private var lastMacTaskEventPollMs = 0L
    @Volatile private var lastSupervisorApprovalPollMs = 0L
    @Volatile private var lastSuccessfulSupervisorApprovalPollMs = 0L
    @Volatile private var approvalProfileGeneration: Long? = null
    @Volatile private var lastSupervisorDecisionPollMs = 0L
    @Volatile private var cachedSupervisorApprovalPairs = emptyList<Pair<Approval, ApprovalReview>>()
    var supervisorResolvedApprovalIds by mutableStateOf<Set<String>>(emptySet())
        private set
    var notice by mutableStateOf("")
    var now by mutableStateOf(System.currentTimeMillis())
    var notificationTarget by mutableStateOf<NotificationTarget?>(null)
        private set
    var notificationRouteVersion by mutableStateOf(0L)
        private set
    var notificationRouteError by mutableStateOf("")
        private set
    var notificationTaskSnapshot by mutableStateOf<JarvisTask?>(null)
        private set
    var notificationTaskLoading by mutableStateOf(false)
        private set
    private var linkApprovalScope: NotificationScope? = null
    private var linkApprovalIds: Set<String> = emptySet()

    /** A tap only selects a verified context. Existing detail buttons still own every decision. */
    fun openNotification(target: NotificationTarget) = ui {
        notificationTarget = target
        notificationTaskSnapshot = null
        notificationTaskLoading = false
        notificationRouteVersion += 1L
        overlay = null
        if (!NotificationBindings.isCurrent(app, target)) {
            notificationRouteError = "This notification belongs to another or no longer paired server. Select its original profile to review it."
            return@ui
        }
        notificationRouteError = ""
        com.jarvis.companion.revenue.RevenueNotificationPolicy.kind(target)?.let { revenue.select(it, target.id) }
        lastMacApiProbeAttemptMs = 0L
        lastSupervisorApprovalPollMs = 0L
        notice = ""
        refreshLocal()
        if (target.scope.source == NotificationPolicy.SUPERVISOR && target.kind == NotificationPolicy.TASK) retryNotificationTarget()
        if (target.scope.source == NotificationPolicy.LINK && LinkBackgroundSync.canRun(app)) syncNow()
    }

    fun rejectNotification(message: String) = ui {
        notificationTarget = null
        notificationTaskSnapshot = null
        notificationRouteError = message
        notificationRouteVersion += 1L
        overlay = null
    }

    fun clearNotificationTarget() = ui {
        notificationTarget = null
        notificationTaskSnapshot = null
        notificationTaskLoading = false
        notificationRouteError = ""
    }

    fun openRevenueApproval(approvalId: String) = ui {
        if (!revenue.verifiedCurrent) { revenue.refresh(force = true); return@ui }
        val scope = NotificationBindings.current(app, NotificationPolicy.SUPERVISOR) ?: return@ui
        val target = NotificationPolicy.target(scope, NotificationPolicy.APPROVAL, approvalId) ?: return@ui
        openNotification(target)
    }

    fun revenueReviewForApproval(review: ApprovalReview): com.jarvis.companion.revenue.RevenueApprovalDetails? =
        supervisorApprovals[review.approvalId]?.takeIf {
            approvalProfileGeneration?.let(secureStore::isVisibleProfileGeneration) == true &&
                it.taskId == review.taskId && it.operationDigest == review.canonicalArgumentsDigest &&
                it.operation == review.operation && it.targetResource == review.target
        }?.revenueDetails

    fun isRevenueApprovalVerified(review: ApprovalReview): Boolean =
        review.operation !in com.jarvis.companion.revenue.RevenueContract.operations || revenueReviewForApproval(review) != null

    fun requestRevenueChanges(review: ApprovalReview, reason: String) = ui {
        if (decisionInFlight || revenue.mutating) return@ui
        val current = approvals.firstOrNull { it.approvalId == review.approvalId } ?: return@ui
        if (!com.jarvis.companion.revenue.RevenueContract.displayedReviewMatches(review, current) || !isApprovalActionable(current)) {
            decisionNote = "Refresh the exact business review before requesting changes."; retryTaskHistory(); return@ui
        }
        val details = revenueReviewForApproval(current) ?: return@ui
        val profile = secureStore.requestProfileSnapshot()?.takeIf { it.generation == approvalProfileGeneration } ?: return@ui
        revenue.requestChanges(details, reason, profile)
    }

    /** One bounded exact-record read; a recent-list window must not make a durable task unreviewable. */
    fun retryNotificationTarget() = ui {
        val target = notificationTarget ?: return@ui
        if (target.scope.source != NotificationPolicy.SUPERVISOR || target.kind != NotificationPolicy.TASK) {
            retryTaskHistory()
            return@ui
        }
        if (notificationTaskLoading || !NotificationBindings.isCurrent(app, target)) return@ui
        val profile = secureStore.requestProfileSnapshot() ?: return@ui
        if (NotificationBindings.supervisor(profile) != target.scope) return@ui
        val version = notificationRouteVersion
        notificationTaskLoading = true
        background(lanes.notification) {
            val result = runCatching { jarvisApi.getNotificationTaskDetail(target.id, profile).task }
            ui {
                if (destroyed || notificationTarget != target || notificationRouteVersion != version ||
                    !secureStore.isVisibleProfileGeneration(profile.generation)
                ) return@ui
                notificationTaskLoading = false
                result.onSuccess { task -> notificationTaskSnapshot = task; notificationRouteError = "" }
                    .onFailure { failure ->
                        notificationRouteError = if ((failure as? ApiException)?.statusCode == 404) "This task is no longer stored on its original server."
                            else "The exact task could not be checked. Its last known record is shown when available; retry after reconnecting."
                    }
            }
        }
    }

    fun notificationApprovalMatches(target: NotificationTarget, review: ApprovalReview): Boolean {
        if (target.kind != NotificationPolicy.APPROVAL || target.id != review.approvalId ||
            !NotificationBindings.isCurrent(app, target)
        ) return false
        return when (target.scope.source) {
            NotificationPolicy.SUPERVISOR -> hasSupervisorApproval(review.approvalId) && isApprovalStateFresh()
            NotificationPolicy.LINK -> linkApprovalScope == target.scope && review.approvalId in linkApprovalIds &&
                !hasSupervisorApproval(review.approvalId)
            else -> false
        }
    }

    fun notificationTaskMatches(target: NotificationTarget, taskId: String, requestId: String): Boolean {
        if (!NotificationBindings.isCurrent(app, target) || !NotificationPolicy.matchesTask(target, taskId, requestId)) return false
        return when (target.scope.source) {
            NotificationPolicy.SUPERVISOR -> notificationTaskSnapshot?.id == taskId || macSupervisorTasks.any { it.id == taskId }
            NotificationPolicy.PHONE -> taskRegistry.any { it["request_id"] == requestId && it["execution_target"] == "PHONE" }
            NotificationPolicy.LINK -> LinkService.runtime(app).notificationTaskRecord(taskId, requestId) != null
            else -> false
        }
    }
    /** Set by the host activity; asks Android for one runtime permission, on the user's tap only. */
    var permissionRequester: ((String) -> Unit)? = null

    var reduceMotion by mutableStateOf(app.getSharedPreferences("jarvis_ui", Context.MODE_PRIVATE).getBoolean("reduce_motion", false))
    var taskNotificationsEnabled by mutableStateOf(LinkSettings(app).taskNotificationsEnabled)
        private set
    fun updateTaskNotificationsEnabled(enabled: Boolean) = ui {
        LinkSettings(app).taskNotificationsEnabled = enabled
        taskNotificationsEnabled = enabled
    }
    var pushNotificationsEnabled by mutableStateOf(secureStore.pushNotificationsEnabled())
        private set
    fun updatePushNotificationsEnabled(enabled: Boolean) = ui {
        val wasEnabled = secureStore.pushNotificationsEnabled()
        secureStore.setPushNotificationsEnabled(enabled)
        pushNotificationsEnabled = enabled
        if (wasEnabled && !enabled) PushNotifications.revoke(app) else PushNotifications.reconcile(app)
        if (enabled && android.os.Build.VERSION.SDK_INT >= 33 && !LinkAlerts.canPost(app)) {
            permissionRequester?.invoke(android.Manifest.permission.POST_NOTIFICATIONS)
        }
    }
    var aiRequestMode by mutableStateOf(loadAiRequestMode())
    var localAiSnapshot by mutableStateOf(localAi.status())
    var localAiRequestRunning by mutableStateOf(false)
    @Volatile private var localAiRequestId: String? = null

    private fun loadAiRequestMode(): LocalAiRequestMode = runCatching {
        LocalAiRequestMode.valueOf(app.getSharedPreferences("jarvis_ai_routing", Context.MODE_PRIVATE).getString("mode", null) ?: "AUTO")
    }.getOrDefault(LocalAiRequestMode.AUTO)

    fun updateAiRequestMode(mode: LocalAiRequestMode) = ui {
        app.getSharedPreferences("jarvis_ai_routing", Context.MODE_PRIVATE).edit().putString("mode", mode.name).apply()
        aiRequestMode = mode
        PushNotifications.reconcile(app)
    }

    fun updateAssistantName(value: String): Boolean {
        val normalized = AssistantNamePolicy.normalize(value) ?: return false
        return runCatching {
            LinkSettings(app).assistantName = normalized
            ui { assistantName = normalized }
        }.isSuccess
    }

    fun updateOwnerName(value: String): Boolean {
        val normalized = OwnerNamePolicy.normalize(value) ?: return false
        return runCatching {
            LinkSettings(app).ownerName = normalized
            ui { ownerName = normalized }
        }.isSuccess
    }

    /**
     * Authenticates and stores the Mac's local HTTPS gateway pin over the existing paired route.
     * It does not enroll a device or alter the existing device token. Initial verification normally
     * requires the current USB reverse connection so the Mac can prove its identity out of band.
     */
    fun verifyLocalWifiGateway() = ui {
        if (localWifiSetupRunning) return@ui
        if (!hasMacApiPairing()) {
            localWifiSetupMessage = "Pair this phone with the Mac before setting up Wi-Fi."
            return@ui
        }
        if (android.os.Build.VERSION.SDK_INT >= 37 &&
            app.checkSelfPermission("android.permission.ACCESS_LOCAL_NETWORK") != android.content.pm.PackageManager.PERMISSION_GRANTED
        ) {
            permissionRequester?.invoke("android.permission.ACCESS_LOCAL_NETWORK")
            localWifiSetupMessage = "Allow local network access, then verify again. The USB connection is unchanged."
            return@ui
        }
        localWifiSetupRunning = true
        localWifiSetupMessage = "Verifying the paired Mac's Wi-Fi identity over the current USB/loopback route…"
        background(lanes.local) {
            val result = runCatching { jarvisApi.pinLocalGatewayIdentity() }
            ui {
                localWifiSetupRunning = false
                localWifiPin = result.getOrNull() ?: runCatching { secureStore.localGatewayPin() }.getOrNull()
                localWifiSetupMessage = result.fold(
                    onSuccess = { "Mac identity verified. Wi-Fi requests use the pinned gateway when it is reachable." },
                    onFailure = { failure ->
                        failure.message?.takeIf { it.isNotBlank() }
                            ?: "The Mac Wi-Fi identity could not be verified. Check the paired connection and try again."
                    },
                )
            }
        }
    }

    fun importLocalModel(uri: android.net.Uri, licenseAccepted: Boolean) = ui {
        if (!licenseAccepted || submitting) return@ui
        submitting = true
        notice = "Importing and loading the selected model in app-private storage…"
        background(lanes.local) {
            val result = runCatching {
                val stream = app.contentResolver.openInputStream(uri) ?: error("The selected model file could not be opened.")
                stream.use { localAi.importSelectedModel(it, licenseAccepted = true) }
            }
            ui {
                submitting = false
                localAiSnapshot = localAi.status()
                notice = result.fold(
                    onSuccess = { "Local model imported and loaded. Exact Mac actions still use the supervisor approval system." },
                    onFailure = { localModelError(it) },
                )
            }
        }
    }

    fun loadLocalModel() = ui {
        if (submitting) return@ui
        submitting = true
        notice = "Loading the local model…"
        background(lanes.local) {
            val result = runCatching { localAi.loadInstalledModel() }
            ui {
                submitting = false
                localAiSnapshot = localAi.status()
                notice = result.fold(
                    onSuccess = { "Local model is loaded on this phone." },
                    onFailure = { localModelError(it) },
                )
            }
        }
    }

    fun unloadLocalModel() = ui {
        val result = runCatching { localAi.unload() }
        localAiSnapshot = localAi.status()
        notice = result.fold({ "Local model unloaded from memory." }, { localModelError(it) })
    }

    fun cancelLocalAi() = ui {
        if (!localAiRequestRunning) return@ui
        localAi.cancel()
        localAiRequestId?.let { id ->
            localHistory.recordResult(id, "CANCELLED", "", "Cancelled on this phone.", System.currentTimeMillis())
        }
        localAiRequestRunning = false
        localAiRequestId = null
        entries = mergeEntries(entries, localHistory.all())
        notice = "On-device request cancelled."
    }

    fun updateReduceMotion(value: Boolean) {
        app.getSharedPreferences("jarvis_ui", Context.MODE_PRIVATE).edit().putBoolean("reduce_motion", value).apply()
        reduceMotion = value
    }

    /** Requests in the open conversation, oldest first. */
    fun entriesInSession(): List<Map<String, Any>> =
        entries.filter { sessions.sessionOf(it["message_id"] as? String ?: "") == session.id }

    fun requestCount(sessionId: String): Int =
        entries.count { sessions.sessionOf(it["message_id"] as? String ?: "") == sessionId }

    fun latestRequestText(sessionId: String): String =
        entries.lastOrNull { sessions.sessionOf(it["message_id"] as? String ?: "") == sessionId }
            ?.get("text") as? String ?: ""

    /** Whether any request is still open. This is a lock-free read; disk hydration happens in refreshLocal. */
    fun hasActiveWork(): Boolean = LinkSyncPolicy.hasActiveWorkFromSnapshot(
        visibleEntries = entries,
        durableHasActiveWork = runtimeActivitySnapshot?.hasActiveWork,
    )

    fun hasRunningWork(): Boolean = entries.any {
        it["transport"] != "local" && (it["state"] as? String) in setOf("CREATED", "PLANNING", "RUNNING", "VERIFYING")
    }

    fun hasPendingTelegramWork(): Boolean = runtimeActivitySnapshot?.let {
        it.hasPendingTelegramWork || it.queuedOutboxMessages > 0
    } ?: true

    fun isApprovalStateFresh(): Boolean {
        val syncedAt = lastSuccessfulSupervisorApprovalPollMs
        return syncedAt > 0L && System.currentTimeMillis() - syncedAt <= APPROVAL_STATE_STALE_AFTER_MS &&
            approvalProfileGeneration?.let(secureStore::isVisibleProfileGeneration) == true
    }

    internal fun isSupervisorApprovalPending(review: ApprovalReview): Boolean =
        isApprovalStateFresh() && cachedSupervisorApprovalPairs.any { (approval, confirmed) ->
            approval.status == "PENDING" && confirmed.approvalId == review.approvalId &&
                com.jarvis.companion.revenue.RevenueContract.displayedReviewMatches(confirmed, review) &&
                com.jarvis.companion.revenue.RevenueContract.supervisorReviewMatches(approval, review)
        } && review.approvalId !in supervisorResolvedApprovalIds && review.expiresAtUnixMs > maxOf(now, System.currentTimeMillis())

    fun isApprovalActionable(review: ApprovalReview): Boolean =
        isSupervisorApprovalPending(review) && isRevenueApprovalVerified(review) && ApprovalDecisionPresentation.isActionable(
            expiresAtUnixMs = review.expiresAtUnixMs,
            nowUnixMs = now,
            decision = approvalDecisionStatus(review.approvalId),
            supervisorResolved = review.approvalId in supervisorResolvedApprovalIds,
        )

    fun shouldRunLinkSync(): Boolean {
        val settings = LinkSettings(app)
        if (settings.mode != com.jarvis.companion.link.LinkMode.TEST_RELAY) return true
        val lanHealthy = macApiPaired && lastMacApiTransport == "wifi" && macApiSyncError.isBlank()
        val snapshot = runtimeActivitySnapshot?.let {
            it.hasPendingTelegramWork to it.queuedOutboxMessages
        }
        return LinkSyncPolicy.shouldRunLinkSyncFromSnapshot(lanHealthy, snapshot)
    }

    fun retryTaskHistory() {
        lastMacApiProbeAttemptMs = 0L
        lastSupervisorApprovalPollMs = 0L
        refreshLocal()
    }

    fun refreshLocal(): Unit = background {
        val historyBinding = currentApprovalHistoryBinding()
        val currentWifiPin = runCatching { secureStore.localGatewayPin() }.getOrNull()
        val runtime = LinkService.runtime(app)
        var conversation = runtime.conversation()
        val profile = runCatching { secureStore.requestProfileSnapshot() }.getOrNull()
        val pairedToMac = profile != null
        var reachableAt = macApiLastSyncMs
        var apiError = macApiSyncError
        var apiApprovalPairs = cachedSupervisorApprovalPairs
        var resolvedApprovalIdsSnapshot = supervisorResolvedApprovalIds
        var macTasksSnapshot = macSupervisorTasks
        if (profile != null) {
            if (restoredTaskHistoryGeneration != profile.generation) {
                restoredTaskHistoryGeneration = profile.generation
                val cachedHistory = runCatching { companionHistory.readTaskSnapshot(profile) }.getOrNull()
                if (cachedHistory != null) {
                    macTasksSnapshot = cachedHistory.tasks
                    if (reachableAt <= 0L) reachableAt = cachedHistory.savedAtMs
                }
            }
            val probeTime = System.currentTimeMillis()
            var historyState = taskHistoryAvailability
            if (probeTime - lastMacApiProbeAttemptMs >= MAC_API_PROBE_INTERVAL_MS) {
                lastMacApiProbeAttemptMs = probeTime
                val savedTasks = macTasksSnapshot
                val inFlightState = when {
                    historyState == HistoryAvailability.READY -> HistoryAvailability.READY
                    savedTasks.isEmpty() && historyState == HistoryAvailability.LOADING -> HistoryAvailability.LOADING
                    else -> HistoryAvailability.RECONNECTING
                }
                ui {
                    if (!secureStore.isVisibleProfileGeneration(profile.generation)) return@ui
                    macSupervisorTasks = savedTasks
                    taskHistoryAvailability = inFlightState
                    macApiSyncing = true
                }
                runCatching { jarvisApi.getTasks("all") }
                    .onSuccess { tasks ->
                        val fetchedAt = System.currentTimeMillis()
                        runCatching { companionHistory.saveTasks(profile, tasks, fetchedAt) }
                            .onSuccess { LinkAlerts.notifySupervisorTaskUpdates(app, profile, tasks) }
                        macTasksSnapshot = tasks
                        reachableAt = fetchedAt
                        apiError = ""
                        historyState = HistoryAvailability.READY
                    }
                    .onFailure { failure ->
                        val error = failure as? ApiException
                        historyState = historyFailure(error?.statusCode, error?.transportUnavailable == true)
                        apiError = historyState.message(macTasksSnapshot.isNotEmpty()).orEmpty()
                        lastSuccessfulSupervisorApprovalPollMs = 0L
                    }
                val nextTasks = macTasksSnapshot
                val nextState = historyState
                ui {
                    if (!secureStore.isVisibleProfileGeneration(profile.generation)) return@ui
                    macSupervisorTasks = nextTasks
                    taskHistoryAvailability = nextState
                    macApiSyncing = false
                }
            }
            if (!secureStore.isCurrentProfileGeneration(profile.generation)) return@background
            // Avoid one additional network timeout for each pending record when the paired route is unavailable.
            if (historyState == HistoryAvailability.READY) {
                // Reconcile only requests previously submitted by this phone using their original idempotency keys.
                // A lost HTTP response therefore observes the same task rather than creating a duplicate.
                val eventPollNow = System.currentTimeMillis()
                val pollMacEvents = eventPollNow - lastMacTaskEventPollMs >= MAC_TASK_EVENT_POLL_INTERVAL_MS
                if (pollMacEvents) lastMacTaskEventPollMs = eventPollNow
                conversation.filter { row -> shouldReconcileApiTask(row, eventPollNow) }.forEach { row ->
                    val id = row["message_id"] as? String ?: return@forEach
                    runCatching { jarvisApi.getLinkTaskStatus(id) }
                        .onSuccess { result ->
                            if (result.state == "NEEDS_REVIEW" || !runtime.reconcileMissingApiTaskResult(
                                    id, result.taskId, result.state, result.summary, result.finalResultAvailable,
                                )
                            ) {
                                runtime.recordLocalTaskResult(
                                    id, result.taskId, result.state, result.summary, result.finalResultAvailable,
                                )
                            }
                            if (pollMacEvents && result.taskId.matches(Regex("[0-9a-f]{32}")) && result.state.uppercase() in ActiveStates) {
                                runCatching { jarvisApi.getTaskDetail(result.taskId) }.onSuccess { detail ->
                                    detail.events.forEach { event ->
                                        runtime.recordTaskLifecycle(id, result.taskId, event.state, event.message, "MAC", "${result.taskId}:api:${event.id}")
                                    }
                                }.onFailure { failure ->
                                    android.util.Log.w("JarvisTasks", "event=mac_task_events_unavailable task=${result.taskId.take(8)} type=${failure.javaClass.simpleName}")
                                }
                            }
                        }
                        .onFailure { failure ->
                            if (row["result_delivery_state"] == "PENDING") {
                                runCatching { runtime.deferTaskResultDelivery(id) }
                            }
                            // Preserve an ambiguous in-flight state on transport errors; never report false failure.
                            if (failure is ApiException && failure.statusCode == 404) {
                                runtime.recordLocalTaskResult(id, "", "FAILED", "The Mac no longer has this task record.")
                            } else if (failure !is ApiException || failure.statusCode != null) {
                                apiError = "The Mac task status could not be confirmed yet."
                            }
                        }
                }
                val approvalPollTime = System.currentTimeMillis()
                if (approvalPollTime - lastSupervisorApprovalPollMs >= SUPERVISOR_APPROVAL_POLL_INTERVAL_MS) {
                    lastSupervisorApprovalPollMs = approvalPollTime
                    runCatching {
                        val listed = jarvisApi.getApprovalReviews()
                        val requested = notificationTarget?.takeIf {
                            it.kind == NotificationPolicy.APPROVAL && it.scope == NotificationBindings.supervisor(profile)
                        }
                        if (requested != null && listed.none { it.first.id == requested.id }) {
                            // A notification may refer to a pending approval outside the list's 100-row window.
                            val exact = runCatching { jarvisApi.getNotificationApprovalReview(requested.id, profile) }.getOrNull()
                            if (exact != null && exact.first.status == "PENDING") listed + exact else listed
                        } else listed
                    }
                        .onSuccess { latest ->
                            approvalProfileGeneration = profile.generation
                            lastSuccessfulSupervisorApprovalPollMs = System.currentTimeMillis()
                            val currentPending = latest.filter { (approval, _) -> approval.status == "PENDING" }
                            val latestIds = currentPending.mapTo(mutableSetOf()) { (approval, _) -> approval.id }
                            val resolvedNow = linkedSetOf<String>()
                            val stillPending = mutableListOf<Pair<Approval, ApprovalReview>>()
                            val candidates = linkedMapOf<String, ApprovalReview>()
                            cachedSupervisorApprovalPairs.forEach { (_, review) ->
                                candidates[review.approvalId] = review
                            }
                            runtime.pendingApprovals().forEach { review ->
                                candidates.putIfAbsent(review.approvalId, review)
                            }
                            candidates.values.filter { it.approvalId !in latestIds }.forEach { review ->
                                val result = runCatching { jarvisApi.getNotificationApprovalReview(review.approvalId, profile) }
                                val current = result.getOrNull()?.first
                                when {
                                    current?.status == "PENDING" -> stillPending += requireNotNull(result.getOrNull())
                                    current == null -> {
                                        val failure = result.exceptionOrNull()
                                        if ((failure as? ApiException)?.statusCode == 404) resolvedNow += review.approvalId
                                    }
                                    else -> resolvedNow += review.approvalId
                                }
                            }
                            resolvedApprovalIdsSnapshot = resolvedApprovalIdsSnapshot + resolvedNow
                            apiApprovalPairs = currentPending + stillPending.filterNot { (approval, _) ->
                                approval.id in resolvedApprovalIdsSnapshot
                            }
                            cachedSupervisorApprovalPairs = apiApprovalPairs
                            if (BuildConfig.DEBUG) android.util.Log.i("JarvisApprovals", "event=supervisor_approvals_received count=${apiApprovalPairs.size} resolved=${resolvedNow.size}")
                        }
                        .onFailure { failure ->
                            lastSuccessfulSupervisorApprovalPollMs = 0L
                            if (BuildConfig.DEBUG) android.util.Log.w(
                                "JarvisApprovals",
                                "event=supervisor_approvals_failed type=${failure.javaClass.simpleName} status=${(failure as? ApiException)?.statusCode}",
                            )
                            if (failure !is ApiException || failure.statusCode != null) {
                                apiError = failure.message ?: "Pending Mac approvals could not be checked."
                            }
                        }
                }
                retryPendingGoalApprovalResolutions()
            }
        }
        conversation = runtime.conversation()
        ensureLocalTaskEventWatches(conversation)
        val pendingLinkSnapshot = runtime.notificationApprovals()
        val pending = pendingLinkSnapshot?.second.orEmpty()
        val pendingLinkScope = pendingLinkSnapshot?.first?.let { NotificationBindings.link(app, it) }
        val combinedApprovals = linkedMapOf<String, ApprovalReview>()
        pending.filter { review ->
            ApprovalDecisionPresentation.isActionable(
                review.expiresAtUnixMs,
                now,
                approvalDecisionStatus(review.approvalId),
                review.approvalId in resolvedApprovalIdsSnapshot,
            )
        }.forEach { combinedApprovals[it.approvalId] = it }
        apiApprovalPairs.map { it.second }.filter { review ->
            ApprovalDecisionPresentation.isActionable(
                review.expiresAtUnixMs,
                now,
                approvalDecisionStatus(review.approvalId),
                review.approvalId in resolvedApprovalIdsSnapshot,
            )
        }
            .forEach { combinedApprovals[it.approvalId] = it }
        val directApprovalMap = apiApprovalPairs.associate { (approval, _) -> approval.id to approval }
        val updatesSnapshot = runtime.recentUpdates()
        val taskRegistrySnapshot = runtime.taskRegistry()
        val taskEventSnapshot = runtime.taskEventHistory()
        LinkAlerts.notifyPhoneTaskUpdates(app, taskEventSnapshot, taskRegistrySnapshot)
        val decisionIds = (approvalDecisions.keys + combinedApprovals.keys).distinct()
        val runtimeDecisionStates = decisionIds.mapNotNull { id ->
            runtime.approvalDecisionState(id)?.let { id to it }
        }.toMap()
        val supervisorDecisionStates = reconcileSupervisorDecisionStates(conversation, profile)
        val status = runtime.status()
        runtimeActivitySnapshot = RuntimeActivitySnapshot(
            hasActiveWork = LinkSyncPolicy.hasActiveWork(emptyList(), conversation),
            hasPendingTelegramWork = LinkSyncPolicy.hasPendingTelegramWork(conversation, System.currentTimeMillis()),
            queuedOutboxMessages = status.outboxSize,
        )
        val (syncAt, syncError) = runtime.lastSync()
        val snapshot = TelegramSession.controller?.snapshot()
        val currentApiTransport = secureStore.lastMacConnection().second
        ui {
            if (profile != null && !secureStore.isVisibleProfileGeneration(profile.generation)) return@ui
            if (profile == null && hasMacApiPairing()) return@ui
            if (historyBinding != currentApprovalHistoryBinding()) {
                reloadApprovalHistory(); refreshLocal(); return@ui
            }
            localWifiPin = currentWifiPin
            lastMacApiTransport = currentApiTransport
            val nextEntries = mergeEntries(conversation, localHistory.all())
            val newlyVisibleTerminal = nextEntries.filter { row ->
                if (row["transport"] == "local" || !LinkSyncPolicy.isTerminalDeliveryState(row["state"] as? String)) return@filter false
                val id = row["message_id"] as? String ?: return@filter false
                val previous = entries.firstOrNull { it["message_id"] == id }
                !LinkSyncPolicy.isTerminalDeliveryState(previous?.get("state") as? String)
            }
            entries = nextEntries
            taskUpdates = updatesSnapshot
            taskRegistry = taskRegistrySnapshot
            taskEventHistory = taskEventSnapshot
            macSupervisorTasks = macTasksSnapshot
            if (profile == null) taskHistoryAvailability = HistoryAvailability.UNPAIRED
            localAiSnapshot = localAi.status()
            approvals = combinedApprovals.values.toList()
            reloadApprovalHistory()
            linkApprovalScope = pendingLinkScope
            linkApprovalIds = pending.mapTo(mutableSetOf()) { it.approvalId }
            supervisorApprovals = directApprovalMap
            supervisorResolvedApprovalIds = resolvedApprovalIdsSnapshot
            reconcileRuntimeDecisionStates(pending, runtimeDecisionStates)
            reconcileSupervisorDecisionResults(supervisorDecisionStates)
            reconcileApprovalDecisions(updatesSnapshot)
            linkStatus = status
            lastSyncMs = syncAt
            lastSyncError = syncError
            macApiPaired = pairedToMac
            macApiLastSyncMs = reachableAt
            macApiSyncError = apiError
            if (snapshot != null) telegram = snapshot
            sessionList = sessions.all()
            newlyVisibleTerminal.forEach(::logTerminalVisible)
        }
    }

    /**
     * Projects events that a transport has already authenticated and durably persisted. The WSS event
     * client may call this after its cursor/ACK transaction; it performs no network request and emits
     * no notification. Telegram continues to use [refreshLocal] after its normal Link sync.
     */
    fun refreshPersistedLinkState() = background(lanes.local) {
        val runtime = LinkService.runtime(app)
        val conversation = runtime.conversation()
        val updates = runtime.recentUpdates()
        val registry = runtime.taskRegistry()
        val eventHistory = runtime.taskEventHistory()
        val status = runtime.status()
        runtimeActivitySnapshot = RuntimeActivitySnapshot(
            hasActiveWork = LinkSyncPolicy.hasActiveWork(emptyList(), conversation),
            hasPendingTelegramWork = LinkSyncPolicy.hasPendingTelegramWork(conversation, System.currentTimeMillis()),
            queuedOutboxMessages = status.outboxSize,
        )
        ui {
            val nextEntries = mergeEntries(conversation, localHistory.all())
            val newlyVisibleTerminal = nextEntries.filter { row ->
                if (row["transport"] == "local" || !LinkSyncPolicy.isTerminalDeliveryState(row["state"] as? String)) return@filter false
                val id = row["message_id"] as? String ?: return@filter false
                val previous = entries.firstOrNull { it["message_id"] == id }
                !LinkSyncPolicy.isTerminalDeliveryState(previous?.get("state") as? String)
            }
            entries = nextEntries
            taskUpdates = updates
            taskRegistry = registry
            taskEventHistory = eventHistory
            linkStatus = status
            newlyVisibleTerminal.forEach(::logTerminalVisible)
        }
    }

    /**
     * Starts DNS-SD only for an already-paired, pinned gateway. DNS-SD remains an untrusted hint;
     * the WSS client validates the saved certificate fingerprint and exact DNS SAN before sending
     * the existing paired bearer. No address scanning or permission prompt is initiated here.
     */
    private fun ensureLocalMacDiscovery() {
        if (android.os.Build.VERSION.SDK_INT >= 37 && !LocalGatewayDiscovery.localNetworkPermissionGranted(app)) {
            ui { lanTransportStatus = "Local network permission required" }
            return
        }
        val profile = runCatching { secureStore.requestProfileSnapshot() }.getOrNull()
        val pin = profile?.localGatewayPin
        if (pin == null) {
            ui { lanTransportStatus = "No verified Mac Wi-Fi identity" }
            return
        }
        runCatching {
            secureStore.withCurrentRequestProfile(profile) {
                synchronized(localTaskEventLock) {
                    if (localMacDiscoverySession != null || destroyed) return@withCurrentRequestProfile
                    val session = localMacDiscovery.start(
                        LocalMacDiscoveryListener { snapshot -> onLocalMacDiscoverySnapshot(snapshot, profile.generation) },
                    )
                    if (secureStore.isCurrentProfileGeneration(profile.generation)) localMacDiscoverySession = session
                    else runCatching { session.close() }
                }
            }
        }.onFailure {
            ui { lanTransportStatus = "Mac profile changed; discovery will restart after refresh" }
        }
    }

    private fun onLocalMacDiscoverySnapshot(snapshot: LocalMacDiscoverySnapshot, profileGeneration: Long) {
        runCatching {
            secureStore.withCurrentProfileGeneration(profileGeneration) {
                handleLocalMacDiscoverySnapshot(snapshot)
            }
        }
    }

    private fun handleLocalMacDiscoverySnapshot(snapshot: LocalMacDiscoverySnapshot) {
        val pin = runCatching { secureStore.localGatewayPin() }.getOrNull()
        val matching = if (pin == null) emptyList() else snapshot.gateways.filter {
            it.advertisedTlsHostname.equals(pin.hostname, ignoreCase = true) && it.port == pin.port
        }
        // Multiple advertisements claiming the same pinned identity are ambiguous; wait for a single candidate.
        val selected = matching.singleOrNull()
        discoveredPinnedMac = selected
        ui {
            lanTransportStatus = when {
                snapshot.status == LocalMacDiscoveryStatus.LOCAL_NETWORK_PERMISSION_REQUIRED -> "Local network permission required"
                snapshot.status == LocalMacDiscoveryStatus.ERROR -> "Mac discovery unavailable"
                selected != null -> "Paired Mac found; verifying pinned connection"
                snapshot.status == LocalMacDiscoveryStatus.DISCOVERING -> "Searching for paired Mac"
                snapshot.gateways.isNotEmpty() -> "Unverified Mac advertisement found"
                else -> "Paired Mac not found on this LAN"
            }
        }
        val sessions = synchronized(localTaskEventLock) { localTaskEventSessions.values.toList() }
        sessions.forEach { session -> runCatching { session.updateDiscoveredGateway(selected) } }
        if (snapshot.status == LocalMacDiscoveryStatus.ERROR || snapshot.status == LocalMacDiscoveryStatus.UNAVAILABLE) {
            val failed = synchronized(localTaskEventLock) { localMacDiscoverySession.also { localMacDiscoverySession = null } }
            runCatching { failed?.close() }
        }
    }

    private val localTaskEventPersister = object : TaskEventPersister {
        override fun persistEvent(event: TaskEventEnvelope): Boolean = runCatching {
            val runtime = LinkService.runtime(app)
            runtime.persistTaskEventStreamEvent(
                requestId = event.idempotencyKey,
                supervisorTaskId = event.supervisorTaskId,
                sequence = event.sequence,
                eventType = event.event.state,
                createdAt = event.event.at,
                taskState = event.taskState,
                summary = event.event.message,
                toolName = event.event.toolName,
                durationMs = event.event.durationMs,
            )
            true
        }.getOrElse { failure ->
            android.util.Log.w("JarvisLanEvents", "event=persist_failed type=${failure.javaClass.simpleName}")
            false
        }

        override fun persistCheckpoint(checkpoint: TaskEventCursorCheckpoint): Boolean = runCatching {
            val runtime = LinkService.runtime(app)
            runtime.persistTaskEventStreamCheckpoint(
                requestId = checkpoint.idempotencyKey,
                supervisorTaskId = checkpoint.supervisorTaskId,
                sequence = checkpoint.sequence,
            )
            true
        }.getOrElse { failure ->
            android.util.Log.w("JarvisLanEvents", "checkpoint_persist_failed type=${failure.javaClass.simpleName}")
            false
        }
    }

    private fun startLocalTaskEventWatch(requestId: String, supervisorTaskId: String) {
        if (!requestId.matches(Regex("[A-Za-z0-9._~-]{16,128}")) || !supervisorTaskId.matches(Regex("[0-9a-f]{32}"))) return
        if (!LocalGatewayDiscovery.localNetworkPermissionGranted(app)) return
        val requestProfile = secureStore.requestProfileSnapshot() ?: return
        ensureLocalMacDiscovery()
        synchronized(localTaskEventLock) {
            if (destroyed || requestId in localTaskEventSessions || requestId in localTaskEventStarts ||
                localTaskEventSessions.size + localTaskEventStarts.size >= MAX_LOCAL_TASK_EVENT_SESSIONS
            ) return
            localTaskEventStarts += requestId
        }
        val runtime = LinkService.runtime(app)
        val profileBoundPersister = object : TaskEventPersister {
            override fun persistEvent(event: TaskEventEnvelope): Boolean = runCatching {
                secureStore.withCurrentProfileGeneration(requestProfile.generation) {
                    localTaskEventPersister.persistEvent(event)
                }
            }.getOrDefault(false)

            override fun persistCheckpoint(checkpoint: TaskEventCursorCheckpoint): Boolean = runCatching {
                secureStore.withCurrentProfileGeneration(requestProfile.generation) {
                    localTaskEventPersister.persistCheckpoint(checkpoint)
                }
            }.getOrDefault(false)
        }
        val session = runCatching {
            secureStore.withCurrentRequestProfile(requestProfile) {
                val opened = localTaskEventChannel.open(
                    idempotencyKey = requestId,
                    persistedCursor = { runtime.taskEventStreamCursor(requestId) },
                    persister = profileBoundPersister,
                    listener = object : TaskEventChannelListener {
                        override fun onState(state: TaskEventChannelState, safeDiagnosticCode: String?) {
                            if (state == TaskEventChannelState.CONNECTED) ui { lanTransportStatus = "Connected to paired Mac over LAN" }
                            else if (state == TaskEventChannelState.FAILED) {
                                val code = safeDiagnosticCode?.takeIf { it.matches(Regex("[A-Z0-9_]{1,48}")) } ?: "UNAVAILABLE"
                                ui { lanTransportStatus = "LAN events unavailable ($code); existing transport remains active" }
                                closeLocalTaskEventWatch(requestId)
                            }
                        }

                        override fun onEventPersisted(event: TaskEventEnvelope) {
                            refreshPersistedLinkState()
                            if (isTerminalTaskEvent(event.event.state, event.taskState)) {
                                closeLocalTaskEventWatch(event.idempotencyKey)
                                if (event.event.state == "link_task.completed" || event.taskState == "COMPLETED") {
                                    refreshLocal()
                                }
                            }
                        }

                        override fun onCheckpointPersisted(checkpoint: TaskEventCursorCheckpoint) {
                            refreshPersistedLinkState()
                        }
                    },
                )
                synchronized(localTaskEventLock) {
                    localTaskEventStarts.remove(requestId)
                    if (destroyed || !secureStore.isCurrentProfileGeneration(requestProfile.generation)) {
                        opened.close()
                    } else {
                        localTaskEventSessions[requestId] = opened
                        discoveredPinnedMac?.let { runCatching { opened.updateDiscoveredGateway(it) } }
                    }
                }
                opened
            }
        }.getOrElse { failure ->
            synchronized(localTaskEventLock) { localTaskEventStarts.remove(requestId) }
            android.util.Log.w("JarvisLanEvents", "event=watch_open_failed type=${failure.javaClass.simpleName}")
            return
        }
        if (!secureStore.isCurrentProfileGeneration(requestProfile.generation)) {
            closeLocalTaskEventWatch(requestId)
            runCatching { session.close() }
        }
    }

    private fun closeLocalTaskEventWatch(requestId: String) {
        val session = synchronized(localTaskEventLock) { localTaskEventSessions.remove(requestId) }
        session?.close()
        if (session != null && synchronized(localTaskEventLock) { localTaskEventSessions.isEmpty() }) {
            ui { lanTransportStatus = "LAN task stream idle; authenticated fallback remains available" }
        }
    }

    /** Called synchronously before SecureStore commits a different host/token/pin generation. */
    private fun closeProfileBoundTransports() {
        val captured = synchronized(localTaskEventLock) {
            localTaskEventStarts.clear()
            val sessions = localTaskEventSessions.values.toList()
            val discovery = localMacDiscoverySession
            localMacDiscoverySession = null
            sessions to discovery
        }
        var closeFailed = false
        captured.first.forEach { session ->
            runCatching { session.close() }
                .onSuccess {
                    synchronized(localTaskEventLock) {
                        localTaskEventSessions.entries.removeAll { it.value === session }
                    }
                }
                .onFailure { closeFailed = true }
        }
        runCatching { captured.second?.close() }.onFailure {
            closeFailed = true
            synchronized(localTaskEventLock) {
                if (localMacDiscoverySession == null) localMacDiscoverySession = captured.second
            }
        }
        discoveredPinnedMac = null
        ui { lanTransportStatus = "Mac profile changed; refreshing its authenticated connection" }
        if (closeFailed) throw IllegalStateException("An old Mac transport could not be closed safely.")
    }

    private fun ensureLocalTaskEventWatches(conversation: List<Map<String, Any>>) {
        LinkSyncPolicy.taskEventWatchCandidates(conversation, MAX_LOCAL_TASK_EVENT_SESSIONS)
            .forEach { (requestId, taskId) -> startLocalTaskEventWatch(requestId, taskId) }
    }

    private fun isTerminalTaskEvent(eventType: String, taskState: String?): Boolean =
        taskState?.uppercase() in TERMINAL_SUPERVISOR_TASK_STATES || eventType in TERMINAL_TASK_EVENT_TYPES

    private fun logTerminalVisible(row: Map<String, Any>) {
        val id = row["message_id"] as? String ?: return
        val createdAt = (row["created_at_unix_ms"] as? Number)?.toLong() ?: 0L
        val persistedAt = (row["updated_at_unix_ms"] as? Number)?.toLong() ?: 0L
        val nowMs = System.currentTimeMillis()
        val requestHash = java.security.MessageDigest.getInstance("SHA-256")
            .digest(id.toByteArray(Charsets.UTF_8)).take(6).joinToString("") { "%02x".format(it.toInt() and 0xff) }
        val visibleState = (row["state"] as? String)?.uppercase()?.takeIf { it.matches(Regex("[A-Z_]{1,32}")) } ?: "UNKNOWN"
        android.util.Log.i(
            "JarvisDelivery",
            "event=terminal_visible request_hash=$requestHash state=$visibleState request_to_ui_ms=${if (createdAt > 0) (nowMs - createdAt).coerceAtLeast(0) else -1} persisted_to_ui_ms=${if (persistedAt > 0) (nowMs - persistedAt).coerceAtLeast(0) else -1}",
        )
    }

    /** Telegram reports every change through the session listener; this keeps the latest snapshot. */
    fun onTelegramSnapshot(snapshot: TelegramSnapshot) = ui { telegram = snapshot }

    /** User-controlled remote transport. Disabling it preserves the authenticated TDLib session and local tasks. */
    fun updateTelegramRemoteEnabled(enabled: Boolean) = ui {
        TelegramBootstrap.setRemoteEnabled(app, enabled)
        telegramRemoteEnabled = TelegramBootstrap.isRemoteEnabled(app)
        notice = if (telegramRemoteEnabled) {
            if (telegram == null) "Telegram remote access enabled. Open Telegram setup to sign in if needed."
            else "Telegram remote access enabled."
        } else {
            "Telegram remote access disabled. Local Mac Wi-Fi and USB remain available; Telegram sign-in data was kept."
        }
    }

    /** Retries queued sends and polls the Mac for updates. Safe to call repeatedly; only one sync runs at a time. */
    fun loadTaskArtifacts(taskId: String) = ui {
        if (!taskId.matches(Regex("[0-9a-f]{32}")) || taskId in artifactLoadingTasks) return@ui
        val traceId = entries.firstOrNull { it["task_id"] == taskId }
            ?.get("message_id") as? String
        val trace = traceId?.let(PerformanceTrace::requestId).orEmpty()
        artifactLoadingTasks = artifactLoadingTasks + taskId
        background(lanes.sync) {
            val startedNs = System.nanoTime()
            if (trace.isNotBlank()) PerformanceTrace.mark(trace, "artifact_list_start")
            val result = runCatching { jarvisApi.getTaskArtifacts(taskId, trace.takeIf { it.isNotBlank() }) }
            ui {
                artifactLoadingTasks = artifactLoadingTasks - taskId
                result.onSuccess { artifacts ->
                    taskArtifacts = taskArtifacts + (taskId to artifacts)
                    if (trace.isNotBlank()) PerformanceTrace.mark(
                        trace,
                        "artifact_list_ready",
                        java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startedNs),
                        "count=${artifacts.size}",
                    )
                    notice = if (artifacts.isEmpty()) "No downloadable archive is recorded for this completed task."
                    else "${artifacts.size} verified project archive${if (artifacts.size == 1) "" else "s"} available."
                }.onFailure { failure -> notice = deliveryError(failure) }
            }
        }
    }

    fun saveTaskArtifact(artifact: TaskArtifact, destination: android.net.Uri) = ui {
        notice = "Downloading and verifying ${artifact.fileName}…"
        val requestId = entries.firstOrNull { it["task_id"] == artifact.taskId }
            ?.get("message_id") as? String
        val trace = requestId?.let(PerformanceTrace::requestId).orEmpty()
        background(lanes.sync) {
            val saveStartedNs = System.nanoTime()
            if (trace.isNotBlank()) PerformanceTrace.mark(trace, "artifact_save_start")
            val result = runCatching {
                val bytes = jarvisApi.downloadTaskArtifact(artifact, trace.takeIf { it.isNotBlank() })
                val output = app.contentResolver.openOutputStream(destination, "wt")
                    ?: error("Android could not open the selected save location.")
                output.use { it.write(bytes) }
                val savedDigest = app.contentResolver.openInputStream(destination)?.use { input ->
                    val digest = java.security.MessageDigest.getInstance("SHA-256")
                    val buffer = ByteArray(32 * 1024)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        digest.update(buffer, 0, count)
                    }
                    digest.digest().joinToString("") { "%02x".format(it) }
                } ?: error("Android could not verify the saved archive.")
                check(savedDigest == artifact.archiveSha256) { "The saved archive failed its SHA-256 check." }
                if (trace.isNotBlank()) PerformanceTrace.mark(
                    trace,
                    "artifact_document_verified",
                    java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - saveStartedNs),
                    "bytes=${bytes.size}",
                )
                bytes.size
            }
            ui {
                    if (result.isSuccess) savedArtifacts = savedArtifacts + (artifact.artifactId to destination)
                notice = result.fold(
                    onSuccess = { "Saved ${artifact.fileName} (${it} bytes). SHA-256 verified." },
                    onFailure = { "Project download failed: ${deliveryError(it)}" },
                )
            }
        }
    }

    /** Cancels one task created through the paired Mac API; no approval is created or replayed. */
    fun cancelLinkTask(requestId: String) = ui {
        if (!requestId.matches(Regex("[A-Za-z0-9._~-]{16,128}")) || requestId in cancellingRequests) return@ui
        val entry = entries.firstOrNull { it["message_id"] == requestId }
        if (entry?.get("transport") != "api") {
            notice = "This task is not on the paired Mac API route and cannot be cancelled from this control."
            return@ui
        }
        cancellingRequests = cancellingRequests + requestId
        notice = "Requesting cancellation from the Mac…"
        background(lanes.sync) {
            val result = runCatching { jarvisApi.cancelLinkTask(requestId) }
            result.onSuccess { task ->
                runCatching { LinkService.runtime(app).recordLocalTaskResult(requestId, task.taskId, task.state, task.summary) }
            }
            ui {
                cancellingRequests = cancellingRequests - requestId
                notice = result.fold(
                    onSuccess = { it.summary.ifBlank { "The Mac confirmed cancellation." } },
                    onFailure = { "Cancellation could not be confirmed: ${deliveryError(it)}" },
                )
            }
            refreshLocal()
        }
    }

    /** Explicitly reconciles one ambiguous local API request without creating a duplicate task. */
    fun reconcileLinkTask(requestId: String) = ui {
        if (!requestId.matches(Regex("[A-Za-z0-9._~-]{16,128}"))) return@ui
        notice = "Checking the original task ID with the Mac…"
        background(lanes.sync) {
            val result = runCatching { jarvisApi.getLinkTaskStatus(requestId) }
            result.onSuccess { task ->
                runCatching {
                    val runtime = LinkService.runtime(app)
                    if (task.state == "NEEDS_REVIEW" || !runtime.reconcileMissingApiTaskResult(
                            requestId, task.taskId, task.state, task.summary, task.finalResultAvailable,
                        )
                    ) {
                        runtime.recordLocalTaskResult(
                            requestId, task.taskId, task.state, task.summary, task.finalResultAvailable,
                        )
                    }
                }
            }
            ui {
                notice = result.fold(
                    onSuccess = { "Mac status confirmed: ${it.state}." },
                    onFailure = { "Mac status is still unconfirmed: ${deliveryError(it)}" },
                )
            }
            refreshLocal()
        }
    }

    /** Fetches owner-scoped durable goals and, when requested, their monotonic event stream. */
    fun refreshGoals(goalId: String? = null, force: Boolean = false) = ui {
        if (!hasMacApiPairing()) {
            goalError = "Pair this phone with the Mac to use durable goals."
            return@ui
        }
        val nowMs = System.currentTimeMillis()
        if (goalsLoading || (!force && nowMs - lastGoalPollAtMs < 1_500L)) return@ui
        val afterSequence = lastGoalEventSequenceById[goalId] ?: 0L
        goalsLoading = true
        if (goalHistoryAvailability !in setOf(HistoryAvailability.LOADING, HistoryAvailability.READY)) {
            goalHistoryAvailability = HistoryAvailability.RECONNECTING
        }
        lastGoalPollAtMs = nowMs
        background(lanes.sync) {
            val profile = runCatching { secureStore.requestProfileSnapshot() }.getOrNull()
            if (profile == null) {
                ui {
                    goalsLoading = false
                    goalHistoryAvailability = HistoryAvailability.AUTHENTICATION_REQUIRED
                }
                return@background
            }
            if (restoredGoalHistoryGeneration != profile.generation) {
                restoredGoalHistoryGeneration = profile.generation
                val saved = runCatching { companionHistory.readGoals(profile) }.getOrDefault(emptyList())
                ui {
                    if (!secureStore.isVisibleProfileGeneration(profile.generation)) return@ui
                    goals = saved
                    if (saved.isNotEmpty()) goalHistoryAvailability = HistoryAvailability.RECONNECTING
                }
            }
            val history = runCatching { jarvisApi.getGoals() }
            history.onSuccess { fresh ->
                runCatching { companionHistory.saveGoals(profile, fresh) }
                ui {
                    if (!secureStore.isVisibleProfileGeneration(profile.generation)) return@ui
                    goals = fresh
                    goalHistoryAvailability = HistoryAvailability.READY
                }
            }
            val result = history.mapCatching { fresh ->
                val selected = goalId?.let { id ->
                    fresh.firstOrNull { it.goalId == id }?.let { jarvisApi.getGoal(id) }
                }
                val events = if (goalId != null && selected != null) {
                    jarvisApi.getGoalEvents(goalId, afterSequence)
                } else emptyList()
                selected to events
            }
            ui {
                if (!secureStore.isVisibleProfileGeneration(profile.generation)) return@ui
                goalsLoading = false
                result.onSuccess { (selected, events) ->
                    if (selected != null) {
                        selectedGoal = selected
                        val merged = (goalEvents.filter { it.goalId == selected.goalId } + events)
                            .distinctBy { it.goalId to it.sequence }
                            .sortedBy { it.sequence }
                            .takeLast(200)
                        goalEvents = merged
                        events.maxOfOrNull { it.sequence }?.let { lastGoalEventSequenceById[selected.goalId] = it }
                    } else if (goalId != null) {
                        selectedGoal = null
                        goalEvents = emptyList()
                    }
                    goalError = ""
                }.onFailure { failure ->
                    if (history.isFailure) {
                        val error = failure as? ApiException
                        goalHistoryAvailability = historyFailure(error?.statusCode, error?.transportUnavailable == true)
                    } else {
                        goalError = goalFailureMessage(failure)
                    }
                }
            }
        }
    }

    fun submitGoal(title: String, objective: String, deadlineAt: String, onCreated: (GoalSnapshot) -> Unit = {}) = ui {
        if (goalsSubmitting) return@ui
        if (!hasMacApiPairing()) {
            goalError = "Pair this phone with the Mac before submitting a goal."
            return@ui
        }
        goalsSubmitting = true
        goalError = ""
        goalNotice = "Submitting this goal to the paired Mac…"
        background(lanes.sync) {
            val result = runCatching {
                jarvisApi.createGoal(
                    idempotencyKey = GoalSubmissionPolicy.idempotencyKey(title, objective, deadlineAt),
                    title = title,
                    objective = objective,
                    deadlineAt = deadlineAt,
                )
            }
            ui {
                goalsSubmitting = false
                result.onSuccess { goal ->
                    goals = (listOf(goal) + goals.filterNot { it.goalId == goal.goalId }).take(100)
                    selectedGoal = goal
                    goalEvents = emptyList()
                    lastGoalEventSequenceById.remove(goal.goalId)
                    goalNotice = "Goal saved on the Mac."
                    onCreated(goal)
                    refreshGoals(goal.goalId, force = true)
                }.onFailure { failure ->
                    goalNotice = ""
                    goalError = goalFailureMessage(failure)
                }
            }
        }
    }

    fun cancelGoal(goalId: String) = performGoalOperation(goalId, "Cancellation requested on this phone.") {
        jarvisApi.cancelGoal(goalId)
    }

    fun resumeGoal(goalId: String, confirmedState: Boolean = false) = performGoalOperation(goalId, "Resume requested on this phone.") {
        val current = goals.firstOrNull { it.goalId == goalId } ?: selectedGoal?.takeIf { it.goalId == goalId }
        if (confirmedState && current?.status != "NEEDS_REVIEW") {
            throw ApiException("Confirm the provider state before resuming this goal.")
        }
        val eventId = current?.let {
            GoalSubmissionPolicy.resumeEventId(it.goalId, it.checkpointVersion, it.status)
        } ?: GoalSubmissionPolicy.resumeEventId(goalId, 0, "unknown")
        jarvisApi.resumeGoal(goalId, eventId, confirmedState)
    }

    private fun rememberGoalApprovalResolution(goalId: String, approvalId: String) {
        if (!goalId.matches(Regex("[0-9a-f]{32}")) || !approvalId.matches(Regex("[0-9a-f]{32}"))) return
        pendingGoalApprovalResolutions = pendingGoalApprovalResolutions + (approvalId to goalId)
        persistPendingGoalApprovalResolutions()
    }

    private fun forgetGoalApprovalResolution(approvalId: String) {
        if (approvalId !in pendingGoalApprovalResolutions) return
        pendingGoalApprovalResolutions = pendingGoalApprovalResolutions - approvalId
        persistPendingGoalApprovalResolutions()
    }

    private fun loadPendingGoalApprovalResolutions(): Map<String, String> = runCatching {
        val binding = goalApprovalResolutionBinding ?: return@runCatching emptyMap()
        goalApprovalResolutionPrefs.getStringSet("pending.v2.$binding", emptySet()).orEmpty().mapNotNull { item ->
            val parts = item.split(":", limit = 2)
            if (parts.size == 2 && parts[0].matches(Regex("[0-9a-f]{32}")) && parts[1].matches(Regex("[0-9a-f]{32}"))) {
                parts[1] to parts[0] // approval ID to goal ID
            } else null
        }.toMap()
    }.getOrDefault(emptyMap())

    private fun persistPendingGoalApprovalResolutions() {
        val binding = goalApprovalResolutionBinding ?: return
        if (binding != NotificationBindings.current(app, NotificationPolicy.SUPERVISOR)?.binding) return
        val packed = pendingGoalApprovalResolutions.map { (approvalId, goalId) -> "$goalId:$approvalId" }.toSet()
        goalApprovalResolutionPrefs.edit().putStringSet("pending.v2.$binding", packed).apply()
    }

    private fun retryPendingGoalApprovalResolutions() {
        val nowMs = System.currentTimeMillis()
        if (nowMs - lastGoalApprovalResolveAttemptMs < 5_000L || pendingGoalApprovalResolutions.isEmpty()) return
        val profile = secureStore.requestProfileSnapshot() ?: return
        if (NotificationBindings.supervisor(profile)?.binding != goalApprovalResolutionBinding) return
        lastGoalApprovalResolveAttemptMs = nowMs
        pendingGoalApprovalResolutions.toMap().forEach { (approvalId, goalId) ->
            runCatching { jarvisApi.resolveGoalApprovalForProfile(goalId, approvalId, profile) }
                .onSuccess { snapshot ->
                    ui {
                        if (!secureStore.isVisibleProfileGeneration(profile.generation)) return@ui
                        forgetGoalApprovalResolution(approvalId)
                        if (selectedGoal?.goalId == snapshot.goalId) selectedGoal = snapshot
                        goals = goals.map { if (it.goalId == snapshot.goalId) snapshot else it }
                    }
                }
                // Pending/expired network outcomes stay durably queued. The supervisor remains
                // authoritative, and this endpoint consumes the same stable event ID on retry.
        }
    }

    private fun performGoalOperation(goalId: String, notice: String, operation: () -> GoalSnapshot) = ui {
        if (!goalId.matches(Regex("[0-9a-f]{32}")) || goalId in goalOperationsInFlight) return@ui
        if (!hasMacApiPairing()) {
            goalError = "The paired Mac is not available. Goal state was not changed."
            return@ui
        }
        goalOperationsInFlight = goalOperationsInFlight + goalId
        goalNotice = notice
        goalError = ""
        background(lanes.sync) {
            val result = runCatching(operation)
            ui {
                goalOperationsInFlight = goalOperationsInFlight - goalId
                result.onSuccess { updated ->
                    selectedGoal = updated
                    goals = goals.map { if (it.goalId == updated.goalId) updated else it }
                    refreshGoals(goalId, force = true)
                }.onFailure { failure ->
                    goalNotice = ""
                    goalError = goalFailureMessage(failure)
                }
            }
        }
    }


    fun clearGoalSelection() = ui {
        selectedGoal = null
        goalEvents = emptyList()
    }

    fun hasActiveGoals(): Boolean = goals.any { it.status in setOf("ACTIVE", "WAITING_UNTIL", "WAITING_APPROVAL", "NEEDS_USER", "NEEDS_REVIEW") }

    fun goalActionForApproval(approvalId: String): GoalActionDetails? = supervisorApprovals[approvalId]?.goalAction

    fun bookingDetailsForApproval(approvalId: String): BookingApprovalDetails? = supervisorApprovals[approvalId]?.bookingDetails

    fun syncNow(forcePermanentTelegramRetry: Boolean = false) = ui {
        // A foreground/resume/manual catch-up that overlaps a slow tunnel exchange is coalesced into
        // exactly one follow-up instead of being silently discarded or starting a competing poller.
        if (!linkSyncGate.request()) return@ui
        syncing = true
        runLinkSync(forcePermanentTelegramRetry)
    }

    private fun runLinkSync(forcePermanentTelegramRetry: Boolean = false) {
        val startedNs = System.nanoTime()
        val mode = LinkSettings(app).mode
        background(lanes.sync) {
            var report: com.jarvis.link.SyncReport? = null
            var failureType: String? = null
            try {
                if (mode == com.jarvis.companion.link.LinkMode.TEST_RELAY) {
                    val result = runCatching { LinkBackgroundSync.run(app, forcePermanentTelegramRetry) }
                    report = result.getOrNull()
                    failureType = result.exceptionOrNull()?.javaClass?.simpleName
                }
                if (hasMacApiPairing()) lastMacApiProbeAttemptMs = 0L
            } finally {
                val elapsedMs = java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startedNs)
                val reportError = report?.error?.takeIf { it.matches(Regex("[A-Z0-9_]{1,48}")) }
                    ?: report?.error?.takeIf { it.isNotBlank() }?.let { "other" }
                val outcome = reportError ?: failureType?.takeIf { it.matches(Regex("[A-Za-z0-9]{1,48}")) }
                    ?: if (report == null) "route_unavailable" else "none"
                android.util.Log.i(
                    "JarvisDelivery",
                    "event=sync_finished mode=${mode.wire} elapsed_ms=$elapsedMs approvals=${report?.newApprovals?.size ?: 0} updates=${report?.updates?.size ?: 0} outcome=$outcome",
                )
                ui {
                    refreshLocal()
                    if (linkSyncGate.complete()) {
                        runLinkSync()
                    } else {
                        syncing = false
                    }
                }
            }
        }
    }

    private fun submitPhoneTask(requestId: String, text: String, intent: com.jarvis.companion.localtask.LocalTaskIntent) {
        val conversation = session
        sessions.assign(requestId, conversation.id)
        sessions.setTitleIfBlank(conversation.id, text)
        sessionList = sessions.all()
        submitting = true
        draft = ""
        notice = "Running locally on this phone."
        background(lanes.local) {
            val runtime = LinkService.runtime(app)
            try {
                localHistory.recordRequest(requestId, text, System.currentTimeMillis())
                runtime.recordLocalTaskRequest(requestId, text, transport = "api", executionTarget = "PHONE")
                runtime.recordTaskLifecycle(requestId, "", "RUNNING", "Executing deterministic phone capability", "PHONE", "$requestId:phone-running")
                ui { entries = mergeEntries(entries, localHistory.all()); refreshTaskRegistry(runtime) }
                val result = LocalTaskExecutor.execute(intent)
                localHistory.recordResult(requestId, "COMPLETED", result.response, result.response, System.currentTimeMillis())
                runtime.recordTaskLifecycle(requestId, "", "COMPLETED", result.response, "PHONE", "$requestId:phone-completed")
                ui { entries = mergeEntries(entries, localHistory.all()); refreshTaskRegistry(runtime); notice = "Completed locally on this phone."; submitting = false }
            } catch (failure: Throwable) {
                val message = failure.message ?: "Local operation failed."
                runCatching { localHistory.recordResult(requestId, "FAILED", "", message, System.currentTimeMillis()) }
                runCatching { runtime.recordTaskLifecycle(requestId, "", "FAILED", message, "PHONE", "$requestId:phone-failed") }
                ui { entries = mergeEntries(entries, localHistory.all()); refreshTaskRegistry(runtime); notice = message; submitting = false }
            }
        }
    }

    private fun refreshTaskRegistry(runtime: com.jarvis.link.LinkRuntime) {
        taskRegistry = runtime.taskRegistry()
        taskEventHistory = runtime.taskEventHistory()
        LinkAlerts.notifyPhoneTaskUpdates(app, taskEventHistory, taskRegistry)
    }

    /**
     * Reuses the same request ID and typed Link envelope after a paired API transport failure.
     * The Mac supervisor's idempotency key is shared across transports, so an ambiguous HTTP
     * timeout cannot create a second execution when Telegram/Link retries the request.
     */
    private fun submitViaAuthenticatedLinkFallback(
        runtime: com.jarvis.link.LinkRuntime,
        relayUrl: String,
        requestId: String,
        text: String,
        capabilityScope: String,
        route: RequestRoute,
        fastCommand: FastCommand?,
    ): com.jarvis.link.DeliveryResult = when (route) {
        is RequestRoute.FastCommandUpstream -> when (fastCommand) {
            FastCommand.MacStatus, FastCommand.MacSystemInfo ->
                runtime.submitFastCommand(relayUrl, FastCommandRequest.MacStatus, requestId)
            FastCommand.MacBatteryStatus ->
                runtime.submitFastCommand(relayUrl, FastCommandRequest.MacBatteryStatus, requestId)
            is FastCommand.TaskStatus ->
                runtime.submitFastCommand(relayUrl, FastCommandRequest.TaskStatus(fastCommand.taskId), requestId)
            is FastCommand.OpenApplication -> runtime.submitFastCommand(
                relayUrl,
                FastCommandRequest.OpenApplication(fastCommand.appId.bundleId, requestId),
                requestId,
            )
            null -> error("Fast-command route lost its deterministic command")
        }
        is RequestRoute.Mac -> {
            val capability = if (capabilityScope == "development") SafeCapability.DEVELOPMENT else SafeCapability.ASSISTANT
            runtime.submit(relayUrl, TaskSubmission(text, setOf(capability), clientRequestId = requestId), null)
        }
        is RequestRoute.Local -> error("Local route is unavailable until a verified local model is loaded")
        is RequestRoute.Rejected -> error("Rejected route reached the Link fallback")
    }

    /** Sends the composer text through the same signed Link path that Telegram carries when connected. */
    fun submit(requestIdOverride: String? = null) = ui {
        val enteredText = draft.trim()
        if (submitting || enteredText.isEmpty()) return@ui
        if (enteredText.toByteArray(Charsets.UTF_8).size > 4096) {
            notice = "Requests can be up to 4,096 bytes."
            return@ui
        }
        val taskCommand = DevelopmentIntentClassifier.parseTaskCommand(enteredText)
        if (taskCommand.isCommand && taskCommand.objective.isNullOrBlank()) {
            notice = "Add a task objective after /task."
            return@ui
        }
        // /task is a local routing marker; only the clean objective travels to the Mac.
        val text = taskCommand.objective ?: enteredText
        val requestId = requestIdOverride ?: UUID.randomUUID().toString().replace("-", "")
        if (!requestId.matches(Regex("[A-Za-z0-9._~-]{16,128}"))) {
            notice = "This voice request could not be assigned a safe task identity."
            return@ui
        }
        val localIntent = if (taskCommand.isCommand) null else LocalTaskExecutor.classify(text)
        if (localIntent != null) {
            submitPhoneTask(requestId, text, localIntent)
            return@ui
        }
        val fastCommand = if (taskCommand.isCommand) null else FastCommandClassifier.classify(text)
        val selectedAiMode = aiRequestMode
        val route = if (taskCommand.isCommand) {
            RequestRoute.Mac(requestId, "Explicit /task command.")
        } else {
            RequestRoutingPolicy.route(
                requestId = requestId,
                prompt = text,
                mode = selectedAiMode,
                // A model must be loaded and verified before AUTO may use the local backend.
                localModelReady = localAi.status().phase == LocalAiPhase.READY,
                isExactFastCommand = fastCommand != null,
            )
        }
        if (route is RequestRoute.Rejected) {
            notice = route.message
            return@ui
        }
        val directReadOnlyCommand = fastCommand is FastCommand.MacStatus ||
            fastCommand is FastCommand.MacBatteryStatus || fastCommand is FastCommand.MacSystemInfo
        val linkMode = LinkSettings(app).mode
        val pairedLocalRouteReady = linkMode == com.jarvis.companion.link.LinkMode.LOCAL_USB ||
            (runCatching { secureStore.localGatewayPin() }.getOrNull() != null && LocalGatewayDiscovery.localNetworkPermissionGranted(app))
        val usePairedMacApi = MacTransportSelection.usePairedMacApi(
            hasMacApiPairing = hasMacApiPairing(),
            pairedLocalRouteReady = pairedLocalRouteReady,
            directReadOnlyCommand = directReadOnlyCommand,
            routeIsMac = fastCommand == null && route is RequestRoute.Mac,
        )
        val requestTrace = PerformanceTrace.requestId(requestId)
        val submitStartedNs = System.nanoTime()
        PerformanceTrace.mark(requestTrace, "send_pressed", detail = "route=${route.javaClass.simpleName}")
        val transport = when {
            usePairedMacApi -> "api"
            TelegramSession.activeTunnel() != null -> "telegram"
            else -> "link"
        }
        val conversation = session
        sessions.assign(requestId, conversation.id)
        sessions.setTitleIfBlank(conversation.id, text)
        sessionList = sessions.all()
        submitting = true
        draft = ""
        notice = ""
        background(if (route is RequestRoute.Local) lanes.local else lanes.send) {
            if (route is RequestRoute.Local) {
                val requestStored = runCatching {
                    localHistory.recordRequest(requestId, text, System.currentTimeMillis())
                    LinkService.runtime(app).recordLocalTaskRequest(requestId, text, transport = "api", executionTarget = "PHONE")
                    LinkService.runtime(app).recordTaskLifecycle(requestId, "", "RUNNING", "Running on this phone", "PHONE", "$requestId:phone-running")
                }
                if (requestStored.isFailure) {
                    ui {
                        submitting = false
                        draft = text
                        notice = "Jarvis could not save this on-device request."
                    }
                    return@background
                }
                localAiRequestId = requestId
                ui {
                    localAiRequestRunning = true
                    entries = mergeEntries(entries, localHistory.all())
                }
                val localOutputProduced = java.util.concurrent.atomic.AtomicBoolean(false)
                val outcome = runCatching {
                    localAi.generate(text) { chunk -> if (chunk.isNotEmpty()) localOutputProduced.set(true) }
                }
                val fallback = if (
                    outcome.isFailure &&
                    localAi.status().phase != LocalAiPhase.CANCELLED
                ) {
                    RequestRoutingPolicy.routeAfterLocalFailure(
                        requestId,
                        selectedAiMode,
                        partialOutputProduced = localOutputProduced.get(),
                    )
                } else null
                if (fallback is RequestRoute.Mac) {
                    // No local output escaped, so AUTO can safely retry the same
                    // request ID through the paired Mac path without a duplicate bubble.
                    val removed = runCatching { localHistory.remove(requestId) }.isSuccess
                    if (removed) {
                        localAiRequestId = null
                        ui {
                            localAiRequestRunning = false
                            localAiSnapshot = localAi.status()
                            entries = mergeEntries(entries, localHistory.all())
                            notice = "Local inference was unavailable before producing an answer. Sending this request to the Mac."
                        }
                        val runtime = LinkService.runtime(app)
                        val stored = runCatching { runtime.recordLocalTaskRequest(requestId, text, transport = transport) }
                        if (stored.isFailure) {
                            ui {
                                submitting = false
                                draft = text
                                notice = "Jarvis could not save the fallback request on your phone."
                            }
                            return@background
                        }
                        val delivery = runCatching {
                            runtime.submit(
                                LinkSettings(app).relayUrl,
                                TaskSubmission(text, setOf(SafeCapability.ASSISTANT), clientRequestId = requestId),
                                null,
                            )
                        }
                        delivery.onSuccess { result ->
                            runtime.recordLocalTaskResult(
                                requestId,
                                result.messageId,
                                if (result.queuedOffline) "QUEUED" else "SENT",
                                "",
                            )
                        }.onFailure { failure ->
                            val unresolved = failure is ApiException && failure.statusCode == null
                            runtime.recordLocalTaskResult(
                                requestId,
                                "",
                                if (unresolved) "RUNNING" else "FAILED",
                                deliveryError(failure),
                            )
                        }
                        ui { submitting = false }
                        refreshLocal()
                        syncNow()
                        return@background
                    }
                }
                val persisted = outcome.fold(
                    onSuccess = { answer ->
                        runCatching { localHistory.recordResult(requestId, "COMPLETED", answer, answer.take(400), System.currentTimeMillis()) }
                        runCatching { LinkService.runtime(app).recordTaskLifecycle(requestId, "", "COMPLETED", answer.take(400), "PHONE", "$requestId:phone-completed") }
                        ui { notice = "Answered on this phone using the loaded local model." }
                        "COMPLETED"
                    },
                    onFailure = { failure ->
                        val cancelled = localAi.status().phase == LocalAiPhase.CANCELLED
                        runCatching {
                            localHistory.recordResult(
                                requestId,
                                if (cancelled) "CANCELLED" else "FAILED",
                                "",
                                if (cancelled) "Cancelled on this phone." else localModelError(failure),
                                System.currentTimeMillis(),
                            )
                        }
                        runCatching { LinkService.runtime(app).recordTaskLifecycle(requestId, "", if (cancelled) "CANCELLED" else "FAILED", if (cancelled) "Cancelled on this phone." else localModelError(failure), "PHONE", "$requestId:phone-${if (cancelled) "cancelled" else "failed"}") }
                        if (!cancelled) ui { notice = localModelError(failure) }
                        if (cancelled) "CANCELLED" else "FAILED"
                    },
                )
                localAiRequestId = null
                ui {
                    localAiRequestRunning = false
                    submitting = false
                    localAiSnapshot = localAi.status()
                    entries = mergeEntries(entries, localHistory.all())
                    if (localHistory.all().firstOrNull { it["message_id"] == requestId }?.get("state") != persisted) {
                        notice = "The local task finished, but its result could not be saved on this phone."
                    }
                }
                return@background
            }
            val runtime = LinkService.runtime(app)
            val capabilityScope = if (taskCommand.isCommand) "development" else "assistant"
            val outboxStartedNs = System.nanoTime()
            PerformanceTrace.mark(requestTrace, "outbox_insert_start")
            if (runCatching {
                    runtime.recordLocalTaskRequest(
                        requestId,
                        text,
                        transport = transport,
                        capabilityScope = capabilityScope,
                        // The outbox row is local until POST acceptance returns. Polling this
                        // request ID before then can turn a fast 404 into a false terminal failure.
                        lookupLinkStatus = false,
                    )
                }.isFailure
            ) {
                ui {
                    submitting = false
                    draft = text
                    notice = "Jarvis could not save this request on your phone."
                }
                return@background
            }
            PerformanceTrace.mark(
                requestTrace,
                "outbox_inserted",
                java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - outboxStartedNs),
            )
            // Show the user's bubble as pending now, not after the network call returns.
            refreshLocal()
            if (usePairedMacApi) {
                val apiStartedNs = System.nanoTime()
                PerformanceTrace.mark(requestTrace, "mac_api_request_start", detail = "transport=$transport")
                runCatching {
                    if (directReadOnlyCommand) {
                        LinkTaskResult(
                            taskId = requestId,
                            state = "COMPLETED",
                            summary = jarvisApi.getMacSystemInfo(requestTrace),
                            finalResultAvailable = true,
                        )
                    } else {
                        jarvisApi.submitLinkTask(
                            text,
                            requestId,
                            capabilityScope,
                            requestTrace,
                            conversationId = conversation.id,
                        )
                    }
                }
                    .onSuccess { result ->
                        val taskId = result.taskId
                        val state = result.state
                        val summary = result.summary
                        PerformanceTrace.mark(
                            requestTrace,
                            "mac_api_response",
                            java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - apiStartedNs),
                            "state=$state",
                        )
                        val resultPersistStartedNs = System.nanoTime()
                        runtime.recordLocalTaskResult(requestId, taskId, state, summary, result.finalResultAvailable)
                        PerformanceTrace.mark(
                            requestTrace,
                            "result_persisted",
                            java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - resultPersistStartedNs),
                            "state=$state",
                        )
                        ui {
                            macApiLastSyncMs = System.currentTimeMillis()
                            macApiSyncError = ""
                            if (capabilityScope == "development") {
                                notice = "Development request submitted. No project files change until you approve its exact plan."
                            }
                        }
                        android.util.Log.i(
                            "JarvisStore",
                            "mac_api_task_result trace=$requestTrace task_id=${taskId.take(8)} state=$state elapsed_ms=${java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - submitStartedNs)}",
                        )
                        PerformanceTrace.mark(
                            requestTrace,
                            "android_result_state_updated",
                            java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - submitStartedNs),
                            "state=$state",
                        )
                    }
                    .onFailure { failure ->
                        val unresolved = failure is ApiException && failure.statusCode == null
                        val site = failure.stackTrace.firstOrNull()?.let { "${it.className.substringAfterLast('.')}.${it.methodName}" } ?: "unknown"
                        val status = (failure as? ApiException)?.statusCode
                        PerformanceTrace.mark(
                            requestTrace,
                            "mac_api_failed",
                            java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - apiStartedNs),
                            "status=${status ?: 0}",
                        )
                        android.util.Log.w(
                            "JarvisStore",
                            "mac_api_task_failed trace=$requestTrace type=${failure.javaClass.simpleName} site=$site status=$status elapsed_ms=${java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - submitStartedNs)}",
                        )
                        val fallback = if (unresolved) runCatching {
                            submitViaAuthenticatedLinkFallback(
                                runtime = runtime,
                                relayUrl = LinkSettings(app).relayUrl,
                                requestId = requestId,
                                text = text,
                                capabilityScope = capabilityScope,
                                route = route,
                                fastCommand = fastCommand,
                            )
                        } else Result.failure(failure)
                        fallback.onSuccess { delivery ->
                            val fallbackTransport = if (TelegramSession.activeTunnel() != null) "telegram" else "link"
                            runtime.updateLocalTaskTransport(requestId, fallbackTransport)
                            val telegramRetryMessage = telegramRetryStatus(
                                TelegramSession.controller?.snapshot(), System.currentTimeMillis(),
                            )
                            val queuedSummary = when {
                                fallbackTransport == "telegram" && telegramRetryMessage != null -> telegramRetryMessage
                                fallbackTransport == "telegram" && delivery.queuedOffline ->
                                    "Telegram is unavailable; request remains queued on this phone."
                                fallbackTransport == "telegram" ->
                                    "Authenticated Telegram relay accepted the request; waiting for the Mac result."
                                delivery.queuedOffline ->
                                    "Authenticated Link request remains queued on this phone."
                                else -> "Authenticated Link relay accepted the request; waiting for the Mac result."
                            }
                            if (delivery.messageId != requestId) {
                                runtime.recordLocalTaskResult(requestId, "", "FAILED", "The Link fallback could not correlate this request safely.")
                            } else {
                                runtime.recordLocalTaskResult(
                                    requestId,
                                    requestId,
                                    if (delivery.queuedOffline) "QUEUED" else "SENT",
                                    queuedSummary,
                                )
                            }
                            android.util.Log.i("JarvisDelivery", "event=lan_fallback_enqueued trace=$requestTrace transport=$fallbackTransport queued=${delivery.queuedOffline}")
                            ui {
                                lanTransportStatus = if (fallbackTransport == "telegram" && telegramRetryMessage != null) queuedSummary
                                    else "LAN unavailable; using authenticated ${fallbackTransport.replaceFirstChar(Char::uppercase)} fallback"
                            }
                        }.onFailure { fallbackFailure ->
                            runtime.recordLocalTaskResult(
                                requestId,
                                "",
                                if (unresolved) "RUNNING" else "FAILED",
                                deliveryError(fallbackFailure),
                            )
                            if (unresolved) lastMacApiProbeAttemptMs = 0L
                        }
                    }
                ui { submitting = false }
                refreshLocal()
                return@background
            }
            val delivery = runCatching {
                submitViaAuthenticatedLinkFallback(
                    runtime, LinkSettings(app).relayUrl, requestId, text, capabilityScope, route, fastCommand,
                )
            }
            delivery.onSuccess { result ->
                android.util.Log.i("JarvisStore", "submit_enqueued trace=$requestTrace transport=$transport elapsed_ms=${java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - submitStartedNs)} queued=${result.queuedOffline}")
                if (result.messageId != requestId) {
                    runtime.recordLocalTaskResult(requestId, "", "FAILED", "Jarvis could not correlate this request safely. Send it again.")
                } else {
                    runtime.recordLocalTaskResult(requestId, result.messageId, if (result.queuedOffline) "QUEUED" else "SENT", "")
                }
            }.onFailure { failure ->
                val unresolved = failure is ApiException && failure.statusCode == null
                val site = failure.stackTrace.firstOrNull()?.let { "${it.className.substringAfterLast('.')}.${it.methodName}" } ?: "unknown"
                val status = (failure as? ApiException)?.statusCode ?: (failure as? RelayHttpException)?.status
                val code = (failure as? RelayHttpException)?.code ?: "none"
                val relayRequestId = (failure as? RelayHttpException)?.requestId?.take(8) ?: "none"
                android.util.Log.w("JarvisStore", "submit_failed trace=$requestTrace type=${failure.javaClass.simpleName} site=$site status=$status code=$code relay_request_id=$relayRequestId elapsed_ms=${java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - submitStartedNs)}")
                runtime.recordLocalTaskResult(requestId, "", if (unresolved) "RUNNING" else "FAILED", deliveryError(failure))
            }
            ui { submitting = false }
            refreshLocal()
            syncNow()
        }
    }

    /** Sends one approve or reject for an exact pending request. The phone and the Mac both check digest and expiry. */
    fun decide(review: ApprovalReview, decision: String) = ui {
        if (decisionInFlight || decision !in setOf("approve", "reject")) return@ui
        if (review.operation in com.jarvis.companion.revenue.RevenueContract.operations && revenue.mutating) return@ui
        val current = approvals.firstOrNull { it.approvalId == review.approvalId }
        if (current == null || current.expiresAtUnixMs <= now) {
            decisionNote = "This approval is no longer pending. Sync with the Mac before taking another action."
            syncNow()
            return@ui
        }
        if (!com.jarvis.companion.revenue.RevenueContract.displayedReviewMatches(review, current) || !isRevenueApprovalVerified(current)) {
            decisionNote = "The displayed review no longer matches the complete pending operation. Refresh before deciding."
            retryTaskHistory()
            return@ui
        }
        val priorDecision = approvalDecisions[review.approvalId]
        val isExplicitRetry = ApprovalDecisionPresentation.canExplicitlyRetry(priorDecision, decision)
        if (ApprovalDecisionPresentation.blocksAnotherTap(priorDecision) && !isExplicitRetry) {
            decisionNote = ApprovalDecisionPresentation.label(approvalDecisions.getValue(review.approvalId))
            return@ui
        }
        val supervisorApproval = supervisorApprovals[review.approvalId]
        if (supervisorApproval != null && (!isSupervisorApprovalPending(current) ||
            !com.jarvis.companion.revenue.RevenueContract.supervisorReviewMatches(supervisorApproval, current))) {
            decisionNote = "The Mac has not confirmed this approval is still pending. Refresh before sending a decision."
            retryTaskHistory()
            return@ui
        }
        val decisionProfile = if (supervisorApproval != null) secureStore.requestProfileSnapshot()?.takeIf {
            it.generation == approvalProfileGeneration
        } else null
        if (supervisorApproval != null && decisionProfile == null) {
            decisionNote = "The paired profile changed. Refresh before deciding."; retryTaskHistory(); return@ui
        }
        if (current.operation.startsWith("mcp:jarvis_mac:") && supervisorApproval == null) {
            decisionNote = "Mac approval details are still syncing. No decision was sent; refresh before retrying."
            syncNow()
            return@ui
        }
        val submitting = ApprovalDecisionPresentation.submitting(
            approvalId = current.approvalId,
            taskId = current.taskId,
            decision = decision,
            operation = current.operation,
            target = current.target,
            nowUnixMs = now,
        ) ?: return@ui
        val historyBinding = approvalHistoryBinding
        if (historyBinding == null || historyBinding != currentApprovalHistoryBinding()) {
            reloadApprovalHistory(); retryTaskHistory(); return@ui
        }
        saveApprovalDecision(submitting)
        decisionInFlight = true
        currentDecisionApprovalId = review.approvalId
        decisionNote = ApprovalDecisionPresentation.label(submitting)
        supervisorApproval?.goalAction?.let { rememberGoalApprovalResolution(it.goalId, supervisorApproval.id) }
        background(lanes.approval) {
            if (supervisorApproval != null) {
                val runtime = LinkService.runtime(app)
                val continuationObjective = if (decision == "approve" && supervisorApproval.operation.startsWith("mcp:jarvis_dev:")) {
                    runtime.conversation()
                        .firstOrNull { it["task_id"] == supervisorApproval.taskId }
                        ?.get("text") as? String
                } else null
                val outcome = if (
                    decision == "approve" && supervisorApproval.operation == "mcp:jarvis_dev:approve_plan" &&
                    continuationObjective.isNullOrBlank()
                ) {
                    Result.failure(ApiException("The original development request could not be matched safely."))
                } else {
                    runCatching { jarvisApi.decideForProfile(supervisorApproval, decision, continuationObjective, requireNotNull(decisionProfile)) }
                }
                val goalAction = supervisorApproval.goalAction
                val goalResolution = if (outcome.isSuccess && goalAction != null) {
                    runCatching { jarvisApi.resolveGoalApprovalForProfile(goalAction.goalId, supervisorApproval.id, requireNotNull(decisionProfile)) }
                } else null
                ui {
                    if (decisionProfile == null || !secureStore.isVisibleProfileGeneration(decisionProfile.generation) ||
                        historyBinding != currentApprovalHistoryBinding()) return@ui
                    decisionInFlight = false
                    currentDecisionApprovalId = null
                    val previous = approvalDecisions[review.approvalId] ?: submitting
                    val updated = outcome.fold(
                        onSuccess = { response ->
                            val decisionEvidence = mapOf(
                                "approval_id" to response.optString("approval_id"),
                                "task_id" to response.optString("task_id"),
                                "decision" to response.optString("decision"),
                                "status" to response.optString("status"),
                                "execution_state" to response.optString("execution_state"),
                                "executed" to response.optBoolean("executed", false),
                                "success" to response.optBoolean("success", false),
                            )
                            ApprovalDecisionPresentation.authoritative(
                                submitting,
                                decisionEvidence,
                                System.currentTimeMillis(),
                            ) ?: previous.copy(phase = ApprovalDecisionPhase.UNKNOWN, updatedAtUnixMs = System.currentTimeMillis())
                        },
                        onFailure = { failure ->
                            val isExplicitHttpFailure = failure is ApiException && failure.statusCode != null
                            previous.copy(
                                phase = if (isExplicitHttpFailure) ApprovalDecisionPhase.FAILED else ApprovalDecisionPhase.INDETERMINATE,
                                updatedAtUnixMs = System.currentTimeMillis(),
                            )
                        },
                    )
                    saveApprovalDecision(updated)
                    decisionNote = ApprovalDecisionPresentation.label(updated)
                    outcome.onSuccess { response ->
                        val taskId = response.optString("task_id", supervisorApproval.taskId)
                        val taskState = ApprovalDecisionPresentation.resultingTaskState(
                            decision,
                            response.optString("task_state"),
                        )
                        val resultText = response.optString("result_text")
                            .ifBlank { response.optString("result_summary") }
                        val row = runtime.conversation().firstOrNull { it["task_id"] == taskId }
                        val requestId = row?.get("message_id") as? String
                        if (!requestId.isNullOrBlank() && resultText.isNotBlank()) {
                            runtime.recordLocalTaskResult(requestId, taskId, taskState, resultText)
                        }
                    }
                    if (goalResolution != null) {
                        goalResolution.onSuccess { updated ->
                            forgetGoalApprovalResolution(review.approvalId)
                            selectedGoal = updated
                            goals = goals.map { if (it.goalId == updated.goalId) updated else it }
                            goalError = ""
                        }.onFailure { failure ->
                            // The supervisor decision already succeeded. Keep it authoritative and
                            // let the idempotent resolve endpoint be retried with the same approval.
                            goalError = failure.message ?: "The approval was accepted, but goal status is not confirmed yet."
                        }
                    }
                }
                refreshLocal()
                if (goalAction != null) refreshGoals(goalAction.goalId, force = true)
                return@background
            }
            if (current.operation.startsWith("mcp:jarvis_mac:")) {
                ui {
                    decisionInFlight = false
                    currentDecisionApprovalId = null
                    decisionNote = "Mac approval details are unavailable. No decision was sent; refresh before retrying."
                }
                syncNow()
                return@background
            }
            val outcome = runCatching { LinkService.runtime(app).decideApproval(LinkSettings(app).relayUrl, review.approvalId, decision) }
            ui {
                if (historyBinding != currentApprovalHistoryBinding()) return@ui
                decisionInFlight = false
                currentDecisionApprovalId = null
                val previous = approvalDecisions[review.approvalId] ?: submitting
                val updated = outcome.fold(
                    onSuccess = { result ->
                        val queued = result["queued_offline"] == true
                        ApprovalDecisionPresentation.submitted(
                            approvalId = review.approvalId,
                            taskId = review.taskId,
                            decision = decision,
                            queuedOffline = queued,
                            messageId = result["message_id"] as? String ?: "",
                            nowUnixMs = now,
                            operation = current.operation,
                            target = current.target,
                        ) ?: previous.copy(phase = ApprovalDecisionPhase.UNKNOWN, updatedAtUnixMs = now)
                    },
                    onFailure = { failure ->
                        // A lost response is ambiguous: never claim the Mac did not receive or run the decision.
                        val phase = if (failure is RelayHttpException) ApprovalDecisionPhase.DELIVERY_FAILED else ApprovalDecisionPhase.UNKNOWN
                        previous.copy(phase = phase, updatedAtUnixMs = now)
                    },
                )
                saveApprovalDecision(updated)
                decisionNote = ApprovalDecisionPresentation.label(updated)
            }
            refreshLocal()
            syncNow()
        }
    }

    fun approvalDecisionStatus(approvalId: String): ApprovalDecisionStatus? = approvalDecisions[approvalId]

    fun hasSupervisorApproval(approvalId: String): Boolean =
        isApprovalStateFresh() && approvalId !in supervisorResolvedApprovalIds &&
            supervisorApprovals[approvalId]?.status == "PENDING"

    fun refreshApprovalDecisionStatus() = syncNow()

    private fun reconcileRuntimeDecisionStates(
        pending: List<ApprovalReview>,
        runtimeStates: Map<String, Map<String, Any>>,
    ) {
        var next = approvalDecisions
        for ((approvalId, raw) in runtimeStates) {
            val status = ApprovalDecisionPresentation.fromRuntimeState(
                previous = next[approvalId],
                runtime = raw,
                nowUnixMs = now,
                operation = pending.firstOrNull { it.approvalId == approvalId }?.operation.orEmpty(),
                target = pending.firstOrNull { it.approvalId == approvalId }?.target.orEmpty(),
                allowSubmitting = currentDecisionApprovalId == approvalId,
            ) ?: continue
            next = next + (approvalId to status)
        }
        if (next != approvalDecisions) {
            approvalDecisions = next
            persistApprovalDecisions(next)
            decisionNote = next.values.maxByOrNull { it.updatedAtUnixMs }?.let(ApprovalDecisionPresentation::label).orEmpty()
        }
    }

    /** Reconcile ambiguous paired-API decisions using authenticated Mac approval/task records. */
    private fun reconcileSupervisorDecisionStates(
        conversation: List<Map<String, Any>>,
        profile: SecureStore.RequestProfileSnapshot?,
    ): Map<String, ApprovalDecisionStatus> {
        if (profile == null) return emptyMap()
        val pollTime = System.currentTimeMillis()
        if (pollTime - lastSupervisorDecisionPollMs < SUPERVISOR_DECISION_POLL_INTERVAL_MS) return emptyMap()
        lastSupervisorDecisionPollMs = pollTime
        val candidates = approvalDecisions.values.filter(ApprovalDecisionPresentation::needsSupervisorReconciliation)
        val resolved = linkedMapOf<String, ApprovalDecisionStatus>()
        for (previous in candidates) {
            val business = previous.operation in com.jarvis.companion.revenue.RevenueContract.operations
            val row = conversation.firstOrNull {
                it["task_id"] == previous.taskId && it["transport"] == "api"
            }
            val requestId = row?.get("message_id") as? String
            if (!business && requestId == null) continue
            val approval = runCatching { jarvisApi.getNotificationApproval(previous.approvalId, profile) }.getOrNull() ?: continue
            if (approval.taskId != previous.taskId || (previous.operation.isNotBlank() && approval.operation != previous.operation)) continue
            val status = approval.status.uppercase()
            if (status == "PENDING") continue
            val taskResult = if (business || requestId == null) null else runCatching { jarvisApi.getLinkTaskStatusForProfile(requestId, profile) }.getOrNull()
            val executionState = when {
                status == "REJECTED" -> "REJECTED"
                status == "EXPIRED" -> "EXPIRED"
                taskResult != null -> taskResult.state
                else -> status
            }
            val evidence = mapOf(
                "approval_id" to previous.approvalId,
                "task_id" to previous.taskId,
                "decision" to previous.decision,
                "status" to status,
                "execution_state" to executionState,
                "executed" to (!business && status == "CONSUMED"),
                "success" to (!business && status == "CONSUMED" && taskResult?.state == "COMPLETED"),
            )
            val boundPrevious = previous.copy(
                operation = previous.operation.ifBlank { approval.operation },
                target = previous.target.ifBlank { approval.targetResource },
            )
            val updated = ApprovalDecisionPresentation.authoritative(boundPrevious, evidence, pollTime) ?: continue
            resolved[previous.approvalId] = updated
            if (taskResult != null && requestId != null && taskResult.summary.isNotBlank()) {
                LinkService.runtime(app).recordLocalTaskResult(
                    requestId, taskResult.taskId, taskResult.state, taskResult.summary, taskResult.finalResultAvailable,
                )
            }
        }
        return resolved
    }

    private fun reconcileSupervisorDecisionResults(results: Map<String, ApprovalDecisionStatus>) {
        if (results.isEmpty()) return
        approvalDecisions = approvalDecisions + results
        persistApprovalDecisions(approvalDecisions)
        decisionNote = approvalDecisions.values.maxByOrNull { it.updatedAtUnixMs }
            ?.let(ApprovalDecisionPresentation::label).orEmpty()
        if (currentDecisionApprovalId in results.keys) {
            val phase = results[currentDecisionApprovalId]?.phase
            if (phase in setOf(
                    ApprovalDecisionPhase.COMPLETED,
                    ApprovalDecisionPhase.REJECTED,
                    ApprovalDecisionPhase.EXPIRED,
                    ApprovalDecisionPhase.CANCELLED,
                    ApprovalDecisionPhase.FAILED,
                )) {
                decisionInFlight = false
                currentDecisionApprovalId = null
            }
        }
    }

    private fun currentApprovalHistoryBinding(): String? = com.jarvis.companion.revenue.ApprovalHistoryBinding.key(
        NotificationBindings.current(app, NotificationPolicy.SUPERVISOR),
        NotificationBindings.current(app, NotificationPolicy.LINK),
    )

    private fun reloadApprovalHistory() {
        val current = currentApprovalHistoryBinding()
        if (current == approvalHistoryBinding) return
        approvalHistoryBinding = current
        approvalDecisions = loadApprovalDecisions()
        currentDecisionApprovalId = null
        decisionInFlight = false
        decisionNote = ""
    }

    private fun loadApprovalDecisions(): Map<String, ApprovalDecisionStatus> = runCatching {
        val key = approvalHistoryBinding ?: return@runCatching emptyMap()
        val array = JSONArray(approvalDecisionPrefs.getString(key, "[]"))
        buildMap {
            for (index in 0 until array.length()) {
                val value = array.optJSONObject(index) ?: continue
                val id = value.optString("approval_id").takeIf { it.isNotBlank() } ?: continue
                val storedPhase = runCatching { ApprovalDecisionPhase.valueOf(value.optString("phase")) }.getOrNull() ?: continue
                val status = ApprovalDecisionStatus(
                    approvalId = id,
                    taskId = value.optString("task_id"),
                    decision = value.optString("decision"),
                    phase = storedPhase,
                    updatedAtUnixMs = value.optLong("updated_at_unix_ms"),
                    messageId = value.optString("message_id"),
                    operation = value.optString("operation"),
                    target = value.optString("target"),
                )
                put(id, ApprovalDecisionPresentation.afterRestart(status))
            }
        }
    }.getOrDefault(emptyMap())

    private fun saveApprovalDecision(status: ApprovalDecisionStatus) {
        val bounded = (approvalDecisions + (status.approvalId to status)).values
            .sortedBy { it.updatedAtUnixMs }
            .takeLast(20)
            .associateBy { it.approvalId }
        approvalDecisions = bounded
        persistApprovalDecisions(bounded)
    }

    /** Reduce authenticated supervisor decision results and task states into a durable, honest UI snapshot. */
    private fun reconcileApprovalDecisions(recentUpdates: List<Map<String, Any>>) {
        var next = approvalDecisions
        for (update in recentUpdates) {
            val decisionResult = update["approval_decision_result"] as? Map<*, *>
            if (decisionResult != null) {
                val typed = decisionResult.entries.mapNotNull { (key, value) ->
                    (key as? String)?.let { it to value }
                }.toMap()
                val id = typed["approval_id"] as? String ?: continue
                val previous = next[id] ?: continue
                ApprovalDecisionPresentation.authoritative(previous, typed, now)?.let { next = next + (id to it) }
                continue
            }
            val taskId = update["task_id"] as? String ?: continue
            val state = update["state"] as? String ?: continue
            next.values.filter { it.taskId == taskId }.forEach { previous ->
                ApprovalDecisionPresentation.taskState(previous, state, now)?.let { next = next + (it.approvalId to it) }
            }
        }
        if (next != approvalDecisions) {
            approvalDecisions = next
            persistApprovalDecisions(next)
            decisionNote = next.values.maxByOrNull { it.updatedAtUnixMs }?.let(ApprovalDecisionPresentation::label).orEmpty()
        }
    }

    private fun persistApprovalDecisions(records: Map<String, ApprovalDecisionStatus>) {
        val key = approvalHistoryBinding ?: return
        if (key != currentApprovalHistoryBinding()) return
        val array = JSONArray()
        records.values.sortedBy { it.updatedAtUnixMs }.takeLast(20).forEach { item ->
            array.put(JSONObject()
                .put("approval_id", item.approvalId)
                .put("task_id", item.taskId)
                .put("decision", item.decision)
                .put("phase", item.phase.name)
                .put("updated_at_unix_ms", item.updatedAtUnixMs)
                .put("operation", item.operation)
                .put("target", item.target))
        }
        // The old unbound "records" value is retained, never migrated into a selected pairing.
        approvalDecisionPrefs.edit().putString(key, array.toString()).apply()
    }

    private fun hasMacApiPairing(): Boolean =
        secureStore.deviceId().matches(Regex("[0-9a-f]{32}")) &&
            !secureStore.token().isNullOrBlank() && secureStore.baseUrl().isNotBlank()

    fun newChat() = ui {
        sessions.create()
        session = sessions.active()
        sessionList = sessions.all()
        overlay = null
        tab = Tab.HOME
    }

    fun openSession(id: String) = ui {
        sessions.open(id)
        session = sessions.active()
        overlay = null
        tab = Tab.HOME
    }

    fun openOverlay(value: Overlay?) = ui { overlay = value }

    fun selectTab(value: Tab) = ui {
        tab = value
        overlay = null
    }

    fun clearNotice() = ui { notice = "" }

    fun tick() = ui { now = System.currentTimeMillis() }

    fun destroy() {
        if (localAiRequestRunning) localAi.cancel()
        destroyed = true
        profileChangeRegistration.close()
        val activeWss = synchronized(localTaskEventLock) {
            localTaskEventStarts.clear()
            localTaskEventSessions.values.toList().also { localTaskEventSessions.clear() }
        }
        activeWss.forEach { runCatching { it.close() } }
        runCatching { localMacDiscoverySession?.close() }
        localMacDiscoverySession = null
        lanes.close()
        revenue.close()
        main.removeCallbacksAndMessages(null)
    }

    private fun ui(block: () -> Unit) {
        main.post { if (!destroyed) block() }
    }

    private fun background(executor: java.util.concurrent.ExecutorService = lanes.local, block: () -> Unit) {
        executor.execute {
            try {
                block()
            } catch (failure: Throwable) {
                val safeDetail = if (failure is IllegalArgumentException) failure.message?.take(120).orEmpty() else ""
                android.util.Log.w("JarvisStore", "background step failed: ${failure.javaClass.simpleName} $safeDetail", failure)
                ui { notice = "Jarvis hit an unexpected error. Try again." }
            }
        }
    }

    private fun deliveryError(failure: Throwable): String = when (failure) {
        is RelayHttpException -> when {
            failure.status == 401 && failure.code == "TIMESTAMP_SKEW" -> "Telegram delayed this request. It is saved on this phone and will retry with fresh authentication."
            failure.status == 401 -> "The saved pairing could not authenticate. Pairing data was kept; check the Mac connection in Settings."
            failure.status == 429 -> "The relay is rate-limited right now. This request stays saved on your phone for retry."
            else -> "Jarvis could not deliver this request. Check the connection, then send it again."
        }
        is ApiException -> when (failure.statusCode) {
            401 -> "The saved pairing could not authenticate. Pairing data was kept; check the Mac connection in Settings."
            403 -> "The Mac blocked this request because it is outside the enabled assistant scope."
            404 -> "The Mac did not record this request. Check the connection before sending it again."
            503 -> "Jarvis on the Mac is not ready. Check that its task runner is available."
            null -> "No confirmation yet. The Mac may still be working; this task is being checked."
            else -> "Jarvis could not accept this request. Edit it and try again."
        }
        else -> "Jarvis could not deliver this request. Check the connection, then send it again."
    }

    private companion object {
        const val MAC_API_PROBE_INTERVAL_MS = 15_000L
        const val MAC_TASK_EVENT_POLL_INTERVAL_MS = 15_000L
        const val SUPERVISOR_APPROVAL_POLL_INTERVAL_MS = 15_000L
        const val APPROVAL_STATE_STALE_AFTER_MS = 45_000L
        const val SUPERVISOR_DECISION_POLL_INTERVAL_MS = 15_000L
    }

    private fun localModelError(failure: Throwable): String = when (failure) {
        is com.jarvis.companion.localai.LocalAiException -> failure.message ?: "Local inference could not run."
        is com.jarvis.companion.localai.LocalModelException -> failure.message ?: "The selected model could not be imported."
        else -> "The local model could not be used (${failure.javaClass.simpleName})."
    }

    private fun mergeEntries(
        remote: List<Map<String, Any>>,
        local: List<Map<String, Any>>,
    ): List<Map<String, Any>> = (remote + local)
        .associateBy { it["message_id"] as? String ?: "" }
        .values
        .sortedBy { (it["created_at_unix_ms"] as? Number)?.toLong() ?: 0L }
}
