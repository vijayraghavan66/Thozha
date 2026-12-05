package com.jarvis.companion.ui

import android.content.Intent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.layout.size
import com.jarvis.companion.presentation.TaskTone
import com.jarvis.companion.presentation.HistoryAvailability
import com.jarvis.companion.presentation.supervisorTaskSnapshotRecords
import com.jarvis.companion.presentation.TaskProgressEvent
import com.jarvis.companion.presentation.TaskProgressPresentation
import com.jarvis.companion.presentation.TimelinePresentation
import com.jarvis.companion.presentation.TimelineRow
import com.jarvis.companion.presentation.orderActivityRecordsNewestFirst
import com.jarvis.companion.presentation.ApprovalDecisionPresentation
import com.jarvis.companion.presentation.ApprovalDecisionStatus
import com.jarvis.link.ApprovalReview
import com.jarvis.link.DevelopmentPlanReview
import com.jarvis.companion.model.TaskArtifact
import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.presentation.mergeNotificationTaskSnapshot

@Composable
fun ScreenHeader(title: String, subtitle: String) {
    Column(Modifier.fillMaxWidth().padding(start = JarvisSpace.Page, end = JarvisSpace.Page, top = 16.dp, bottom = 12.dp)) {
        BasicText(title, style = JarvisType.Title.copy(color = JarvisColor.Text))
        Spacer(Modifier.height(4.dp))
        BasicText(subtitle, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
    }
}

/** Task records from the Mac, grouped by real state. Nothing is shown as done until the Mac reports it. */
@Composable
fun ActivityScreen(store: JarvisStore, showHeader: Boolean = true) {
    var pendingArtifact by remember { mutableStateOf<TaskArtifact?>(null) }
    val saveArchive = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/zip")) { uri ->
        val artifact = pendingArtifact
        pendingArtifact = null
        if (uri != null && artifact != null) store.saveTaskArtifact(artifact, uri)
    }
    val sections = remember(store.entries, store.taskRegistry, store.macSupervisorTasks, store.notificationTaskSnapshot, store.now) {
        val entriesById = store.entries.associateBy { it["message_id"] as? String ?: "" }
        val merged = mutableListOf<Map<String, Any?>>().apply { addAll(store.entries) }
        val representedSupervisorIds = buildSet {
            store.entries.mapNotNullTo(this) { it["task_id"] as? String }
            store.taskRegistry.mapNotNullTo(this) {
                (it["supervisor_task_id"] as? String) ?: (it["task_id"] as? String)
            }
        }
        store.taskRegistry.forEach { task ->
            val requestId = task["request_id"] as? String ?: return@forEach
            val existing = entriesById[requestId]
            val row = LinkedHashMap<String, Any?>().apply {
                if (existing != null) putAll(existing)
                put("message_id", requestId)
                if (existing == null) put("text", if (task["execution_target"] == "PHONE") "On-device task" else "Request")
                val reported = existing?.get("state") as? String
                put(
                    "state",
                    reported?.takeIf(LinkSyncPolicy::isTerminalDeliveryState)
                        ?: task["status"] as? String ?: reported ?: "UNKNOWN",
                )
                put("summary", task["summary"] as? String ?: existing?.get("summary") ?: "")
                put("created_at_unix_ms", task["created_at_unix_ms"] ?: existing?.get("created_at_unix_ms") ?: 0L)
                put("updated_at_unix_ms", task["updated_at_unix_ms"] ?: existing?.get("updated_at_unix_ms") ?: 0L)
                put("transport", if (task["execution_target"] == "PHONE") "local" else existing?.get("transport") ?: "link")
                val supervisorId = task["supervisor_task_id"] as? String
                if (!supervisorId.isNullOrBlank()) put("task_id", supervisorId)
            }
            merged.removeAll { (it["message_id"] as? String) == requestId }
            merged.add(row)
        }
        merged.addAll(supervisorTaskSnapshotRecords(store.macSupervisorTasks, representedSupervisorIds))
        TimelinePresentation.sections(orderActivityRecordsNewestFirst(mergeNotificationTaskSnapshot(merged, store.notificationTaskSnapshot))) { clockTime(it) }
    }
    val focused = store.notificationTarget?.takeIf { it.kind == NotificationPolicy.TASK }
    val visibleSections = if (focused == null) sections else sections.map { section ->
        section.copy(rows = section.rows.filter { store.notificationTaskMatches(focused, it.taskId, it.requestId) })
    }.filter { it.rows.isNotEmpty() }
    BackHandler(enabled = focused != null) { store.clearNotificationTarget() }
    val connection = if (store.macApiPaired) store.taskHistoryAvailability else HistoryAvailability.UNPAIRED
    val syncMessage = connection.message(sections.isNotEmpty())
    Column(Modifier.fillMaxSize()) {
        if (showHeader) ScreenHeader("Activity", "Tasks as the Mac has reported them. Unconfirmed requests stay marked as such.")
        if (focused != null) {
            Column(Modifier.padding(horizontal = JarvisSpace.Page, vertical = 8.dp)) {
                BasicText("Task from notification", style = JarvisType.Section.copy(color = JarvisColor.Text))
                TextAction("Check status", filled = false, enabled = !store.notificationTaskLoading, onClick = store::retryNotificationTarget)
                TextAction("Show all tasks", filled = false, onClick = store::clearNotificationTarget)
            }
        }
        if (focused != null && visibleSections.isEmpty()) {
            EmptyNote(if (store.notificationTaskLoading) "Checking task" else "Task not available", "This view is reserved for the exact task on its original profile. It may be offline, no longer stored, or belong to a different selected server.")
        } else if (visibleSections.isEmpty() && connection == HistoryAvailability.READY) {
            EmptyNote("No tasks yet", "Requests you send and the Mac's real results appear here, with the state the Mac reports.")
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = JarvisSpace.Page, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (syncMessage != null) {
                    item(key = "task-history-connection") {
                        SurfaceCard {
                            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                BasicText(syncMessage, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
                                if (connection in setOf(HistoryAvailability.OFFLINE, HistoryAvailability.SERVER_ERROR)) {
                                    TextAction("Retry", filled = false, onClick = store::retryTaskHistory)
                                }
                            }
                        }
                    }
                }
                visibleSections.forEach { section ->
                    item(key = "header-${section.title}") {
                        Column(Modifier.padding(top = 8.dp, bottom = 2.dp)) { SectionLabel(section.title) }
                    }
                    items(section.rows, key = { it.requestId }) { row ->
                        val progress = remember(row.taskId, row.requestId, store.taskUpdates) {
                            TaskProgressPresentation.eventsFor(row.taskId, store.taskUpdates) { clockTime(it) }
                        }
                        TaskRow(row, progress, store) { artifact ->
                            pendingArtifact = artifact
                            saveArchive.launch(artifact.fileName)
                        }
                    }
                }
                item { Spacer(Modifier.height(16.dp)) }
            }
        }
    }
}

