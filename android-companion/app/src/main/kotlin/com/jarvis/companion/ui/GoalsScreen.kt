package com.jarvis.companion.ui

import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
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
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.jarvis.companion.model.GoalProgressEvent
import com.jarvis.companion.model.GoalSnapshot
import com.jarvis.companion.model.TaskArtifact
import com.jarvis.companion.presentation.TaskTone
import com.jarvis.companion.presentation.HistoryAvailability
import com.jarvis.companion.presentation.readableTaskSummary
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.delay

@Composable
fun GoalsScreen(store: JarvisStore, onReviewApprovals: () -> Unit) {
    var selectedId by rememberSaveable { mutableStateOf("") }
    val selected = store.selectedGoal?.takeIf { it.goalId == selectedId }
        ?: store.goals.firstOrNull { it.goalId == selectedId }

    LaunchedEffect(selectedId, store.macApiPaired) {
        store.refreshGoals(selectedId.takeIf { it.isNotBlank() }, force = true)
        while (true) {
            delay(if (selectedId.isNotBlank() || store.hasActiveGoals()) 3_000L else 15_000L)
            store.refreshGoals(selectedId.takeIf { it.isNotBlank() })
        }
    }
    BackHandler(enabled = selectedId.isNotBlank()) {
        selectedId = ""
        store.clearGoalSelection()
    }

    if (selectedId.isNotBlank() && selected != null) {
        GoalDetailScreen(
            goal = selected,
            events = store.goalEvents.filter { it.goalId == selected.goalId },
            store = store,
            onBack = {
                selectedId = ""
                store.clearGoalSelection()
            },
            onReviewApprovals = onReviewApprovals,
        )
    } else {
        GoalListScreen(
            store = store,
            onOpenGoal = { goal ->
                selectedId = goal.goalId
                store.refreshGoals(goal.goalId, force = true)
            },
            onCreated = { goal -> selectedId = goal.goalId },
        )
    }
}

@Composable
private fun GoalListScreen(
    store: JarvisStore,
    onOpenGoal: (GoalSnapshot) -> Unit,
    onCreated: (GoalSnapshot) -> Unit,
) {
    var title by rememberSaveable { mutableStateOf("") }
    var objective by rememberSaveable { mutableStateOf("") }
    var deadlineDays by rememberSaveable { mutableIntStateOf(1) }
    val canSubmit = store.macApiPaired && title.isNotBlank() && objective.isNotBlank() && !store.goalsSubmitting

    Column(Modifier.fillMaxSize()) {
        ScreenHeader("Goals", "Long-running work saved and resumed by your Mac.")
        if (!store.macApiPaired) {
            EmptyNote("Connect a Mac", "Pair this phone with your Mac to create and follow durable goals.")
            return@Column
        }
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = JarvisSpace.Page, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item {
                SurfaceCard {
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        BasicText("Create a goal", style = JarvisType.Section.copy(color = JarvisColor.Text))
                        GoalInputField(
                            value = title,
                            onValueChange = { title = it.take(96) },
                            placeholder = "A short title",
                            singleLine = true,
                            accessibilityLabel = "Goal title",
                        )
                        GoalInputField(
                            value = objective,
                            onValueChange = { objective = it.take(20_000) },
                            placeholder = "What would you like the assistant to accomplish?",
                            singleLine = false,
                            accessibilityLabel = "Goal description",
                        )
                        BasicText("Deadline", style = JarvisType.Label.copy(color = JarvisColor.TextMuted))
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            listOf(1, 3, 7).forEach { days ->
                                TextAction(
                                    if (days == 1) "24 hours" else "$days days",
                                    filled = deadlineDays == days,
                                    modifier = Modifier.weight(1f),
                                ) { deadlineDays = days }
                            }
                        }
                        BasicText(
                            "The Mac stores each step and waits between checks; it does not keep a model running while idle.",
                            style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
                        )
                        if (store.goalsSubmitting) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Spinner(color = JarvisColor.Sage)
                                Spacer(Modifier.size(8.dp))
                                BasicText("Saving goal on the Mac…", style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
                            }
                        }
                        TextAction(
                            "Start goal",
                            filled = true,
                            enabled = canSubmit,
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            val deadline = Instant.now().plusSeconds(deadlineDays * 86_400L).toString()
                            store.submitGoal(title, objective, deadline, onCreated)
                        }
                    }
                }
            }
            store.goalHistoryAvailability.message(store.goals.isNotEmpty())?.let { message ->
                item(key = "goal-history-connection") {
                    val canRetry = store.goalHistoryAvailability in setOf(HistoryAvailability.OFFLINE, HistoryAvailability.SERVER_ERROR)
                    GoalMessage(message, TaskTone.WAITING, actionLabel = if (canRetry) "Retry" else null) {
                        store.refreshGoals(force = true)
                    }
                }
            }
            if (store.goalError.isNotBlank()) {
                item { GoalMessage(store.goalError, tone = TaskTone.FAILED, actionLabel = "Retry") { store.refreshGoals(force = true) } }
            } else if (store.goalNotice.isNotBlank()) {
                item { GoalMessage(store.goalNotice, tone = TaskTone.RUNNING) }
            }
            if (store.goals.isEmpty() && store.goalHistoryAvailability == HistoryAvailability.READY) {
                item {
                    SurfaceCard {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            BasicText("No goals yet", style = JarvisType.Section.copy(color = JarvisColor.Text))
                            BasicText("Your Mac will keep the authoritative goal history.", style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
                        }
                    }
                }
            } else if (store.goals.isNotEmpty()) {
                item { SectionLabel("Saved goals") }
                items(store.goals, key = { it.goalId }) { goal ->
                    SurfaceCard(onClick = { onOpenGoal(goal) }) {
                        Column(verticalArrangement = Arrangement.spacedBy(7.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                BasicText(goal.title, modifier = Modifier.weight(1f), style = JarvisType.Section.copy(color = JarvisColor.Text), maxLines = 2)
                                Spacer(Modifier.size(8.dp))
                                StatusPill(goalStatusLabel(goal.status), goalTone(goal.status))
                            }
                            if (goal.summary.isNotBlank()) BasicText(goal.summary, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted), maxLines = 3)
                            Row {
                                BasicText("Updated ${formatGoalTime(goal.updatedAt)}", modifier = Modifier.weight(1f), style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
                                BasicText("Open details", style = JarvisType.Caption.copy(color = JarvisColor.Sage))
                            }
                        }
                    }
                }
            }
            item { Spacer(Modifier.height(16.dp)) }
        }
    }
}

