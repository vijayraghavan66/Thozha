package com.jarvis.companion.ui

import android.Manifest
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.jarvis.companion.link.LinkAlerts
import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.revenue.RevenueApprovalDetails
import com.jarvis.companion.revenue.RevenueContract
import com.jarvis.companion.revenue.RevenueDashboard
import com.jarvis.companion.revenue.RevenueEntity
import com.jarvis.companion.revenue.RevenueKind
import com.jarvis.companion.revenue.RevenueNotificationPolicy
import com.jarvis.companion.revenue.RevenuePresentation
import com.jarvis.link.ApprovalReview
import kotlinx.coroutines.delay
import org.json.JSONObject

private enum class BusinessSection(val label: String, val kind: RevenueKind? = null) {
    OVERVIEW("Overview"), OPPORTUNITIES("Opportunities", RevenueKind.OPPORTUNITY), PROPOSALS("Proposals", RevenueKind.PROPOSAL),
    JOBS("Jobs", RevenueKind.JOB), DELIVERIES("Deliveries", RevenueKind.DELIVERY),
    MONEY("Money", RevenueKind.PAYMENT), CUSTOMERS("Customers", RevenueKind.CUSTOMER), HISTORY("History"),
}

@Composable
fun RevenueScreen(store: JarvisStore) {
    val state = store.revenue
    var section by rememberSaveable { mutableStateOf(BusinessSection.OVERVIEW) }
    var recordMode by rememberSaveable { mutableStateOf("live") }
    val blockedNotification = store.notificationTarget?.kind in NotificationPolicy.revenueKinds && store.notificationRouteError.isNotBlank()
    LaunchedEffect(store.notificationTarget, blockedNotification, state.selection) {
        val target = store.notificationTarget
        val kind = target?.let(RevenueNotificationPolicy::kind)
        if (!blockedNotification && target != null && kind != null && state.selection != (kind to target.id)) state.select(kind, target.id)
    }
    LaunchedEffect(state.selection, store.macApiPaired, blockedNotification) {
        if (!blockedNotification) {
            state.refresh(force = true)
            while (true) { delay(15_000L); state.refresh() }
        }
    }
    BackHandler(enabled = state.selection != null) { state.clearSelection(); store.clearNotificationTarget() }
    Column(Modifier.fillMaxSize()) {
        ScreenHeader("Revenue Mode", "A separate business workspace on your paired host.")
        if (blockedNotification) {
            Column(Modifier.padding(horizontal = JarvisSpace.Page), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                RevenueMessage(store.notificationRouteError)
                TextAction("Close this notification", filled = false) { store.clearNotificationTarget(); state.clearSelection(); state.refresh(force = true) }
            }
            return@Column
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = JarvisSpace.Page), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (state.selection != null) TextAction("Back to business", filled = false, modifier = Modifier.weight(1f)) {
                state.clearSelection(); store.clearNotificationTarget()
            }
            TextAction(if (state.loading) "Checking…" else "Check status", filled = false, enabled = !state.loading, modifier = Modifier.weight(1f)) { state.refresh(force = true) }
        }
        if (state.selection == null) {
            Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = JarvisSpace.Page, vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                BusinessSection.entries.forEach { tab -> TextAction(tab.label, filled = section == tab) { section = tab } }
            }
        }
        LazyColumn(
            Modifier.fillMaxSize(), contentPadding = PaddingValues(horizontal = JarvisSpace.Page, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (state.error.isNotBlank()) item { RevenueMessage(state.error) }
            if (state.notice.isNotBlank()) item { RevenueMessage(state.notice) }
            val selected = state.selection
            val exact = state.detail
            val snapshot = state.dashboard
            when {
                selected != null -> {
                    if (exact == null) item { RevenueMessage(if (state.loading) "Loading the exact ${selected.first.label.lowercase()}…" else "This exact record is not currently available from its original profile. Check status after reconnecting.") }
                    else item { RevenueEntityDetail(store, exact) }
                }
                snapshot == null -> item { RevenueMessage(if (state.loading) "Loading verified business state…" else "No business snapshot is available. Pair and connect the selected host, then check status.") }
                section == BusinessSection.OVERVIEW -> {
                    item { RevenueMetrics(snapshot) }
                    item { RevenueAlertSettings(store) }
                    item { RevenueStatusCard("Service and limits", JSONObject(snapshot.serviceJson)) }
                    item { RevenueStatusCard("Health", JSONObject(snapshot.healthJson)) }
                    item { RevenueStatusCard("Commercial review and external actions", JSONObject(snapshot.policyJson)) }
                    item { RevenueHeading("Pending business approvals") }
                    if (snapshot.approvals.isEmpty()) item { RevenueMessage("No pending business approval was reported.") }
                    items(snapshot.approvals, key = { "approval:${it.id}" }) { approval ->
                        SurfaceCard {
                            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                RevenueHeading("${approval.kind.replaceFirstChar { it.uppercase() }} · revision ${approval.revision}")
                                RevenueText(RevenuePresentation.modeLabel(approval.recordMode))
                                RevenueText("${approval.status} · expires ${approval.expiresAt}")
                                TextAction("Review exact approval", filled = true, enabled = state.verifiedCurrent && !store.decisionInFlight) { store.openRevenueApproval(approval.id) }
                            }
                        }
                    }
                    item { RevenueHeading("Deadlines") }
                    if (snapshot.deadlinesJson.isEmpty()) item { RevenueMessage("No active deadline was reported.") }
                    items(snapshot.deadlinesJson) { raw -> RevenueStatusCard("Deadline", JSONObject(raw)) }
                    if (snapshot.truncated) item { RevenueMessage("This is a bounded recent snapshot. Notifications retain exact record IDs; older records can still be opened from their notifications.") }
                    item { RevenueText("Host snapshot: ${snapshot.generatedAt}") }
                }
                else -> {
                    item {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            TextAction("Live records", filled = recordMode == "live", modifier = Modifier.weight(1f)) { recordMode = "live" }
                            TextAction("Test records", filled = recordMode == "test", modifier = Modifier.weight(1f)) { recordMode = "test" }
                        }
                    }
                    if (section == BusinessSection.HISTORY) {
                        val rows = snapshot.activityJson.filter { JSONObject(it).optString("record_mode") == recordMode }
                        if (rows.isEmpty()) item { RevenueMessage("No ${recordMode} business history was reported.") }
                        items(rows) { raw -> RevenueStatusCard("Business activity", JSONObject(raw)) }
                    } else {
                        val rows = snapshot.entities(requireNotNull(section.kind)).filter { it.recordMode == recordMode }
                        if (rows.isEmpty()) item { RevenueMessage("No ${recordMode} ${section.label.lowercase()} were reported. Records are created on the business workspace; this screen never invents activity.") }
                        items(rows, key = { it.id }) { entity -> RevenueEntityRow(entity) { state.select(entity.kind, entity.id) } }
                    }
                }
            }
        }
    }
}