@Composable
private fun TaskRow(row: TimelineRow, progress: List<TaskProgressEvent>, store: JarvisStore, onSaveArtifact: (TaskArtifact) -> Unit) {
    val context = androidx.compose.ui.platform.LocalContext.current
    var showAllProgress by remember(row.requestId) { mutableStateOf(false) }
    val visibleProgress = if (showAllProgress) progress else progress.takeLast(1)
    SurfaceCard {
        Column {
            Row(verticalAlignment = Alignment.CenterVertically) {
                BasicText(
                    row.title.ifBlank { "Request" },
                    style = JarvisType.Section.copy(color = JarvisColor.Text),
                    maxLines = 2,
                    modifier = Modifier.weight(1f),
                )
                Spacer(Modifier.width(10.dp))
                StatusPill(row.statusLabel, row.tone)
            }
            if (row.detail.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                SelectionContainer {
                    BasicText(row.detail, style = JarvisType.Body.copy(color = JarvisColor.TextMuted))
                }
            }
            val footer = listOfNotNull(
                row.timeLabel.takeIf { it.isNotBlank() },
                row.taskId.takeIf { it.isNotBlank() }?.let { "Task ${it.take(8)}" },
            ).joinToString("  ·  ")
            if (footer.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                BasicText(footer, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
            }
            if (row.canCancel && row.transport == "api") {
                Spacer(Modifier.height(10.dp))
                TextAction(
                    if (row.requestId in store.cancellingRequests) "Requesting cancellation…" else "Cancel task",
                    filled = false,
                    enabled = row.requestId !in store.cancellingRequests,
                    modifier = Modifier.fillMaxWidth(),
                ) { store.cancelLinkTask(row.requestId) }
            }
            if (row.transport == "api" && row.tone == TaskTone.FAILED && row.taskId.isBlank() &&
                row.detail.startsWith("The Mac no longer has this task record.")) {
                Spacer(Modifier.height(10.dp))
                TextAction("Check task status", filled = false, modifier = Modifier.fillMaxWidth()) {
                    store.reconcileLinkTask(row.requestId)
                }
            }
            if (row.tone == TaskTone.COMPLETED && row.capabilityScope == "development" && row.taskId.matches(Regex("[0-9a-f]{32}"))) {
                Spacer(Modifier.height(10.dp))
                val artifacts = store.taskArtifacts[row.taskId]
                if (artifacts.isNullOrEmpty()) {
                    TextAction(
                        if (row.taskId in store.artifactLoadingTasks) "Checking project files…" else "Find project files",
                        filled = false,
                        enabled = row.taskId !in store.artifactLoadingTasks,
                        modifier = Modifier.fillMaxWidth(),
                    ) { store.loadTaskArtifacts(row.taskId) }
                } else {
                    SectionLabel("Project files")
                    Spacer(Modifier.height(6.dp))
                    artifacts.forEach { artifact ->
                        BasicText(
                            "${artifact.fileName} · ${artifact.sizeBytes} bytes · SHA-256 ${artifact.archiveSha256.take(16)}…",
                            style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
                        )
                        Spacer(Modifier.height(6.dp))
                        TextAction("Download verified ZIP", filled = true, modifier = Modifier.fillMaxWidth()) {
                            onSaveArtifact(artifact)
                        }
                        store.savedArtifacts[artifact.artifactId]?.let { uri ->
                            Spacer(Modifier.height(6.dp))
                            TextAction("Open or share ZIP", filled = false, modifier = Modifier.fillMaxWidth()) {
                                val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/zip")
                                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                runCatching { context.startActivity(Intent.createChooser(view, "Open project archive")) }
                                    .onFailure { store.notice = "The archive is saved and verified. Open it from My Files or share it from the selected folder." }
                            }
                        }
                    }
                }
            }
            val lifecycle = store.taskEventHistory.filter { it["task_id"] == row.requestId || (row.taskId.isNotBlank() && it["supervisor_task_id"] == row.taskId) }.takeLast(6)
            if (lifecycle.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                SectionLabel("Task timeline")
                Spacer(Modifier.height(6.dp))
                lifecycle.forEach { event ->
                    val at = (event["timestamp_unix_ms"] as? Number)?.toLong() ?: 0L
                    val label = event["event"] as? String ?: (event["status"] as? String ?: "Task event")
                    val detail = event["summary"] as? String ?: ""
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
                        BasicText(clockTime(at), style = JarvisType.Caption.copy(color = JarvisColor.TextMuted), modifier = Modifier.width(58.dp))
                        Column(Modifier.weight(1f)) {
                            BasicText(label, style = JarvisType.Caption.copy(color = JarvisColor.Text))
                            if (detail.isNotBlank()) BasicText(detail, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted), maxLines = 3)
                        }
                    }
                    Spacer(Modifier.height(5.dp))
                }
            }
            if (progress.isNotEmpty()) {
                Spacer(Modifier.height(12.dp))
                SectionLabel("Mac updates")
                Spacer(Modifier.height(8.dp))
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    visibleProgress.forEachIndexed { index, event ->
                        Row(verticalAlignment = Alignment.Top) {
                            Column(
                                Modifier.width(16.dp),
                                horizontalAlignment = Alignment.CenterHorizontally,
                            ) {
                                androidx.compose.foundation.layout.Box(
                                    Modifier.size(8.dp).clip(androidx.compose.foundation.shape.CircleShape)
                                        .background(toneColor(event.tone)),
                                )
                                if (index < visibleProgress.lastIndex) {
                                    Spacer(Modifier.height(3.dp))
                                    androidx.compose.foundation.layout.Box(
                                        Modifier.width(1.dp).height(24.dp).background(JarvisColor.Border),
                                    )
                                }
                            }
                            Spacer(Modifier.width(8.dp))
                            Column(Modifier.weight(1f)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    BasicText(event.label, style = JarvisType.Caption.copy(color = toneColor(event.tone), fontWeight = androidx.compose.ui.text.font.FontWeight.Medium), modifier = Modifier.weight(1f))
                                    if (event.timeLabel.isNotBlank()) {
                                        BasicText(event.timeLabel, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
                                    }
                                }
                                Spacer(Modifier.height(3.dp))
                                SelectionContainer {
                                    BasicText(event.detail, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
                                }
                            }
                        }
                    }
                }
                if (progress.size > 1) {
                    Spacer(Modifier.height(6.dp))
                    TextAction(
                        if (showAllProgress) "Show latest update" else "Show ${progress.size} Mac updates",
                        filled = false,
                        modifier = Modifier.fillMaxWidth(),
                    ) { showAllProgress = !showAllProgress }
                }
            }
        }
    }
}