@Composable
private fun GoalDetailScreen(
    goal: GoalSnapshot,
    events: List<GoalProgressEvent>,
    store: JarvisStore,
    onBack: () -> Unit,
    onReviewApprovals: () -> Unit,
) {
    var confirmCancel by rememberSaveable(goal.goalId) { mutableStateOf(false) }
    var pendingArtifact by remember(goal.goalId) { mutableStateOf<TaskArtifact?>(null) }
    val saveArchive = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/zip")) { destination ->
        val artifact = pendingArtifact
        pendingArtifact = null
        if (destination != null && artifact != null) store.saveTaskArtifact(artifact, destination)
    }
    val status = goal.status.uppercase()
    val verifiedCurrent = store.goalHistoryAvailability == HistoryAvailability.READY
    val missingEvidence = goal.lastErrorCode in setOf("SUPERVISOR_TOOL_EVIDENCE_MISSING", "LINK_TASK_NEEDS_REVIEW")
    val canCancel = status in setOf("ACTIVE", "WAITING_UNTIL", "WAITING_APPROVAL", "NEEDS_USER")
    val canResume = status in setOf("NEEDS_USER", "NEEDS_REVIEW")
    Column(Modifier.fillMaxSize().padding(horizontal = JarvisSpace.Page)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconAction(JarvisIcons.Back, "Back to goals", onClick = onBack)
            BasicText("Goal", style = JarvisType.Section.copy(color = JarvisColor.Text))
        }
        Spacer(Modifier.height(8.dp))
        Column(Modifier.weight(1f, fill = true).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            SurfaceCard {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        BasicText(goal.title, modifier = Modifier.weight(1f), style = JarvisType.Section.copy(color = JarvisColor.Text))
                        StatusPill(goalStatusLabel(goal.status), goalTone(goal.status))
                    }
                    if (goal.summary.isNotBlank()) BasicText(goal.summary, style = JarvisType.Body.copy(color = JarvisColor.TextMuted))
                    GoalDetailField("Deadline", formatGoalTime(goal.deadlineAt))
                    goal.nextWakeAt?.let { GoalDetailField("Next check", formatGoalTime(it)) }
                    GoalDetailField("Progress checkpoint", "${goal.checkpointVersion} · step ${goal.stepIndex + 1}")
                    GoalDetailField("Retry budget", "${goal.attemptsRemaining} remaining · ${goal.attemptsUsed} used")
                    if (missingEvidence) {
                        GoalDetailField("Verification", "Some requested actions lack verified execution evidence.")
                    } else {
                        goal.lastErrorCode?.let { GoalDetailField("Last error", it) }
                    }
                    val finalText = readableTaskSummary(goal.resultText?.takeIf { it.isNotBlank() } ?: goal.resultSummary.orEmpty())
                    if (finalText.isNotBlank()) {
                        val label = if (canCancel) "Latest update" else if (status == "NEEDS_REVIEW") "Partial result" else "Final result"
                        GoalDetailField(label, finalText)
                    }
                    if (status == "WAITING_APPROVAL") {
                        BasicText("This goal needs a decision before its next authorized action.", style = JarvisType.Caption.copy(color = JarvisColor.Waiting))
                        TextAction("Review approvals", filled = true, modifier = Modifier.fillMaxWidth(), onClick = onReviewApprovals)
                    }
                    if (status == "NEEDS_REVIEW" && !missingEvidence) {
                        BasicText("The previous action may have reached its provider. Check its state before resuming.", style = JarvisType.Caption.copy(color = JarvisColor.Waiting))
                    }
                    if (canResume) {
                        TextAction(
                            if (status == "NEEDS_REVIEW") "I checked the state — resume" else "Resume goal",
                            filled = true,
                            enabled = verifiedCurrent && goal.goalId !in store.goalOperationsInFlight,
                            modifier = Modifier.fillMaxWidth(),
                        ) { store.resumeGoal(goal.goalId, confirmedState = status == "NEEDS_REVIEW") }
                    }
                    if (canCancel) {
                        if (confirmCancel) {
                            SurfaceCard {
                                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                    BasicText("Cancel this goal?", style = JarvisType.Section.copy(color = JarvisColor.Text))
                                    BasicText(
                                        "The Mac will stop future steps. If an external action is already in flight, it may require review.",
                                        style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
                                    )
                                    TextAction(
                                        "Confirm cancellation",
                                        filled = true,
                                        enabled = verifiedCurrent && goal.goalId !in store.goalOperationsInFlight,
                                        modifier = Modifier.fillMaxWidth(),
                                    ) {
                                        confirmCancel = false
                                        store.cancelGoal(goal.goalId)
                                    }
                                    TextAction("Keep goal", filled = false, modifier = Modifier.fillMaxWidth()) { confirmCancel = false }
                                }
                            }
                        } else {
                            TextAction("Cancel goal", filled = false, enabled = verifiedCurrent && goal.goalId !in store.goalOperationsInFlight, modifier = Modifier.fillMaxWidth()) {
                                confirmCancel = true
                            }
                        }
                    }
                }
            }
            store.goalHistoryAvailability.message(hasSavedEntries = true)?.let { message ->
                GoalMessage(message, TaskTone.WAITING, actionLabel = "Retry") { store.refreshGoals(goal.goalId, force = true) }
            }
            if (store.goalError.isNotBlank()) GoalMessage(store.goalError, TaskTone.FAILED) { store.refreshGoals(goal.goalId, force = true) }
            if (store.goalNotice.isNotBlank()) GoalMessage(store.goalNotice, TaskTone.RUNNING)
            if (goal.artifacts.isNotEmpty()) {
                SurfaceCard {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        SectionLabel("Verified artifacts")
                        goal.artifacts.forEach { artifact ->
                            BasicText(
                                "${artifact.fileName} · ${artifact.sizeBytes} bytes",
                                style = JarvisType.Caption.copy(color = JarvisColor.Text),
                            )
                            BasicText(
                                "SHA-256 ${artifact.archiveSha256.take(16)}…",
                                style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
                            )
                            TextAction("Download verified ZIP", filled = true, modifier = Modifier.fillMaxWidth()) {
                                pendingArtifact = artifact
                                saveArchive.launch(artifact.fileName)
                            }
                        }
                    }
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                SectionLabel("Execution progress", Modifier.weight(1f))
                TextAction("Refresh", filled = false, onClick = { store.refreshGoals(goal.goalId, force = true) })
            }
            if (events.isEmpty()) {
                SurfaceCard {
                    BasicText(
                        when {
                            store.goalsLoading -> "Checking the Mac for progress…"
                            !verifiedCurrent -> "Progress is unavailable until the Mac reconnects."
                            else -> "No progress events have arrived yet."
                        },
                        style = JarvisType.Caption.copy(color = JarvisColor.TextMuted),
                    )
                }
            } else {
                events.forEach { event -> GoalEventCard(event) }
            }
            if (store.goalsLoading) Row(verticalAlignment = Alignment.CenterVertically) {
                Spinner(color = JarvisColor.Sage)
                Spacer(Modifier.size(8.dp))
                BasicText("Syncing with the Mac…", style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
            }
            Spacer(Modifier.height(16.dp))
        }
    }
}

