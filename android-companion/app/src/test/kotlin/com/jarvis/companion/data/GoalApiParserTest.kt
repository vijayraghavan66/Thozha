package com.jarvis.companion.data

import com.jarvis.companion.model.ApiException
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class GoalApiParserTest {
    private val id = "a".repeat(32)

    @Test
    fun parsesOwnerSafeGoalSnapshotWithoutExposingCheckpoint() {
        val goal = GoalApiParser.parseGoalResponse(JSONObject().put("goal", JSONObject()
            .put("goal_id", id).put("title", "Track a show").put("summary", "Found 3 theatres")
            .put("status", "active").put("deadline_at", "2026-12-01T00:00:00Z")
            .put("next_wake_at", JSONObject.NULL).put("checkpoint_version", 4)
            .put("step_index", 2).put("attempts_used", 3).put("attempts_remaining", 5)
            .put("created_at", "2026-11-28T00:00:00Z").put("updated_at", "2026-11-28T01:00:00Z")
            .put("checkpoint", JSONObject().put("secret", "should not be read"))))
        assertEquals(id, goal.goalId)
        assertEquals("ACTIVE", goal.status)
        assertEquals(4, goal.checkpointVersion)
        assertNull(goal.nextWakeAt)
    }

    @Test
    fun rejectsMalformedGoalIdentityOrMissingDeadline() {
        assertThrows(ApiException::class.java) {
            GoalApiParser.parseGoalResponse(validGoal().put("goal_id", "wrong"))
        }
        assertThrows(ApiException::class.java) {
            GoalApiParser.parseGoalResponse(JSONObject().put("goal_id", id))
        }
    }

    @Test
    fun eventParserKeepsMonotonicSafeEvidenceAndDropsUnknownCredentialFields() {
        val event = JSONObject().put("seq", 7).put("goal_id", id).put("type", "goal.step_finished")
            .put("created_at", "2026-11-28T01:00:00Z").put("summary", "Checked show availability")
            .put("checkpoint_version", 3).put("progress", 40)
            .put("evidence", JSONObject().put("source", "District MCP").put("access_token", "never exposed"))
        val parsed = GoalApiParser.parseEventList(JSONObject().put("events", org.json.JSONArray().put(event))).single()
        assertEquals(7L, parsed.sequence)
        assertEquals(40, parsed.progress)
        assertEquals(mapOf("source" to "District MCP"), parsed.evidence)
    }

    @Test
    fun eventParserRejectsReplayInvalidSequenceAndMalformedProgress() {
        val badSequence = JSONObject().put("seq", -1).put("goal_id", id).put("type", "goal.woken")
        assertThrows(ApiException::class.java) {
            GoalApiParser.parseEventList(JSONObject().put("events", org.json.JSONArray().put(badSequence)))
        }
        val badProgress = JSONObject().put("seq", 2).put("goal_id", id).put("type", "goal.woken").put("progress", 101)
        assertThrows(ApiException::class.java) {
            GoalApiParser.parseEventList(JSONObject().put("events", org.json.JSONArray().put(badProgress)))
        }
    }

    @Test
    fun approvalParserPreservesMissingBookingValuesAndRejectsMalformedGoalBinding(): Unit {
        val malformedAction = JSONObject().put("goal_id", "not-a-goal").put("action_digest", "short")
        assertNull(GoalApiParser.parseGoalAction(malformedAction))
        val incomplete = GoalApiParser.parseBookingDetails(
            JSONObject().put("title", "Movie").put("venue", "EGA").put("quote_complete", false)
                .put("seats", org.json.JSONArray().put("F12")).put("charges", org.json.JSONArray()
                    .put(JSONObject().put("label", "Tickets"))),
        )!!
        assertEquals(false, incomplete.quoteComplete)
        assertNull(incomplete.totalMinor)
        assertNull(incomplete.currency)
        assertNull(incomplete.charges.single().amountMinor)
        assertEquals(listOf("F12"), incomplete.seats)
    }

    @Test
    fun resultAndArtifactsRequireValidatedChildTaskIdentity(): Unit {
        val digest = "b".repeat(64)
        val artifact = JSONObject().put("artifact_id", digest).put("file_name", "result.zip")
            .put("size_bytes", 2048).put("archive_sha256", digest).put("manifest_sha256", "c".repeat(64))
        val goal = validGoal().put("task_id", "d".repeat(32)).put("result_text", "Verified result")
            .put("artifacts", org.json.JSONArray().put(artifact))
        val parsed = GoalApiParser.parseGoalResponse(goal)
        assertEquals("Verified result", parsed.resultText)
        assertEquals("d".repeat(32), parsed.taskId)
        assertEquals(1, parsed.artifacts.size)
        assertEquals("/v1/jarvis/tasks/${"d".repeat(32)}/artifacts/$digest/download", parsed.artifacts.single().downloadPath)

        val invalidOwnerTask = GoalApiParser.parseGoalResponse(validGoal().put("task_id", "bad").put("artifacts", org.json.JSONArray().put(artifact)))
        assertNull(invalidOwnerTask.taskId)
        assertTrue(invalidOwnerTask.artifacts.isEmpty())
    }

    @Test
    fun resumeRequestCarriesOnlyStableEventIdAndExplicitReviewConfirmation(): Unit {
        val eventId = "resume-" + "e".repeat(64)
        val ordinary = goalResumeRequestBody(eventId, confirmedState = false)
        assertEquals(eventId, ordinary.getString("event_id"))
        assertEquals(false, ordinary.getBoolean("confirmed_state"))
        val checked = goalResumeRequestBody(eventId, confirmedState = true)
        assertEquals(true, checked.getBoolean("confirmed_state"))
        assertEquals(2, checked.length())
    }

    private fun validGoal() = JSONObject()
        .put("goal_id", id).put("title", "Goal").put("summary", "")
        .put("status", "active").put("deadline_at", "2026-12-01T00:00:00Z")
}
