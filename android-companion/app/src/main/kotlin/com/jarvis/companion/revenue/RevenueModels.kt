package com.jarvis.companion.revenue

import com.jarvis.companion.model.Approval
import com.jarvis.link.ApprovalReview
import java.math.BigDecimal
import java.security.MessageDigest
import java.time.OffsetDateTime
import org.json.JSONArray
import org.json.JSONObject

enum class RevenueKind(val resource: String, val label: String) {
    CUSTOMER("customers", "Customer"), OPPORTUNITY("opportunities", "Opportunity"),
    PROPOSAL("proposals", "Proposal"), JOB("jobs", "Job"), DELIVERY("deliveries", "Delivery"),
    PAYMENT("ledger", "Financial record"),
}

/** Immutable JSON storage: callers receive a new object, never the object used to verify a review. */
data class RevenueEntity(
    val kind: RevenueKind, val id: String, val recordMode: String, val status: String,
    val title: String, val revision: Long?, val payloadDigest: String?, val fieldsJson: String,
) {
    fun fields(): JSONObject = JSONObject(fieldsJson)
    fun text(key: String): String = fields().opt(key) as? String ?: ""
}

data class RevenueDashboard(
    val requesterDeviceId: String, val generatedAt: String, val metricsJson: String,
    val serviceJson: String, val policyJson: String, val healthJson: String,
    val entities: List<RevenueEntity>, val approvals: List<RevenueApprovalRef>,
    val activityJson: List<String>, val deadlinesJson: List<String>, val truncated: Boolean,
) {
    fun entities(kind: RevenueKind): List<RevenueEntity> = entities.filter { it.kind == kind }
}

data class RevenueApprovalRef(
    val id: String, val taskId: String, val operationDigest: String, val kind: String,
    val entityId: String, val revision: Long, val recordMode: String, val status: String, val expiresAt: String,
)

data class RevenueApprovalDetails(
    val kind: String, val entityId: String, val revision: Long, val recordMode: String,
    val payloadDigest: String, val approvalId: String, val taskId: String,
    val operationDigest: String, val reviewJson: String,
) {
    fun review(): JSONObject = JSONObject(reviewJson)
    val entityKind: RevenueKind get() = if (kind == "proposal") RevenueKind.PROPOSAL else RevenueKind.DELIVERY
}

object RevenueContract {
    const val MAX_CHANGE_REASON = 1000
    private val idPattern = Regex("[0-9a-f]{32}")
    private val digestPattern = Regex("[0-9a-f]{64}")
    val operations = setOf("revenue:proposal", "revenue:delivery")

    fun id(value: String): String = value.also { require(idPattern.matches(it)) { "Invalid business record ID." } }
    fun digest(value: String): String = value.also { require(digestPattern.matches(it)) { "Invalid business digest." } }
    fun mode(value: String): String = value.also { require(it in setOf("live", "test")) { "Business record mode was not stated." } }
    fun changeReason(value: String): String = value.also {
        require(it.isNotBlank() && it.length <= MAX_CHANGE_REASON) { "Describe the requested changes (up to 1,000 characters)." }
    }
    fun string(item: JSONObject, key: String, limit: Int = 64_000): String =
        (item.opt(key) as? String)?.also { require(it.isNotBlank() && it.length <= limit) { "Invalid business field: $key" } }
            ?: error("Missing business field: $key")
    fun integer(item: JSONObject, key: String, minimum: Long = 0): Long {
        val value = item.opt(key)
        require(value is Int || value is Long) { "Business field $key must be an integer." }
        return (value as Number).toLong().also { require(it >= minimum) { "Invalid business field: $key" } }
    }
    private fun objectList(item: JSONObject, key: String): List<JSONObject> {
        val values = item.optJSONArray(key) ?: error("Missing business list: $key")
        require(values.length() <= 500) { "Business list is too large." }
        return (0 until values.length()).map { values.opt(it) as? JSONObject ?: error("Invalid business record.") }
    }
    private fun objectField(item: JSONObject, key: String): JSONObject = item.optJSONObject(key) ?: error("Missing business object: $key")

