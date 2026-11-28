package com.jarvis.companion.data

import com.jarvis.companion.model.ApiException
import com.jarvis.companion.model.BookingApprovalDetails
import com.jarvis.companion.model.BookingCharge
import com.jarvis.companion.model.GoalActionDetails
import com.jarvis.companion.model.GoalProgressEvent
import com.jarvis.companion.model.GoalSnapshot
import org.json.JSONObject

internal object GoalApiParser {
    private val evidenceFields = setOf(
        "source", "observed_at", "record_count", "availability", "stale", "step_id",
        "action_id", "digest", "approval_id", "provider", "origin_label",
    )
    fun parseGoalList(response: JSONObject): List<GoalSnapshot> {
        val array = response.optJSONArray("goals") ?: throw ApiException("Server response is missing goals.")
        if ((0 until array.length()).any { array.optJSONObject(it) == null }) throw ApiException("Server returned an invalid goal list.")
        return (0 until array.length()).mapNotNull { array.optJSONObject(it)?.let(::parseGoal) }
    }

    fun parseGoalResponse(response: JSONObject): GoalSnapshot = parseGoal(response.optJSONObject("goal") ?: response)

    fun parseGoal(item: JSONObject): GoalSnapshot {
        val id = requiredString(item, "goal_id")
        if (!id.matches(Regex("[0-9a-f]{32}"))) throw ApiException("The Mac returned an invalid goal identity.")
        val deadline = requiredString(item, "deadline_at")
        return GoalSnapshot(
            goalId = id,
            title = item.optString("title", "Goal").take(96),
            summary = item.optString("summary", "").take(500),
            status = item.optString("status", "unknown").uppercase(),
            deadlineAt = deadline,
            nextWakeAt = item.optString("next_wake_at").takeIf { it.isNotBlank() && it != "null" },
            checkpointVersion = item.optInt("checkpoint_version", 0).coerceAtLeast(0),
            stepIndex = item.optInt("step_index", 0).coerceAtLeast(0),
            attemptsUsed = item.optInt("attempts_used", 0).coerceAtLeast(0),
            attemptsRemaining = item.optInt("attempts_remaining", 0).coerceAtLeast(0),
            createdAt = item.optString("created_at", ""),
            updatedAt = item.optString("updated_at", ""),
            lastErrorCode = item.optString("last_error_code").takeIf { it.isNotBlank() && it != "null" },
            taskId = item.optString("task_id").takeIf { it.matches(Regex("[0-9a-f]{32}")) },
            resultText = optionalText(item, "result_text", 12_000),
            resultSummary = optionalText(item, "result_summary", 1_000),
            artifacts = parseArtifacts(item, item.optString("task_id")),
        )
    }

    private fun parseArtifacts(item: JSONObject, taskId: String): List<com.jarvis.companion.model.TaskArtifact> {
        if (!taskId.matches(Regex("[0-9a-f]{32}"))) return emptyList()
        val artifacts = item.optJSONArray("artifacts") ?: return emptyList()
        return (0 until minOf(artifacts.length(), 20)).mapNotNull { index ->
            val artifact = artifacts.optJSONObject(index) ?: return@mapNotNull null
            val artifactId = artifact.optString("artifact_id")
            val fileName = artifact.optString("file_name")
            val size = optionalLong(artifact, "size_bytes") ?: return@mapNotNull null
            val archiveDigest = artifact.optString("archive_sha256")
            val manifestDigest = artifact.optString("manifest_sha256")
            if (!artifactId.matches(Regex("[0-9a-f]{64}")) ||
                !fileName.matches(Regex("[A-Za-z0-9][A-Za-z0-9._-]{0,100}\\.zip")) ||
                size !in 1..5_242_880 ||
                !archiveDigest.matches(Regex("[0-9a-f]{64}")) ||
                !manifestDigest.matches(Regex("[0-9a-f]{64}"))
            ) return@mapNotNull null
            com.jarvis.companion.model.TaskArtifact(
                taskId = taskId,
                artifactId = artifactId,
                fileName = fileName,
                sizeBytes = size,
                archiveSha256 = archiveDigest,
                manifestSha256 = manifestDigest,
                downloadPath = "/v1/jarvis/tasks/$taskId/artifacts/$artifactId/download",
            )
        }
    }