@Composable
private fun RevenueMetrics(snapshot: RevenueDashboard) {
    val metrics = JSONObject(snapshot.metricsJson)
    SurfaceCard(raised = true) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RevenueHeading("Actual business · live records")
            RevenueText("Confirmed owner records only. Test and unverified entries are excluded. Revenue, transfers and bank credits are not counted twice.")
            RevenuePresentation.actualMetrics(metrics).forEach { RevenueFieldView(it.label, it.value) }
            RevenueHeading("Forecast · not earned")
            RevenueFieldView("Potential profit", RevenueContract.money(RevenueContract.integer(metrics, "forecast_profit_minor", Long.MIN_VALUE)))
            RevenueText("${RevenueContract.integer(metrics, "test_record_count")} test records are kept separately. No balance is assumed when source evidence is absent.")
        }
    }
}

@Composable
private fun RevenueAlertSettings(store: JarvisStore) {
    val context = LocalContext.current
    var permissionMessage by remember { mutableStateOf("") }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) store.revenue.setNotifications(true)
        else permissionMessage = "Notifications remain off. Allow notifications in Android settings to enable business alerts."
    }
    SurfaceCard {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            RevenueHeading("Business notifications")
            RevenueText("Optional alerts for new opportunities, job and delivery changes, and owner-verified payment records. Alerts contain no customer text or amount. Background checks follow Android scheduling, require the paired connection, and pause in local-only mode.")
            if (permissionMessage.isNotBlank()) RevenueText(permissionMessage)
            TextAction(if (store.revenue.notificationsEnabled) "Turn business alerts off" else "Enable business alerts", filled = false) {
                when {
                    store.revenue.notificationsEnabled -> store.revenue.setNotifications(false)
                    LinkAlerts.canPost(context) -> store.revenue.setNotifications(true)
                    Build.VERSION.SDK_INT >= 33 -> permission.launch(Manifest.permission.POST_NOTIFICATIONS)
                    else -> permissionMessage = "Allow notifications in Android settings first. Business alerts remain off."
                }
            }
        }
    }
}

