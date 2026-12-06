package com.jarvis.link

/** Preserve actual terminal outcomes in the registry and notification history. */
object TaskLifecycleState {
    val terminal = setOf("COMPLETED", "FAILED", "REJECTED", "EXPIRED", "INDETERMINATE", "CANCELLED", "NEEDS_REVIEW")
    fun normalize(value: String): String = when (val state = value.trim().uppercase()) {
        "CREATED", "WAITING_APPROVAL", "COMPLETED", "FAILED", "REJECTED", "EXPIRED",
        "INDETERMINATE", "CANCELLED", "NEEDS_REVIEW" -> state
        "QUEUED", "SENT", "DELIVERED_WAITING_SUPERVISOR", "UNCONFIRMED" -> "QUEUED"
        "WAITING_CONNECTION", "PAUSED" -> "WAITING_CONNECTION"
        "RUNNING", "PLANNING", "VERIFYING" -> "RUNNING"
        else -> "UNKNOWN"
    }
}
