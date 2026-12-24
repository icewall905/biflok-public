package org.biflok.android.feature.health

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject

// Shapes mirror server/biflok/health/models.py and health/api.py (06 §6.2/§6.6); unknown keys
// are ignored and defaults keep a newer server shape parseable.
@Serializable
data class HealthOverviewDto(
    val profile: JsonObject = JsonObject(emptyMap()),
    val connection: Map<String, Boolean> = emptyMap(),
    val today: HealthTodayDto = HealthTodayDto(),
    @SerialName("track_guard") val trackGuard: List<HealthFindingDto> = emptyList(),
    val routines: List<HealthRoutineDto> = emptyList(),
    val goals: List<HealthGoalDto> = emptyList(),
)

@Serializable
data class HealthTodayDto(
    val weight: Double? = null,
    @SerialName("kcal_in") val kcalIn: Double? = null,
    @SerialName("kcal_target") val kcalTarget: Double? = null,
    val protein: Double? = null,
    val steps: Double? = null,
    @SerialName("sleep_score") val sleepScore: Double? = null,
)

@Serializable
data class HealthFindingDto(
    val id: String = "",
    val severity: Int = 1,
    val evidence: JsonObject = JsonObject(emptyMap()),
)

@Serializable
data class HealthRoutineDto(
    val routine: String = "",
    val enabled: Boolean = true,
    @SerialName("at_time") val atTime: String? = null,
    val weekday: Int? = null,
    val config: JsonObject = JsonObject(emptyMap()),
    val delivery: String = "notify",
    @SerialName("last_run_at") val lastRunAt: String? = null,
    @SerialName("last_status") val lastStatus: String? = null,
    @SerialName("last_error") val lastError: String? = null,
    @SerialName("next_due") val nextDue: String? = null,
    val version: Int = 1,
)

@Serializable
data class HealthRoutineUpdateRequest(
    val version: Int,
    val enabled: Boolean? = null,
    @SerialName("at_time") val atTime: String? = null,
    val weekday: Int? = null,
    val config: JsonObject? = null,
    val delivery: String? = null,
)

@Serializable
data class HealthGoalDto(
    val id: Long = 0,
    val metric: String = "",
    val title: String = "",
    @SerialName("progress_pct") val progressPct: Double? = null,
    @SerialName("current_value") val currentValue: Double? = null,
    @SerialName("start_value") val startValue: Double? = null,
    @SerialName("target_value") val targetValue: Double? = null,
    @SerialName("start_on") val startOn: String? = null,
    @SerialName("target_on") val targetOn: String? = null,
    val status: String = "active",
    val version: Int = 1,
)

@Serializable
data class HealthFactDto(
    val id: Long = 0,
    val kind: String = "",
    val title: String = "",
    val detail: String = "",
    @SerialName("value_num") val valueNum: Double? = null,
    val unit: String? = null,
    @SerialName("observed_on") val observedOn: String? = null,
    @SerialName("valid_until") val validUntil: String? = null,
    val severity: String? = null,
    val visibility: String = "private",
    val source: String = "user",
    @SerialName("confirmed_at") val confirmedAt: String? = null,
    val version: Int = 1,
)

@Serializable
data class HealthActivityDto(
    val entries: List<JsonObject> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)

@Serializable
data class HealthChatRequest(
    val text: String,
    val images: List<String> = emptyList(),
)

@Serializable
data class HealthChatEventData(
    val text: String? = null,
    val phase: String? = null,
    val message: String? = null,
    @SerialName("trace_id") val traceId: Long? = null,
    val silent: Boolean? = null,
)