/**
 * Exact operations waiting for a decision. Each card shows the operation, target, the Mac's redacted arguments,
 * the digest and the expiry. The decision controls appear only on the detail page, and only while not expired.
 */
@Composable
fun ApprovalsScreen(store: JarvisStore, showHeader: Boolean = true) {
    var selectedId by remember { mutableStateOf<String?>(null) }
    val focused = store.notificationTarget?.takeIf { it.kind == NotificationPolicy.APPROVAL }
    val selected = if (focused != null) store.approvals.firstOrNull { store.notificationApprovalMatches(focused, it) }
        else store.approvals.firstOrNull { it.approvalId == selectedId }
    if (focused == null && selectedId != null && selected == null) selectedId = null
    val back = { store.clearNotificationTarget(); selectedId = null }
    BackHandler(enabled = selected != null || focused != null, onBack = back)

    if (focused != null && selected == null) {
        val decision = if (com.jarvis.companion.link.NotificationBindings.isCurrent(androidx.compose.ui.platform.LocalContext.current, focused))
            store.approvalDecisionStatus(focused.id) else null
        Column(Modifier.fillMaxSize().padding(horizontal = JarvisSpace.Page)) {
            TextAction("Back to approvals", filled = false, onClick = back)
            EmptyNote(
                if (decision != null) "Approval decision status" else "Approval not available",
                decision?.let(ApprovalDecisionPresentation::label)
                    ?: "Checking the exact approval on its original profile. It may have expired, already been decided, or be unavailable while disconnected. Opening this notification sends no decision.",
            )
            TextAction("Check status", filled = false, onClick = store::retryTaskHistory)
        }
        return
    }

    val reduced = LocalReducedMotion.current
    AnimatedContent(
        targetState = selected,
        transitionSpec = { fadeIn(motionSpring<Float>(reduced)) togetherWith fadeOut(motionSpring<Float>(reduced)) },
        label = "approval-detail",
        modifier = Modifier.fillMaxSize(),
    ) { current ->
        if (current == null) {
            ApprovalList(store, showHeader) { selectedId = it.approvalId }
        } else {
            ApprovalDetail(store, current, onBack = back)
        }
    }
}