    fun parseEventList(response: JSONObject): List<GoalProgressEvent> {
        val array = response.optJSONArray("events") ?: throw ApiException("Server response is missing events.")
        if ((0 until array.length()).any { array.optJSONObject(it) == null }) throw ApiException("Server returned invalid goal progress.")
        return (0 until array.length()).mapNotNull { index ->
            val event = array.optJSONObject(index) ?: return@mapNotNull null
            val sequence = event.optLong("seq", -1L)
            val goalId = requiredString(event, "goal_id")
            if (sequence < 0 || !goalId.matches(Regex("[0-9a-f]{32}"))) throw ApiException("Goal progress event identity is invalid.")
            val evidenceJson = event.optJSONObject("evidence") ?: JSONObject()
            val evidence = buildMap {
                val keys = evidenceJson.keys()
                while (keys.hasNext()) {
                    val key = keys.next()
                    val value = evidenceJson.opt(key)
                    if (key in evidenceFields && value is String && value.length <= 240 &&
                        !value.contains(Regex("(?i)bearer\\s+[A-Za-z0-9._~+/-]{8,}"))) put(key, value)
                }
            }
            val progress = if (event.has("progress") && !event.isNull("progress")) {
                event.optInt("progress", -1).takeIf { it in 0..100 }
                    ?: throw ApiException("Goal progress percentage is invalid.")
            } else null
            GoalProgressEvent(
                sequence = sequence,
                goalId = goalId,
                type = requiredString(event, "type"),
                createdAt = event.optString("created_at", ""),
                summary = event.optString("summary", "Goal updated.").take(500),
                checkpointVersion = event.optInt("checkpoint_version", 0).coerceAtLeast(0),
                progress = progress,
                evidence = evidence,
            )
        }
    }

    fun parseGoalAction(item: JSONObject?): GoalActionDetails? {
        if (item == null) return null
        val goalId = item.optString("goal_id")
        val digest = item.optString("action_digest")
        if (!goalId.matches(Regex("[0-9a-f]{32}")) || !digest.matches(Regex("[0-9a-f]{64}"))) return null
        return GoalActionDetails(
            goalId = goalId,
            goalTitle = item.optString("goal_title", "").take(96),
            stepKey = item.optString("step_key", "").take(80),
            providerId = item.optString("provider_id", "").take(80),
            providerName = item.optString("provider_name", "").take(100),
            operation = item.optString("operation", "").take(120),
            actionDigest = digest,
            actionSummary = item.optString("action_summary", "").take(500),
            expiresAt = item.optString("expires_at", "").take(40),
        )
    }

    fun parseBookingDetails(item: JSONObject?): BookingApprovalDetails? {
        if (item == null) return null
        val charges = item.optJSONArray("charges")?.let { array ->
            (0 until minOf(array.length(), 20)).mapNotNull { index ->
                val charge = array.optJSONObject(index) ?: return@mapNotNull null
                val label = charge.optString("label", "").take(80)
                if (label.isBlank()) null else BookingCharge(
                    label = label,
                    amountMinor = optionalLong(charge, "amount_minor")?.takeIf { it >= 0 },
                )
            }
        }.orEmpty()
        return BookingApprovalDetails(
            title = optionalText(item, "title", 160),
            venue = optionalText(item, "venue", 160),
            location = optionalText(item, "location", 240),
            date = optionalText(item, "date", 40),
            showtime = optionalText(item, "showtime", 80),
            seats = stringValues(item.optJSONArray("seats"), 20, 32),
            ticketCount = optionalLong(item, "ticket_count")?.takeIf { it in 1..20 }?.toInt(),
            currency = item.optString("currency").takeIf { it.matches(Regex("[A-Z]{3}")) },
            charges = charges,
            totalMinor = optionalLong(item, "total_minor")?.takeIf { it >= 0 },
            conditions = stringValues(item.optJSONArray("conditions"), 20, 240),
            source = optionalText(item, "source", 120),
            quoteComplete = item.opt("quote_complete") as? Boolean,
            expiresAt = optionalText(item, "expires_at", 40),
        )
    }

    private fun requiredString(value: JSONObject, key: String): String = value.optString(key, "")
        .takeIf { it.isNotBlank() && it != "null" }
        ?: throw ApiException("Server response is missing $key.")

    private fun optionalText(value: JSONObject, key: String, limit: Int): String? =
        (value.opt(key) as? String)?.takeIf { it.isNotBlank() }?.take(limit)

    private fun optionalLong(value: JSONObject, key: String): Long? {
        val raw = value.opt(key)
        if (raw !is Number) return null
        val long = raw.toLong()
        return long.takeIf { raw.toDouble() == it.toDouble() }
    }

    private fun stringValues(array: org.json.JSONArray?, limit: Int, maxLength: Int): List<String> {
        if (array == null) return emptyList()
        return (0 until minOf(array.length(), limit)).mapNotNull { index ->
            array.optString(index).takeIf { it.isNotBlank() && it != "null" }?.take(maxLength)
        }
    }
}

internal fun goalResumeRequestBody(eventId: String, confirmedState: Boolean): JSONObject =
    JSONObject().put("event_id", eventId).put("confirmed_state", confirmedState)