    fun dashboard(item: JSONObject, expectedDevice: String): RevenueDashboard {
        require(integer(item, "schema_version", 1) == 1L) { "Unsupported Revenue Mode schema." }
        require(id(string(item, "requester_device_id")) == id(expectedDevice)) { "Business response belongs to a different device." }
        val metrics = objectField(item, "metrics")
        require(string(metrics, "currency") == "INR") { "Unsupported business currency." }
        listOf("weekly_target_minor", "weekly_expenses_minor", "monthly_expenses_minor", "pending_payment_minor", "confirmed_bank_credits_minor", "test_record_count").forEach { integer(metrics, it) }
        // Net revenue subtracts refunds; a refund can occur in a later period than its payment.
        listOf("weekly_revenue_minor", "monthly_revenue_minor", "weekly_profit_minor", "monthly_profit_minor", "forecast_profit_minor").forEach { integer(metrics, it, Long.MIN_VALUE) }
        require(metrics.has("available_funds_minor")) { "Available funds were not reported." }
        if (!metrics.isNull("available_funds_minor")) integer(metrics, "available_funds_minor", Long.MIN_VALUE)
        val entities = RevenueKind.entries.flatMap { kind ->
            objectList(item, if (kind == RevenueKind.DELIVERY) "deliverables" else kind.resource).map { entity(kind, it) }
        }
        require(entities.map { it.kind to it.id }.distinct().size == entities.size) { "Duplicate business records." }
        return RevenueDashboard(
            expectedDevice, string(item, "generated_at", 100), metrics.toString(),
            objectField(item, "service").toString(), objectField(item, "policy").toString(), objectField(item, "health").toString(),
            entities, objectList(item, "approvals").map(::approvalRef),
            objectList(item, "activity").map { mode(string(it, "record_mode")); it.toString() },
            objectList(item, "deadlines").map { mode(string(it, "record_mode")); it.toString() },
            (item.opt("truncated") as? Boolean) ?: error("Business truncation status was not reported."),
        )
    }

    fun entity(kind: RevenueKind, item: JSONObject, expectedId: String? = null): RevenueEntity {
        val recordId = id(string(item, "id"))
        require(expectedId == null || recordId == id(expectedId)) { "The requested business record did not match." }
        val mode = mode(string(item, "record_mode"))
        OffsetDateTime.parse(string(item, "created_at", 100))
        OffsetDateTime.parse(string(item, "updated_at", 100))
        val revision = if (kind in setOf(RevenueKind.PROPOSAL, RevenueKind.DELIVERY)) integer(item, "revision", 1) else null
        val payloadDigest = if (revision != null) digest(string(item, "payload_digest")) else null
        if (item.has("currency")) require(string(item, "currency") == "INR") { "Unsupported business currency." }
        listOf("amount_minor", "budget_minor", "estimated_expenses_minor", "expense_budget_minor", "application_cost_minor").filter(item::has).forEach { integer(item, it) }
        val status = if (kind == RevenueKind.CUSTOMER && !item.has("status")) "recorded" else string(item, "status", 100)
        val title = sequenceOf("title", "name", "job_reference", "kind").mapNotNull { item.opt(it) as? String }.firstOrNull { it.isNotBlank() }
            ?: "${kind.label} ${recordId.take(8)}"
        return RevenueEntity(kind, recordId, mode, status, title, revision, payloadDigest, item.toString())
    }

    fun approvalRef(item: JSONObject): RevenueApprovalRef = RevenueApprovalRef(
        id(string(item, "id")), id(string(item, "task_id")), digest(string(item, "operation_digest")),
        string(item, "kind").also { require(it in setOf("proposal", "delivery")) },
        id(string(item, "entity_id")), integer(item, "revision", 1), mode(string(item, "record_mode")),
        string(item, "status", 100), string(item, "expires_at", 100),
    )

    /** Verify the full unredacted payload and the existing Supervisor digest; summaries cannot authorize business work. */
    fun approval(item: JSONObject?, approval: Approval): RevenueApprovalDetails? {
        if (approval.operation !in operations) return null
        require(item != null) { "The complete business review is unavailable." }
        val kind = string(item, "kind").also { require("revenue:$it" == approval.operation) }
        val entityId = id(string(item, "entity_id"))
        val revision = integer(item, "revision", 1)
        val recordMode = mode(string(item, "record_mode"))
        val payloadDigest = digest(string(item, "payload_digest"))
        require(id(string(item, "approval_id")) == approval.id && id(string(item, "task_id")) == approval.taskId) { "Business approval identity changed." }
        require(digest(string(item, "operation_digest")) == approval.operationDigest) { "Business operation digest changed." }
        val review = objectField(item, "review")
        if (review.has("record_mode")) require(string(review, "record_mode") == recordMode) { "Business record modes disagree." }
        require(string(review, "recipient", 2048) == approval.targetResource) { "Business recipient changed." }
        string(review, "scope"); string(review, "outgoing_message")
        validateStrings(review, if (kind == "proposal") "deliverables" else "limitations", requireNonempty = kind == "proposal")
        val attachments = objectList(review, "attachments")
        attachments.forEach { string(it, "filename", 512); digest(string(it, "sha256")) }
        if (kind == "proposal") {
            require(string(review, "currency") == "INR")
            listOf("amount_minor", "application_cost_minor", "estimated_expenses_minor", "expense_budget_minor").forEach { integer(review, it) }
            require(integer(review, "amount_minor") > 0)
            integer(review, "expected_test_count", 1)
            OffsetDateTime.parse(string(review, "deadline_at", 100))
            string(review, "job_reference", 2048)
            listOf("assumptions", "exclusions", "acceptance_criteria").forEach { validateStrings(review, it, requireNonempty = it == "acceptance_criteria") }
            objectList(review, "milestones").forEach { string(it, "name", 2048); integer(it, "amount_minor") }
        } else {
            digest(string(review, "candidate_digest")); string(review, "input_revision", 256)
            objectField(review, "verification")
        }
        val canonicalReview = canonical(review)
        require(sha256(canonicalReview) == payloadDigest) { "Business payload digest did not match the complete review." }
        if (item.has("canonical_review_json")) require(string(item, "canonical_review_json", 512_000) == canonicalReview)
        val metadata = JSONObject().put("kind", kind).put("entity_id", entityId).put("revision", revision)
            .put("record_mode", recordMode).put("payload_digest", payloadDigest)
        val args = JSONObject().put("revenue", metadata).put("review", review)
        val operation = JSONObject().put("operation", approval.operation).put("target", approval.targetResource).put("arguments", args)
        require(sha256(canonical(operation)) == approval.operationDigest) { "Business review is not bound to the Supervisor operation." }
        return RevenueApprovalDetails(kind, entityId, revision, recordMode, payloadDigest, approval.id, approval.taskId, approval.operationDigest, review.toString())
    }

