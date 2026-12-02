package com.jarvis.companion.presentation

internal enum class HistoryAvailability {
    LOADING, RECONNECTING, READY, OFFLINE, AUTHENTICATION_REQUIRED, SERVER_ERROR, UNPAIRED;

    fun message(hasSavedEntries: Boolean): String? = when (this) {
        LOADING -> "Checking the Mac for history…"
        RECONNECTING -> if (hasSavedEntries) "Reconnecting. Showing saved history." else "Reconnecting to the Mac…"
        READY -> null
        OFFLINE -> if (hasSavedEntries) "Mac temporarily offline. Showing saved history." else "Mac temporarily offline. History is unavailable."
        AUTHENTICATION_REQUIRED -> "The Mac could not authenticate this pairing. Check the selected Mac in Devices."
        SERVER_ERROR -> if (hasSavedEntries) "The Mac could not load history. Showing saved history." else "The Mac could not load history. Try again."
        UNPAIRED -> "Pair this phone with a Mac to see its history."
    }
}

internal fun historyFailure(statusCode: Int?, transportUnavailable: Boolean): HistoryAvailability = when {
    statusCode == 401 || statusCode == 403 -> HistoryAvailability.AUTHENTICATION_REQUIRED
    transportUnavailable -> HistoryAvailability.OFFLINE
    else -> HistoryAvailability.SERVER_ERROR
}