@Composable
private fun GoalEventCard(event: GoalProgressEvent) {
    val tone = when {
        event.type.endsWith("failed") || event.type.endsWith("expired") -> TaskTone.FAILED
        event.type.endsWith("approval") -> TaskTone.WAITING
        event.type.endsWith("completed") -> TaskTone.COMPLETED
        else -> TaskTone.RUNNING
    }
    SurfaceCard {
        Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                BasicText(goalEventLabel(event.type), modifier = Modifier.weight(1f), style = JarvisType.Section.copy(color = toneColor(tone)))
                BasicText(formatGoalTime(event.createdAt), style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
            }
            BasicText(event.summary, style = JarvisType.Body.copy(color = JarvisColor.Text))
            event.progress?.let { progress ->
                Box(Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(4.dp)).background(JarvisColor.Border)) {
                    Box(Modifier.fillMaxWidth(progress / 100f).height(6.dp).background(JarvisColor.Sage))
                }
                BasicText("$progress%", style = JarvisType.Caption.copy(color = JarvisColor.TextMuted))
            }
        }
    }
}

@Composable
private fun GoalDetailField(label: String, value: String) {
    Column(Modifier.fillMaxWidth()) {
        SectionLabel(label)
        BasicText(value, style = JarvisType.Body.copy(color = JarvisColor.Text))
    }
}

