package com.jarvis.companion.data

import com.jarvis.companion.model.GoalSnapshot
import com.jarvis.companion.model.JarvisTask
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class CompanionHistoryTest {
    @Test
    fun taskCachePreservesLatestStateAndBoundsData() {
        val task = JarvisTask("a".repeat(32), "Inspect the fixture", "NEEDS_REVIEW", summary = "Some evidence is missing.")
        val entries = listOf(task, task.copy(state = "COMPLETED"), task.copy(id = "invalid")) +
            (1..60).map { task.copy(id = it.toString(16).padStart(32, '0'), summary = "x".repeat(2000)) }

        val saved = decodeTaskHistory(encodeTaskHistory(entries))

        assertEquals(50, saved.size)
        assertEquals(task, saved.first())
        assertEquals(500, saved.last().summary.length)
    }

    @Test
    fun taskSnapshotKeepsSuccessfulFetchTimeAndReadsLegacyCache() {
        val task = JarvisTask("d".repeat(32), "Saved task", "COMPLETED")
        val snapshot = decodeTaskHistorySnapshot(encodeTaskHistorySnapshot(listOf(task), 1234L))
        assertEquals(listOf(task), snapshot.tasks)
        assertEquals(1234L, snapshot.savedAtMs)

        val legacy = decodeTaskHistorySnapshot(encodeTaskHistory(listOf(task)))
        assertEquals(listOf(task), legacy.tasks)
        assertEquals(0L, legacy.savedAtMs)
    }

    @Test
    fun goalCacheRestoresSummaryWithoutEventHistoryOrArtifactAuthorization() {
        val goal = GoalSnapshot(
            goalId = "b".repeat(32), title = "Browser research", summary = "Report saved", status = "COMPLETED",
            deadlineAt = "2026-12-03T10:00:00Z", nextWakeAt = null, checkpointVersion = 2, stepIndex = 3,
            attemptsUsed = 1, attemptsRemaining = 4, createdAt = "2026-12-02T10:00:00Z",
            updatedAt = "2026-12-02T10:01:00Z", taskId = "c".repeat(32),
            resultText = "Long result body", resultSummary = "Verified summary",
        )
        val payload = encodeGoalHistory(listOf(goal))
        val restored = GoalApiParser.parseGoalList(JSONObject(payload)).single()

        assertEquals(goal.goalId, restored.goalId)
        assertEquals(goal.taskId, restored.taskId)
        assertEquals(goal.status, restored.status)
        assertEquals(goal.resultSummary, restored.resultSummary)
        assertNull(restored.resultText)
        assertFalse(payload.contains("artifacts"))
        assertFalse(payload.contains("approval_id"))
    }

    @Test
    fun savedDebugUsbPortWinsOverConventionalAlternateOnlyWhenReachable() {
        val saved = "http://127.0.0.1:18557"
        assertEquals(saved, selectCompanionApiBaseUrl(saved, true, false, true, true, true, true))
        assertEquals(USB_REVERSE_API_BASE_URL, selectCompanionApiBaseUrl(saved, true, false, true, true, true, false))
        assertEquals(saved, selectCompanionApiBaseUrl(saved, false, false, true, true, true, true))
        assertEquals(saved, selectCompanionApiBaseUrl(saved, true, false, true, false, true, true))
    }
}
