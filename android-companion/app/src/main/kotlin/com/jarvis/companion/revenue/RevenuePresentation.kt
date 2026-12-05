package com.jarvis.companion.revenue

import org.json.JSONArray
import org.json.JSONObject

data class RevenueField(val label: String, val value: String)

/** Every bound review key is presented. Unknown additions remain visible instead of being silently dropped. */
object RevenuePresentation {
    private val ordered = listOf(
        "recipient", "job_reference", "scope", "deliverables", "amount_minor", "currency", "deadline_at",
        "milestones", "application_cost_minor", "estimated_expenses_minor", "expense_budget_minor",
        "assumptions", "exclusions", "acceptance_criteria", "expected_test_count", "outgoing_message",
        "attachments", "limitations", "input_revision", "candidate_digest", "verification",
    )
    private val labels = mapOf(
        "amount_minor" to "Agreed price / amount", "budget_minor" to "Customer budget",
        "application_cost_minor" to "Application cost", "estimated_expenses_minor" to "Estimated expenses",
        "expense_budget_minor" to "Maximum authorized expenses", "deadline_at" to "Deadline (with time zone)",
        "outgoing_message" to "Exact outgoing message", "candidate_digest" to "Verified candidate SHA-256",
        "payload_digest" to "Review payload SHA-256", "evidence_sha256" to "Evidence SHA-256",
        "verification" to "Independent verification receipt", "record_mode" to "Record mode",
    )
    fun label(key: String): String = labels[key] ?: key.replace('_', ' ').replaceFirstChar { it.uppercase() }
    fun modeLabel(mode: String): String = if (RevenueContract.mode(mode) == "test") "TEST · excluded from actual earnings" else "LIVE · owner records"

    fun fields(item: JSONObject, excluded: Set<String> = emptySet()): List<RevenueField> {
        val keys = item.keys().asSequence().filterNot { it in excluded }.toList()
        return (ordered.filter { it in keys } + keys.filterNot { it in ordered }.sorted()).map { key ->
            RevenueField(label(key), value(key, item.opt(key)))
        }
    }

    private fun value(key: String, raw: Any?): String = when {
        raw == null || raw == JSONObject.NULL -> "Not reported"
        key.endsWith("_minor") && (raw is Int || raw is Long) -> RevenueContract.money((raw as Number).toLong())
        raw is String -> raw.ifEmpty { "(empty)" }
        raw is Boolean -> if (raw) "Yes" else "No"
        raw is JSONArray -> if (raw.length() == 0) "None" else (0 until raw.length()).joinToString("\n\n") {
            val entry = raw.opt(it)
            val text = if (entry is JSONObject) fields(entry).joinToString("\n") { field -> "${field.label}: ${field.value}" }
                else value("", entry)
            "${it + 1}. $text"
        }
        raw is JSONObject -> fields(raw).joinToString("\n") { "${it.label}: ${it.value}" }
        else -> raw.toString()
    }

    fun actualMetrics(metrics: JSONObject): List<RevenueField> = listOf(
        "weekly_target_minor" to "Weekly target (before tax)",
        "weekly_revenue_minor" to "This week · received revenue",
        "weekly_expenses_minor" to "This week · expenses",
        "weekly_profit_minor" to "This week · profit before tax",
        "monthly_revenue_minor" to "This month · received revenue",
        "monthly_expenses_minor" to "This month · expenses",
        "monthly_profit_minor" to "This month · profit before tax",
        "pending_payment_minor" to "Pending customer payment",
        "confirmed_bank_credits_minor" to "Recorded bank credits (not additional income)",
        "available_funds_minor" to "Latest owner-verified available funds",
    ).map { (key, label) -> RevenueField(label, value(key, metrics.opt(key))) }

    fun canRequestChanges(entity: RevenueEntity): Boolean = entity.kind in setOf(RevenueKind.PROPOSAL, RevenueKind.DELIVERY) &&
        entity.status in setOf("draft", "awaiting_approval", "approved", "rejected", "expired", "changes_requested")
    fun canCancel(entity: RevenueEntity): Boolean = entity.kind == RevenueKind.JOB &&
        entity.status !in setOf("cancelled", "delivered", "completed")
}