    private fun validateStrings(item: JSONObject, key: String, requireNonempty: Boolean = false) {
        val values = item.optJSONArray(key) ?: error("Missing complete business field: $key")
        require(values.length() <= 200 && (!requireNonempty || values.length() > 0))
        (0 until values.length()).forEach { require(values.opt(it) is String && values.getString(it).isNotBlank() && values.getString(it).length <= 64_000) }
    }

    fun displayedReviewMatches(displayed: ApprovalReview, current: ApprovalReview): Boolean =
        displayed.approvalId == current.approvalId && displayed.taskId == current.taskId &&
            displayed.operation == current.operation && displayed.target == current.target &&
            displayed.canonicalArgumentsDigest == current.canonicalArgumentsDigest && displayed.expiresAtUnixMs == current.expiresAtUnixMs

    fun supervisorReviewMatches(approval: Approval, review: ApprovalReview): Boolean =
        approval.id == review.approvalId && approval.taskId == review.taskId && approval.operation == review.operation &&
            approval.targetResource == review.target && approval.operationDigest == review.canonicalArgumentsDigest &&
            runCatching { OffsetDateTime.parse(approval.expiresAt).toInstant().toEpochMilli() == review.expiresAtUnixMs }.getOrDefault(false)

    /** Python's sorted-key, compact, ensure_ascii=False JSON for the contract's integer-only values. */
    fun canonical(value: Any?, depth: Int = 0): String {
        require(depth <= 16) { "Business payload is too deeply nested." }
        return when (value) {
            null, JSONObject.NULL -> "null"
            is String -> quote(value)
            is Boolean, is Int, is Long -> value.toString()
            is JSONArray -> {
                require(value.length() <= 1000)
                (0 until value.length()).joinToString(",", "[", "]") { canonical(value.opt(it), depth + 1) }
            }
            is JSONObject -> {
                val keys = value.keys().asSequence().toList()
                require(keys.size <= 1000)
                keys.sortedWith { a, b -> compareCodePoints(a, b) }.joinToString(",", "{", "}") { quote(it) + ":" + canonical(value.opt(it), depth + 1) }
            }
            else -> error("Business review contains an unsupported numeric or JSON value.")
        }.also { require(it.toByteArray(Charsets.UTF_8).size <= 512_000) { "Business review is too large." } }
    }

    private fun compareCodePoints(a: String, b: String): Int {
        val left = a.codePoints().toArray(); val right = b.codePoints().toArray()
        for (i in 0 until minOf(left.size, right.size)) if (left[i] != right[i]) return left[i].compareTo(right[i])
        return left.size.compareTo(right.size)
    }
    private fun quote(value: String): String = buildString {
        append('"')
        value.forEachIndexed { index, char ->
            require(!char.isHighSurrogate() || (index + 1 < value.length && value[index + 1].isLowSurrogate())) { "Invalid business Unicode." }
            require(!char.isLowSurrogate() || (index > 0 && value[index - 1].isHighSurrogate())) { "Invalid business Unicode." }
            when (char) {
                '"' -> append("\\\""); '\\' -> append("\\\\"); '\b' -> append("\\b"); '\u000C' -> append("\\f")
                '\n' -> append("\\n"); '\r' -> append("\\r"); '\t' -> append("\\t")
                else -> if (char.code < 0x20) append("\\u%04x".format(char.code)) else append(char)
            }
        }
        append('"')
    }
    fun sha256(value: String): String = MessageDigest.getInstance("SHA-256").digest(value.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
    fun money(minor: Long): String = "₹" + BigDecimal.valueOf(minor, 2).toPlainString()
}
