package com.jarvis.companion.model

data class GoalSnapshot(
    val goalId: String,
    val title: String,
    val summary: String,
    val status: String,
    val deadlineAt: String,
    val nextWakeAt: String?,
    val checkpointVersion: Int,
    val stepIndex: Int,
    val attemptsUsed: Int,
    val attemptsRemaining: Int,
    val createdAt: String,
    val updatedAt: String,
    val lastErrorCode: String? = null,
    val taskId: String? = null,
    val resultText: String? = null,
    val resultSummary: String? = null,
    val artifacts: List<TaskArtifact> = emptyList(),
)

data class GoalProgressEvent(
    val sequence: Long,
    val goalId: String,
    val type: String,
    val createdAt: String,
    val summary: String,
    val checkpointVersion: Int,
    val progress: Int?,
    val evidence: Map<String, String> = emptyMap(),
)

data class GoalActionDetails(
    val goalId: String,
    val goalTitle: String,
    val stepKey: String,
    val providerId: String,
    val providerName: String,
    val operation: String,
    val actionDigest: String,
    val actionSummary: String,
    val expiresAt: String,
)

data class BookingCharge(
    val label: String,
    val amountMinor: Long?,
)

data class BookingApprovalDetails(
    val title: String?,
    val venue: String?,
    val location: String?,
    val date: String?,
    val showtime: String?,
    val seats: List<String>,
    val ticketCount: Int?,
    val currency: String?,
    val charges: List<BookingCharge>,
    val totalMinor: Long?,
    val conditions: List<String>,
    val source: String?,
    val quoteComplete: Boolean?,
    val expiresAt: String?,
)