@Composable
private fun ApprovalList(store: JarvisStore, showHeader: Boolean, onSelect: (ApprovalReview) -> Unit) {
    val fresh = store.isApprovalStateFresh()
    Column(Modifier.fillMaxSize()) {
        if (showHeader) ScreenHeader("Approvals", "Exact operations the Mac is waiting on. Nothing runs until you approve it once.")
        if (store.approvals.isEmpty() && store.approvalDecisions.isEmpty()) {
            if (fresh) {
                EmptyNote("Nothing waiting", "Requests for approval appear here until you decide or they expire.")
            } else {
                EmptyNote("Approval status unavailable", "Check the connection to confirm pending approvals on the Mac.")
            }
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = JarvisSpace.Page, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                // Keep the current approval ahead of historical decisions so stale history cannot bury it.
                if (store.approvals.isNotEmpty()) item(key = "pending-approvals-heading") {
                    SectionLabel(if (fresh) "Waiting for you" else "Pending status unconfirmed")
                }
                items(store.approvals, key = { it.approvalId }) { review ->
                    SurfaceCard(onClick = { onSelect(review) }) {
                        Column {
                            BasicText(review.operation, style = JarvisType.Section.copy(color = JarvisColor.Text), maxLines = 2)
                            Spacer(Modifier.height(4.dp))
                            BasicText(review.target, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted), maxLines = 2)
                            Spacer(Modifier.height(10.dp))
                            val actionable = store.isApprovalActionable(review)
                            StatusPill(
                                when {
                                    actionable -> remainingLabel(review.expiresAtUnixMs, store.now)
                                    !store.isApprovalStateFresh() -> "Status not confirmed"
                                    review.expiresAtUnixMs <= store.now -> "Expired"
                                    else -> "No longer pending"
                                },
                                if (actionable) TaskTone.WAITING else TaskTone.UNKNOWN,
                            )
                        }
                    }
                }
                if (store.approvalDecisions.isNotEmpty()) {
                    item(key = "decision-history-heading") { SectionLabel("Decision status") }
                    items(store.approvalDecisions.values.sortedByDescending { it.updatedAtUnixMs }, key = { "decision-${it.approvalId}" }) { status ->
                        ApprovalDecisionCard(status, store)
                    }
                }
            }
        }
    }
}

