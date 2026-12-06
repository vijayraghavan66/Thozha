package com.jarvis.companion.revenue

import com.jarvis.companion.link.NotificationPolicy
import com.jarvis.companion.link.NotificationTarget

data class RevenueAlert(val key: String, val targetKind: String, val id: String, val title: String, val message: String)
data class RevenueAlertBatch(val alerts: List<RevenueAlert>, val seen: Set<String>)

object RevenueNotificationPolicy {
    fun kind(target: NotificationTarget): RevenueKind? = if (target.scope.source != NotificationPolicy.SUPERVISOR || NotificationPolicy.decode(target.encode()) != target) null else when (target.kind) {
        "revenue:opportunity" -> RevenueKind.OPPORTUNITY
        "revenue:job" -> RevenueKind.JOB
        "revenue:delivery" -> RevenueKind.DELIVERY
        "revenue:payment" -> RevenueKind.PAYMENT
        else -> null
    }

    fun batch(snapshot: RevenueDashboard, seen: Set<String>, initialized: Boolean): RevenueAlertBatch {
        val candidates = snapshot.entities.sortedByDescending { record ->
            runCatching { java.time.OffsetDateTime.parse(record.text("updated_at")).toInstant().toEpochMilli() }.getOrDefault(0L)
        }.mapNotNull { record ->
            val kind = when (record.kind) {
                RevenueKind.OPPORTUNITY -> "revenue:opportunity"
                RevenueKind.JOB -> "revenue:job"
                RevenueKind.DELIVERY -> "revenue:delivery"
                RevenueKind.PAYMENT -> if (record.status == "confirmed" && record.text("kind") in setOf("customer_payment", "bank_credit")) "revenue:payment" else return@mapNotNull null
                else -> return@mapNotNull null
            }
            val title = when (record.kind) {
                RevenueKind.OPPORTUNITY -> "Business opportunity available"
                RevenueKind.JOB -> "Business job updated"
                RevenueKind.DELIVERY -> "Delivery review updated"
                else -> "Owner-verified financial record updated"
            }
            val version = if (record.kind == RevenueKind.OPPORTUNITY) record.text("created_at") else record.text("updated_at")
            val key = NotificationPolicy.digest("$kind:${record.id}:${record.recordMode}:$version:${record.status}")
            RevenueAlert(key, kind, record.id, if (record.recordMode == "test") "Test · $title" else title,
                "Open Revenue Mode on the original paired profile to review the exact record.")
        }.take(500)
        val retained = (seen.toList() + candidates.map { it.key }).distinct().takeLast(1000).toSet()
        return RevenueAlertBatch(if (initialized) candidates.filter { it.key !in seen }.take(8) else emptyList(), retained)
    }
}
