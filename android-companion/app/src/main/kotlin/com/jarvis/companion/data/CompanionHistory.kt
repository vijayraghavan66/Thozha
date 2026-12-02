package com.jarvis.companion.data

import com.jarvis.companion.model.GoalSnapshot
import com.jarvis.companion.model.JarvisTask
import org.json.JSONArray
import org.json.JSONObject

/** Bounded read-only copies of successful list responses. Approval records remain live-only. */
internal class CompanionHistory(private val secureStore: SecureStore) {
    fun readTasks(profile: SecureStore.RequestProfileSnapshot): List<JarvisTask> =
        readTaskSnapshot(profile).tasks

    fun readTaskSnapshot(profile: SecureStore.RequestProfileSnapshot): TaskHistorySnapshot =
        secureStore.readHistory(profile, SecureStore.HistoryKind.TASKS)
            ?.let(::decodeTaskHistorySnapshot) ?: TaskHistorySnapshot(emptyList(), 0L)

    fun saveTasks(profile: SecureStore.RequestProfileSnapshot, tasks: List<JarvisTask>, savedAtMs: Long = System.currentTimeMillis()) {
        secureStore.writeHistory(profile, SecureStore.HistoryKind.TASKS, encodeTaskHistorySnapshot(tasks, savedAtMs))
    }

    fun readGoals(profile: SecureStore.RequestProfileSnapshot): List<GoalSnapshot> =
        secureStore.readHistory(profile, SecureStore.HistoryKind.GOALS)
            ?.let { GoalApiParser.parseGoalList(JSONObject(it)) }.orEmpty()

    fun saveGoals(profile: SecureStore.RequestProfileSnapshot, goals: List<GoalSnapshot>) {
        secureStore.writeHistory(profile, SecureStore.HistoryKind.GOALS, encodeGoalHistory(goals))
    }
}

internal data class TaskHistorySnapshot(val tasks: List<JarvisTask>, val savedAtMs: Long)

private val historyId = Regex("[0-9a-f]{32}")

internal fun encodeTaskHistory(tasks: List<JarvisTask>): String =
    JSONArray().apply {
        tasks.asSequence().filter { historyId.matches(it.id) }.distinctBy { it.id }.take(50).forEach { task ->
            put(JSONObject()
                .put("id", task.id)
                .put("title", task.title.take(160))
                .put("state", task.state.take(40))
                .put("current_step", task.currentStep.take(80))
                .put("updated_at", task.updatedAt.take(40))
                .put("last_event", task.lastEvent.take(80))
                .put("summary", task.summary.take(500)))
        }
    }.toString()

internal fun encodeTaskHistorySnapshot(tasks: List<JarvisTask>, savedAtMs: Long): String =
    JSONObject().put("saved_at_ms", savedAtMs.coerceAtLeast(0L))
        .put("tasks", JSONArray(encodeTaskHistory(tasks))).toString()

internal fun decodeTaskHistorySnapshot(value: String): TaskHistorySnapshot {
    val json = runCatching { JSONObject(value) }.getOrNull()
        ?: return TaskHistorySnapshot(decodeTaskHistory(value), 0L)
    val records = json.optJSONArray("tasks") ?: return TaskHistorySnapshot(decodeTaskHistory(value), 0L)
    return TaskHistorySnapshot(decodeTaskHistory(records.toString()), json.optLong("saved_at_ms", 0L).coerceAtLeast(0L))
}

internal fun decodeTaskHistory(value: String): List<JarvisTask> {
    val records = JSONArray(value)
    return (0 until minOf(records.length(), 50)).mapNotNull { index ->
        val item = records.optJSONObject(index) ?: return@mapNotNull null
        val id = item.optString("id").takeIf(historyId::matches) ?: return@mapNotNull null
        JarvisTask(
            id = id,
            title = item.optString("title").take(160),
            state = item.optString("state").take(40),
            currentStep = item.optString("current_step").take(80),
            updatedAt = item.optString("updated_at").take(40),
            lastEvent = item.optString("last_event").take(80),
            summary = item.optString("summary").take(500),
        )
    }.distinctBy { it.id }
}

internal fun encodeGoalHistory(goals: List<GoalSnapshot>): String {
    val records = JSONArray()
    goals.asSequence().filter { historyId.matches(it.goalId) }.distinctBy { it.goalId }.take(20).forEach { goal ->
        records.put(JSONObject()
            .put("goal_id", goal.goalId)
            .put("title", goal.title.take(96))
            .put("summary", goal.summary.take(500))
            .put("status", goal.status.take(40))
            .put("deadline_at", goal.deadlineAt.take(40))
            .put("next_wake_at", goal.nextWakeAt?.take(40))
            .put("checkpoint_version", goal.checkpointVersion)
            .put("step_index", goal.stepIndex)
            .put("attempts_used", goal.attemptsUsed)
            .put("attempts_remaining", goal.attemptsRemaining)
            .put("created_at", goal.createdAt.take(40))
            .put("updated_at", goal.updatedAt.take(40))
            .put("last_error_code", goal.lastErrorCode?.take(80))
            .put("task_id", goal.taskId)
            .put("result_summary", (goal.resultSummary ?: goal.resultText)?.take(1000)))
    }
    return JSONObject().put("goals", records).toString()
}