@Composable
private fun ApprovalDecisionCard(status: ApprovalDecisionStatus, store: JarvisStore) {
    SurfaceCard {
        Column {
            BasicText(status.operation.ifBlank { "Approval decision" }, style = JarvisType.Section.copy(color = JarvisColor.Text), maxLines = 2)
            if (status.target.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                BasicText(status.target, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted), maxLines = 2)
            }
            Spacer(Modifier.height(8.dp))
            BasicText(ApprovalDecisionPresentation.label(status), style = JarvisType.Body.copy(color = JarvisColor.Text))
            Spacer(Modifier.height(4.dp))
            BasicText("Task ${status.taskId.take(8)}", style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
            if (status.phase !in setOf(
                    com.jarvis.companion.presentation.ApprovalDecisionPhase.COMPLETED,
                    com.jarvis.companion.presentation.ApprovalDecisionPhase.REJECTED,
                    com.jarvis.companion.presentation.ApprovalDecisionPhase.EXPIRED,
                    com.jarvis.companion.presentation.ApprovalDecisionPhase.CANCELLED,
                    com.jarvis.companion.presentation.ApprovalDecisionPhase.FAILED,
                )) {
                Spacer(Modifier.height(8.dp))
                TextAction("Check status", filled = false) { store.refreshApprovalDecisionStatus() }
            }
        }
    }
}