@Composable
private fun GoalInputField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    singleLine: Boolean,
    accessibilityLabel: String,
) {
    BasicTextField(
        value = value,
        onValueChange = onValueChange,
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(JarvisColor.Background)
            .padding(horizontal = 14.dp, vertical = 12.dp)
            .semantics { contentDescription = accessibilityLabel },
        textStyle = JarvisType.Body.copy(color = JarvisColor.Text),
        cursorBrush = SolidColor(JarvisColor.Sage),
        singleLine = singleLine,
        minLines = if (singleLine) 1 else 3,
        maxLines = if (singleLine) 1 else 8,
        keyboardOptions = KeyboardOptions(
            capitalization = KeyboardCapitalization.Sentences,
            imeAction = if (singleLine) ImeAction.Next else ImeAction.Default,
        ),
        decorationBox = { inner ->
            Box {
                if (value.isEmpty()) BasicText(placeholder, style = JarvisType.Body.copy(color = JarvisColor.TextMuted))
                inner()
            }
        },
    )
}

@Composable
private fun GoalMessage(message: String, tone: TaskTone, actionLabel: String? = null, onAction: () -> Unit = {}) {
    SurfaceCard {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            BasicText(message, style = JarvisType.Caption.copy(color = toneColor(tone)))
            if (actionLabel != null) TextAction(actionLabel, filled = false, modifier = Modifier.fillMaxWidth(), onClick = onAction)
        }
    }
}

private fun goalTone(status: String): TaskTone = when (status.uppercase()) {
    "ACTIVE", "WAITING_UNTIL" -> TaskTone.RUNNING
    "WAITING_APPROVAL", "NEEDS_USER", "NEEDS_REVIEW" -> TaskTone.WAITING
    "COMPLETED" -> TaskTone.COMPLETED
    "FAILED", "EXPIRED" -> TaskTone.FAILED
    "CANCELLED" -> TaskTone.CANCELLED
    else -> TaskTone.UNKNOWN
}

private fun goalStatusLabel(status: String): String = when (status.uppercase()) {
    "ACTIVE" -> "Running"
    "WAITING_UNTIL" -> "Scheduled"
    "WAITING_APPROVAL" -> "Awaiting approval"
    "NEEDS_USER" -> "Needs you"
    "NEEDS_REVIEW" -> "Review needed"
    "COMPLETED" -> "Completed"
    "FAILED" -> "Failed"
    "CANCELLED" -> "Cancelled"
    "EXPIRED" -> "Expired"
    else -> "Status unknown"
}

private fun goalEventLabel(type: String): String = when (type.substringAfterLast('.').lowercase()) {
    "created" -> "Goal created"
    "claimed" -> "Step started"
    "step_started" -> "Step started"
    "step_finished" -> "Step finished"
    "step_retry_scheduled" -> "Retry scheduled"
    "lease_recovered" -> "Resumed after restart"
    "approval_resolved" -> "Approval accepted"
    "approval_rejected" -> "Approval rejected"
    "approval_expired" -> "Approval expired"
    "cancelled" -> "Goal cancelled"
    "completed" -> "Goal completed"
    "failed" -> "Goal failed"
    "needs_review" -> "Review needed"
    "woken" -> "Goal resumed"
    else -> "Progress update"
}

private fun formatGoalTime(value: String): String = runCatching {
    val time = OffsetDateTime.parse(value).toInstant()
    DateTimeFormatter.ofPattern("MMM d, HH:mm").withZone(ZoneId.systemDefault()).format(time)
}.getOrDefault(value.takeIf { it.isNotBlank() } ?: "Time not provided")