@Composable
private fun RevenueEntityRow(entity: RevenueEntity, onClick: () -> Unit) {
    SurfaceCard(onClick = onClick) {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            RevenueHeading(entity.title)
            RevenueText(RevenuePresentation.modeLabel(entity.recordMode))
            RevenueText("${entity.kind.label} · ${entity.status.replace('_', ' ')}")
            val raw = entity.fields()
            val amount = (raw.opt("amount_minor") ?: raw.opt("budget_minor")) as? Number
            if (amount != null) RevenueText(RevenueContract.money(amount.toLong()))
            if (entity.text("deadline_at").isNotBlank()) RevenueText("Due ${entity.text("deadline_at")}")
            RevenueText("Open exact details")
        }
    }
}

@Composable
private fun RevenueEntityDetail(store: JarvisStore, entity: RevenueEntity) {
    var confirmCancel by remember(entity.id) { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        SurfaceCard {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                RevenueHeading(entity.title)
                RevenueText(RevenuePresentation.modeLabel(entity.recordMode))
                if (entity.kind == RevenueKind.PAYMENT) RevenueText("${if (entity.status == "confirmed") "Owner-verified" else "Unverified"} financial record. This is evidence entered by the owner, not an independently fetched provider balance or a transfer instruction.")
                RevenuePresentation.fields(entity.fields()).forEach { RevenueFieldView(it.label, it.value) }
            }
        }
        if (entity.kind in setOf(RevenueKind.PROPOSAL, RevenueKind.DELIVERY)) {
            RevenueText("The exact Supervisor review verifies the complete immutable payload before enabling approval. Approval records authorization; it does not submit, deliver or transfer money.")
            val approvalId = entity.text("approval_id")
            if (approvalId.matches(Regex("[0-9a-f]{32}"))) TextAction("Review exact approval", filled = true, enabled = store.revenue.verifiedCurrent && !store.decisionInFlight) { store.openRevenueApproval(approvalId) }
            if (RevenuePresentation.canRequestChanges(entity)) RevenueChangesForm(
                key = "${entity.id}:${entity.revision}:${entity.payloadDigest}", enabled = store.revenue.verifiedCurrent && !store.revenue.mutating && !store.decisionInFlight,
            ) { reason -> store.revenue.requestChanges(entity, reason) }
        }
        if (RevenuePresentation.canCancel(entity)) {
            if (confirmCancel) {
                RevenueMessage("Request cancellation of this job's bound Supervisor task? The host must confirm termination and cleanup; unconfirmed cleanup stays visible.")
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    TextAction("Request cancellation", filled = true, enabled = store.revenue.verifiedCurrent && !store.revenue.mutating, modifier = Modifier.weight(1f)) { store.revenue.cancelJob(entity); confirmCancel = false }
                    TextAction("Keep job", filled = false, modifier = Modifier.weight(1f)) { confirmCancel = false }
                }
            } else TextAction("Cancel this job", filled = false, enabled = store.revenue.verifiedCurrent && !store.revenue.mutating) { confirmCancel = true }
        }
    }
}

