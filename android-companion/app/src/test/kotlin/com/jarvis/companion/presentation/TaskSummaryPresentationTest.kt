package com.jarvis.companion.presentation

import com.jarvis.companion.model.JarvisTask
import org.junit.Assert.assertEquals
import org.junit.Test

class TaskSummaryPresentationTest {
    @Test
    fun supervisorActivityUsesHumanSummaryInsteadOfInternalEventName() {
        val summary = "Safari searched YouTube and verified 2 video results."
        val task = JarvisTask(
            id = "a".repeat(32),
            title = "Safari research",
            state = "COMPLETED",
            lastEvent = "mac.desktop.safari_search_completed",
            summary = summary,
        )

        val record = supervisorTaskSnapshotRecords(listOf(task), emptySet()).single()

        assertEquals(summary, record["summary"])
    }

    @Test
    fun legacyTaskWithoutSummaryFallsBackToCurrentStep() {
        val task = JarvisTask(
            id = "b".repeat(32),
            title = "Finder check",
            state = "RUNNING",
            currentStep = "Inspecting the authorized test folder",
        )

        val record = supervisorTaskSnapshotRecords(listOf(task), emptySet()).single()

        assertEquals("Inspecting the authorized test folder", record["summary"])
    }
}
