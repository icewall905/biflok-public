package org.biflok.android.feature.automations

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import org.biflok.android.core.json.BiflokJson

@Serializable
data class AutomationTriggerDto(
    val type: String? = null,
    val rrule: String? = null,
    val timezone: String? = null,
    @SerialName("secret_ref")
    val secretRef: String? = null,
)

@Serializable
data class AutomationDeliveryDto(
    val mode: String? = null,
    val channels: List<String>? = null,
    @SerialName("quiet_hours")
    val quietHours: Boolean? = null,
)

@Serializable
data class AutomationBudgetDto(
    @SerialName("max_seconds")
    val maxSeconds: Int? = null,
    @SerialName("max_output_tokens")
    val maxOutputTokens: Int? = null,
    @SerialName("max_tool_calls")
    val maxToolCalls: Int? = null,
)

@Serializable
data class AutomationRunDto(
    val id: Long,
    @SerialName("automation_id")
    val automationId: Long = 0,
    @SerialName("automation_rev")
    val automationRev: Int? = null,
    @SerialName("bee_id")
    val beeId: String = "",
    @SerialName("bee_rev")
    val beeRev: Int? = null,
    @SerialName("trigger_kind")
    val triggerKind: String = "",
    @SerialName("started_at")
    val startedAt: String = "",
    @SerialName("finished_at")
    val finishedAt: String? = null,
    @SerialName("duration_ms")
    val durationMs: Double? = null,
    val outcome: String = "",
    val changed: Boolean? = null,
    val summary: String? = null,
    val delivered: Boolean? = null,
    @SerialName("tokens_in")
    val tokensIn: Int? = null,
    @SerialName("tokens_out")
    val tokensOut: Int? = null,
    @SerialName("tool_calls")
    val toolCalls: Int? = null,
    val error: String? = null,
)

@Serializable
data class AutomationDto(
    val id: Long = 0,
    val slug: String? = null,
    @SerialName("person_key")
    val personKey: String? = null,
    val title: String = "",
    val kind: String? = null,
    @SerialName("bee_id")
    val beeId: String = "",
    val instruction: String? = null,
    val tools: List<String> = emptyList(),
    val trigger: AutomationTriggerDto? = null,
    val condition: String? = null,
    @SerialName("match_hint")
    val matchHint: String? = null,
    val delivery: AutomationDeliveryDto? = null,
    val budget: AutomationBudgetDto? = null,
    val probe: JsonElement? = null,
    val status: String = "",
    @SerialName("last_run_at")
    val lastRunAt: String? = null,
    @SerialName("last_result")
    val lastResult: String? = null,
    @SerialName("consecutive_failures")
    val consecutiveFailures: Int? = null,
    val rev: Int = 1,
    @SerialName("updated_at")
    val updatedAt: String? = null,
    @SerialName("next_run_at")
    val nextRunAt: String? = null,
    @SerialName("last_outcome")
    val lastOutcome: String? = null,
    val runs: JsonElement? = null,
) {
    /** The recent runs embedded in a detail response; list rows carry a count instead. */
    fun recentRuns(): List<AutomationRunDto> {
        val array = runs as? JsonArray ?: return emptyList()
        return array.mapNotNull { element ->
            runCatching { BiflokJson.decodeFromJsonElement(AutomationRunDto.serializer(), element) }.getOrNull()
        }
    }
}

@Serializable
data class AutomationsListResponse(
    val automations: List<AutomationDto> = emptyList(),
    val rev: Int? = null,
)

@Serializable
data class AutomationRunsResponse(
    val runs: List<AutomationRunDto> = emptyList(),
    val more: Boolean = false,
)

@Serializable
class RunNowRequest

@Serializable
data class RunNowResponse(
    val queued: Boolean? = null,
    val id: Long? = null,
    @SerialName("automation_id")
    val automationId: Long? = null,
    val via: String? = null,
    @SerialName("trigger_kind")
    val triggerKind: String? = null,
    @SerialName("schedule_id")
    val scheduleId: Long? = null,
    @SerialName("next_run_at")
    val nextRunAt: String? = null,
)

@Serializable
data class AutomationStatusRequest(
    @SerialName("base_rev")
    val baseRev: Int? = null,
)

@Serializable
data class AutomationStatusResponse(
    val id: Long? = null,
    val rev: Int? = null,
    val op: String? = null,
    val status: String? = null,
)
