package com.jarvis.companion.presentation

import com.jarvis.companion.model.ApiException

/** Keep platform/network implementation details out of the goal screen. */
fun goalFailureMessage(failure: Throwable): String {
    if (failure is ApiException) {
        if (failure.statusCode == 404) {
            return "Goals are unavailable on this Mac server version. Update the Mac server, then retry."
        }
        return failure.message ?: "The Mac could not confirm this goal action."
    }
    val networkFailure = generateSequence(failure as Throwable?) { it.cause }.any {
        it is java.io.IOException || it is java.net.SocketTimeoutException ||
            it is javax.net.ssl.SSLException
    }
    return if (networkFailure) {
        "The paired Mac is temporarily unreachable. Your saved goals remain on the Mac; retry when the connection returns."
    } else {
        "The Mac could not confirm this goal action. Your saved goals remain unchanged."
    }
}
