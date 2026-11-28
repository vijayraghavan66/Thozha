package com.jarvis.companion.presentation

import com.jarvis.companion.model.BookingApprovalDetails
import com.jarvis.companion.model.GoalActionDetails
import java.security.MessageDigest

data class BookingApprovalField(val label: String, val value: String)

object GoalApprovalPresentation {
    fun isFinalBooking(action: GoalActionDetails?, fallbackOperation: String = ""): Boolean {
        val text = "${action?.providerId.orEmpty()} ${action?.operation.orEmpty()} $fallbackOperation".lowercase()
        return listOf("book", "purchase", "checkout", "confirm_booking", "ticket_purchase", "hold", "reserve", "set_seat").any(text::contains)
    }

    /** Fail closed when a final provider booking lacks its real seat IDs or complete quote. */
    fun canApprove(
        action: GoalActionDetails?,
        booking: BookingApprovalDetails?,
        expiresAtUnixMs: Long,
        nowUnixMs: Long,
        operation: String = "",
    ): Boolean {
        if (expiresAtUnixMs <= nowUnixMs) return false
        if (!isFinalBooking(action, operation)) return true
        val details = booking ?: return false
        val itemizedTotal = runCatching {
            details.charges.map { it.amountMinor ?: return false }
                .fold(0L, Math::addExact)
        }.getOrNull()
        return details.quoteComplete == true &&
            !details.title.isNullOrBlank() &&
            !details.venue.isNullOrBlank() &&
            !details.date.isNullOrBlank() &&
            !details.showtime.isNullOrBlank() &&
            !details.source.isNullOrBlank() &&
            !details.expiresAt.isNullOrBlank() &&
            details.seats.isNotEmpty() &&
            details.seats.all(String::isNotBlank) &&
            details.ticketCount == details.seats.size &&
            !details.currency.isNullOrBlank() &&
            details.totalMinor != null &&
            details.charges.isNotEmpty() &&
            details.charges.all { it.amountMinor != null } &&
            itemizedTotal == details.totalMinor
    }

    fun fields(details: BookingApprovalDetails): List<BookingApprovalField> = listOf(
        BookingApprovalField("Title", details.title ?: "Not provided"),
        BookingApprovalField("Venue", details.venue ?: "Not provided"),
        BookingApprovalField("Location", details.location ?: "Not provided"),
        BookingApprovalField("Date", details.date ?: "Not provided"),
        BookingApprovalField("Showtime", details.showtime ?: "Not provided"),
        BookingApprovalField("Seats", details.seats.takeIf { it.isNotEmpty() }?.joinToString(", ") ?: "Not provided"),
        BookingApprovalField("Ticket count", details.ticketCount?.toString() ?: "Not provided"),
        BookingApprovalField(
            "Total",
            if (details.totalMinor != null && !details.currency.isNullOrBlank()) {
                "${details.currency} ${formatMinor(details.totalMinor)}"
            } else "Not provided",
        ),
        BookingApprovalField("Source", details.source ?: "Not provided"),
        BookingApprovalField(
            "Quote completeness",
            if (details.quoteComplete == true) "Complete" else "Incomplete; final booking approval is disabled.",
        ),
    )

    fun formatMinor(minor: Long): String = "%d.%02d".format(minor / 100, minor % 100)
}

object GoalSubmissionPolicy {
    /** Stable across retries and process death without persisting the user's objective in a new store. */
    fun idempotencyKey(title: String, objective: String, deadlineAt: String): String {
        val canonical = "thozha-goal-v1\u0000${title.trim()}\u0000${objective.trim()}\u0000${deadlineAt.trim()}"
        val bytes = MessageDigest.getInstance("SHA-256").digest(canonical.toByteArray(Charsets.UTF_8))
        return bytes.joinToString("") { "%02x".format(it) }
    }

    fun resumeEventId(goalId: String, checkpointVersion: Int, status: String): String {
        val canonical = "thozha-goal-resume-v1\u0000$goalId\u0000$checkpointVersion\u0000${status.uppercase()}"
        val bytes = MessageDigest.getInstance("SHA-256").digest(canonical.toByteArray(Charsets.UTF_8))
        return "resume-" + bytes.joinToString("") { "%02x".format(it) }
    }
}