@Composable
private fun ApprovalDetail(store: JarvisStore, review: ApprovalReview, onBack: () -> Unit) {
    val expired = review.expiresAtUnixMs <= store.now
    val approvalActionable = store.isApprovalActionable(review)
    val decisionStatus = store.approvalDecisionStatus(review.approvalId)
    val canRetryDecision = decisionStatus?.phase == com.jarvis.companion.presentation.ApprovalDecisionPhase.DELIVERY_FAILED &&
        store.isSupervisorApprovalPending(review) && store.isRevenueApprovalVerified(review)
    val business = review.operation in com.jarvis.companion.revenue.RevenueContract.operations
    val decisionBlocksTap = ApprovalDecisionPresentation.blocksAnotherTap(decisionStatus)
    val goalAction = store.goalActionForApproval(review.approvalId)
    val bookingDetails = store.bookingDetailsForApproval(review.approvalId)
    val bookingApprovalAllowed = com.jarvis.companion.presentation.GoalApprovalPresentation.canApprove(
        goalAction, bookingDetails, review.expiresAtUnixMs, store.now, review.operation,
    ) && approvalActionable
    Column(Modifier.fillMaxSize().padding(horizontal = JarvisSpace.Page)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconAction(JarvisIcons.Back, "Back to approvals", onClick = onBack)
            BasicText("Approval", style = JarvisType.Section.copy(color = JarvisColor.Text))
        }
        Spacer(Modifier.height(12.dp))
        Column(Modifier.fillMaxWidth().weight(1f, fill = true).verticalScroll(rememberScrollState())) {
            if (goalAction != null) GoalActionApprovalDetails(goalAction)
            if (bookingDetails != null) BookingApprovalCard(bookingDetails)
            DetailField("Operation", review.operation)
            DetailField("Target", review.target)
            val plan = review.developmentPlan
            if (business) {
                RevenueApprovalCard(store, review)
            } else if (plan == null) {
                DetailField("Arguments (redacted by the Mac)", review.redactedSummary.ifBlank { "None reported" })
            } else {
                DetailField("Reason", review.redactedSummary.ifBlank { "Review the complete plan below." })
                DevelopmentPlanDetails(plan)
            }
            DetailField("Supervisor operation digest", review.canonicalArgumentsDigest)
            DetailField(
                "Expires",
                "${expiryClock(review.expiresAtUnixMs)} · ${remainingLabel(review.expiresAtUnixMs, store.now)}",
            )
            Spacer(Modifier.height(8.dp))
            BasicText(
                if (business) "Approving records authorization for this exact business revision. It does not submit anything or move money. A changed or expired request is refused."
                else "Approving runs this exact operation once on the paired host. A changed or expired request is refused.",
                style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
            )
        }
        if (decisionStatus != null) {
            SurfaceCard {
                Column {
                    BasicText(ApprovalDecisionPresentation.label(decisionStatus), style = JarvisType.Section.copy(color = JarvisColor.Text))
                    Spacer(Modifier.height(8.dp))
                    TextAction("Check status", filled = false) { store.refreshApprovalDecisionStatus() }
                }
            }
            Spacer(Modifier.height(12.dp))
        }
        if (expired) {
            BasicText("This approval expired. The Mac will not run it.", style = JarvisType.Section.copy(color = JarvisColor.Failed))
            Spacer(Modifier.height(16.dp))
        } else if (!approvalActionable && !canRetryDecision) {
            BasicText(
                if (!store.isRevenueApprovalVerified(review)) "The complete business review is unavailable or its digest does not match. No decision can be sent."
                else if (!store.isApprovalStateFresh()) "The Supervisor status is stale. Refreshing is required before any decision can be sent."
                else "The Supervisor no longer reports this operation as pending. No decision can be sent.",
                style = JarvisType.Caption.copy(color = JarvisColor.Waiting),
            )
            Spacer(Modifier.height(12.dp))
            TextAction("Refresh Supervisor status", filled = false) { store.refreshLocal() }
            Spacer(Modifier.height(16.dp))
        } else if (decisionStatus?.phase == com.jarvis.companion.presentation.ApprovalDecisionPhase.DELIVERY_FAILED) {
            BasicText(
                "Only the same decision can be retried. The supervisor did not confirm this submission.",
                style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
            )
            Spacer(Modifier.height(10.dp))
            TextAction(
                if (decisionStatus.decision == "approve") "Retry approval delivery" else "Retry rejection delivery",
                filled = true,
                enabled = !store.decisionInFlight,
                modifier = Modifier.fillMaxWidth(),
            ) {
                store.decide(review, decisionStatus.decision)
            }
            Spacer(Modifier.height(16.dp))
        } else if (decisionBlocksTap) {
            BasicText("This approval decision has already been submitted. Wait for the Mac's authoritative result; do not send it again.", style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
            Spacer(Modifier.height(16.dp))
        } else {
            if (store.decisionInFlight) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Spinner(color = JarvisColor.Sage)
                    Spacer(Modifier.width(10.dp))
                    BasicText(store.decisionNote, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
                }
                Spacer(Modifier.height(12.dp))
            }
            if (!bookingApprovalAllowed) {
                BasicText(
                    "Booking or hold approval is disabled because required seat IDs or complete pricing are missing.",
                    style = JarvisType.Caption.copy(color = JarvisColor.Waiting),
                )
                Spacer(Modifier.height(10.dp))
            }
            TextAction("Approve once", filled = true, enabled = !store.decisionInFlight && bookingApprovalAllowed, modifier = Modifier.fillMaxWidth()) {
                store.decide(review, "approve")
            }
            Spacer(Modifier.height(10.dp))
            TextAction("Reject", filled = false, enabled = !store.decisionInFlight, modifier = Modifier.fillMaxWidth()) {
                store.decide(review, "reject")
            }
            Spacer(Modifier.height(24.dp))
        }
    }
}