/** Shared by the notification/detail and popup review surfaces; no redacted fallback authorizes business work. */
@Composable
fun RevenueApprovalCard(store: JarvisStore, review: ApprovalReview) {
    if (review.operation !in RevenueContract.operations) return
    val details = store.revenueReviewForApproval(review)
    SurfaceCard {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RevenueHeading("Exact business ${review.operation.substringAfter(':')} review")
            if (details == null) {
                RevenueMessage("The complete business payload could not be verified against this Supervisor request. No business decision is enabled. Refresh the original profile.")
            } else {
                RevenueVerifiedFields(details)
                RevenueText("Approval authorizes this immutable revision only. It does not submit a proposal, deliver files, accept a contract, charge a fee or move money. Changed recipient, scope, price, files or text require a new review.")
                RevenueChangesForm("${details.approvalId}:${details.operationDigest}", store.isApprovalActionable(review) && !store.decisionInFlight && !store.revenue.mutating) {
                    store.requestRevenueChanges(review, it)
                }
            }
            if (store.revenue.notice.isNotBlank()) RevenueText(store.revenue.notice)
            if (store.revenue.error.isNotBlank()) RevenueMessage(store.revenue.error)
        }
    }
}

@Composable
private fun RevenueVerifiedFields(details: RevenueApprovalDetails) {
    RevenueText(RevenuePresentation.modeLabel(details.recordMode))
    RevenueFieldView("Record / revision", "${details.entityId} / ${details.revision}")
    RevenuePresentation.fields(details.review()).forEach { RevenueFieldView(it.label, it.value) }
    RevenueFieldView("Review payload SHA-256", details.payloadDigest)
    RevenueFieldView("Supervisor operation digest", details.operationDigest)
    RevenueFieldView("Approval / task", "${details.approvalId}\n${details.taskId}")
}

@Composable
private fun RevenueChangesForm(key: String, enabled: Boolean, onSubmit: (String) -> Unit) {
    var expanded by remember(key) { mutableStateOf(false) }
    var reason by remember(key) { mutableStateOf("") }
    if (!expanded) TextAction("Request changes", filled = false, enabled = enabled) { expanded = true }
    else Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        RevenueText("Describe the required change (up to 1,000 characters). This invalidates the existing approval for this exact revision.")
        BasicTextField(
            value = reason, onValueChange = { reason = it.take(RevenueContract.MAX_CHANGE_REASON) },
            modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(JarvisColor.Background).padding(12.dp).semantics { contentDescription = "Requested business changes" },
            textStyle = JarvisType.Body.copy(color = JarvisColor.Text), cursorBrush = SolidColor(JarvisColor.Sage),
            minLines = 3, maxLines = 8,
            decorationBox = { inner -> Box { if (reason.isEmpty()) RevenueText("Scope, pricing, message or delivery changes…"); inner() } },
        )
        TextAction("Send change request", filled = true, enabled = enabled && reason.isNotBlank()) { onSubmit(reason) }
        TextAction("Close changes", filled = false) { expanded = false }
    }
}

@Composable private fun RevenueStatusCard(title: String, fields: JSONObject) {
    SurfaceCard { Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        RevenueHeading(title)
        RevenuePresentation.fields(fields).forEach { RevenueFieldView(it.label, it.value) }
    } }
}
@Composable private fun RevenueMessage(text: String) { SurfaceCard { RevenueText(text) } }
@Composable private fun RevenueHeading(text: String) { BasicText(text, style = JarvisType.Section.copy(color = JarvisColor.Text)) }
@Composable private fun RevenueText(text: String) { BasicText(text, style = JarvisType.Caption.copy(color = JarvisColor.TextMuted)) }
@Composable private fun RevenueFieldView(label: String, value: String) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        BasicText(label, style = JarvisType.Label.copy(color = JarvisColor.TextMuted))
        SelectionContainer { BasicText(value, style = JarvisType.Body.copy(color = JarvisColor.Text)) }
    }
}
