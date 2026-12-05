package com.jarvis.companion.revenue

/** A request in flight cannot relabel a stored result; its publishing profile stays immutable. */
class RevenueProfileValue<T>(val generation: Long, private val value: T) {
    fun visible(isCurrentGeneration: (Long) -> Boolean): T? = if (isCurrentGeneration(generation)) value else null
}