@Composable
private fun GoalActionApprovalDetails(action: com.jarvis.companion.model.GoalActionDetails) {
    SurfaceCard {
        Column {
            SectionLabel("Goal action")
            Spacer(Modifier.height(8.dp))
            DetailField("Goal", action.goalTitle.ifBlank { "Not provided" })
            DetailField("Provider", action.providerName.ifBlank { action.providerId.ifBlank { "Not provided" } })
            DetailField("Operation", action.operation.ifBlank { "Not provided" })
            if (action.stepKey.isNotBlank()) DetailField("Execution step", action.stepKey)
            DetailField("Exact action", action.actionSummary.ifBlank { "Not provided" })
            DetailField("Action digest", action.actionDigest)
        }
    }
    Spacer(Modifier.height(12.dp))
}

@Composable
private fun BookingApprovalCard(details: com.jarvis.companion.model.BookingApprovalDetails) {
    val fields = com.jarvis.companion.presentation.GoalApprovalPresentation.fields(details)
    SurfaceCard {
        Column {
            SectionLabel("Booking details")
            Spacer(Modifier.height(8.dp))
            fields.filter { it.label !in setOf("Total", "Quote completeness") }.forEach { DetailField(it.label, it.value) }
            SectionLabel("Itemized charges")
            Spacer(Modifier.height(6.dp))
            if (details.charges.isEmpty()) {
                BasicText("Not provided", style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
            } else details.charges.forEach { charge ->
                val amount = charge.amountMinor?.let { minor ->
                    if (!details.currency.isNullOrBlank()) "${details.currency} ${com.jarvis.companion.presentation.GoalApprovalPresentation.formatMinor(minor)}"
                    else com.jarvis.companion.presentation.GoalApprovalPresentation.formatMinor(minor)
                } ?: "Not provided"
                BasicText("${charge.label}: $amount", style = JarvisType.Caption.copy(color = JarvisColor.Text))
            }
            DetailField(
                "Total",
                if (details.totalMinor != null && !details.currency.isNullOrBlank()) {
                    "${details.currency} ${com.jarvis.companion.presentation.GoalApprovalPresentation.formatMinor(details.totalMinor)}"
                } else "Not provided",
            )
            if (details.conditions.isNotEmpty()) DetailField("Conditions", details.conditions.joinToString("\n"))
            details.expiresAt?.let { DetailField("Provider quote expiry", it) }
            if (details.quoteComplete != true) {
                BasicText(
                    "Quote incomplete. Missing provider data is shown as not provided; final booking cannot be approved.",
                    style = JarvisType.Caption.copy(color = JarvisColor.Waiting),
                )
            }
        }
    }
    Spacer(Modifier.height(12.dp))
}

@Composable
private fun DevelopmentPlanDetails(plan: DevelopmentPlanReview) {
    SectionLabel("Complete approved scope")
    Spacer(Modifier.height(4.dp))
    DetailField("Plan ID", plan.planId)
    DetailField("Workspace", plan.workspaceRoot)
    DetailField("Paired device", plan.deviceId)
    DetailField("User binding", plan.userId)
    DetailField("Permitted operations", plan.allowedOps.joinToString("\n"))
    DetailField("Permitted paths", if (plan.allowedPaths.isEmpty() || "" in plan.allowedPaths) "Entire workspace" else plan.allowedPaths.joinToString("\n"))
    DetailField("Maximum file size", "${plan.maxFileBytes} bytes")
    DetailField("Maximum total write bytes", "${plan.maxTotalBytes} bytes")
    DetailField("Write count", plan.maxWrites.toString())
    DetailField("Test runs", plan.maxTestRuns.toString())
    DetailField("Repair attempts", plan.maxRepairs.toString())
    DetailField("Maximum task duration", "${plan.maxDurationSeconds} seconds")
    DetailField("Capability lifetime", "${plan.ttlSeconds} seconds")
    DetailField("Plan digest", plan.planDigest)
    BasicText(
        "Approval authorizes only these operations and paths within these limits. Codex shell and independent sandbox approvals remain separate.",
        style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
    )
    Spacer(Modifier.height(16.dp))
}

@Composable
private fun DetailField(label: String, value: String) {
    Column(Modifier.fillMaxWidth().padding(bottom = 16.dp)) {
        SectionLabel(label)
        Spacer(Modifier.height(4.dp))
        SelectionContainer {
            BasicText(value, style = JarvisType.Body.copy(color = JarvisColor.Text))
        }
    }
}
