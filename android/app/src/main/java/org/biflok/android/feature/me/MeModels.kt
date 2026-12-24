package org.biflok.android.feature.me

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// DTOs follow the server Python shapes:
// - server/biflok/people_api.py get_person_jobs / get_memories / MemoryChange
// - server/biflok/me_api.py jobs, snooze, schedules, represent(), Pause
// Optional fields are nullable with defaults so old/new server shapes both parse.

@Serializable
class EmptyRequest

@Serializable
data class SnoozeRequest(
    val minutes: Int,
) {
    companion object {
        const val DEFAULT_SNOOZE_MINUTES = 10
    }
}

@Serializable
data class PauseRequest(
    val until: String? = null,
)

/** Body of `POST /me/schedules`: the server parses [whenText] ("tomorrow at 9") and [repeat] ("every weekday"). */
@Serializable
data class NewReminderRequest(
    val message: String,
    @SerialName("when") val whenText: String,
    val repeat: String? = null,
)

/** `GET /me/parse-when`: when the server would fire a reminder, and how it says so. */
@Serializable
data class ParsedWhenDto(
    val at: String? = null,
    val echo: String = "",
    val timezone: String? = null,
    val repeat: String? = null,
)

/** Body of `POST /me/memories`; category is one of fact, preference, event, routine. */
@Serializable
data class NewMemoryRequest(
    val category: String,
    val content: String,
)

@Serializable
data class MemoryChangeRequest(
    @SerialName("memory_id") val memoryId: Long,
    @SerialName("updated_at") val updatedAt: String,
)

@Serializable
data class MeJobDto(
    val id: Long = 0,
    val kind: String = "",
    val message: String = "",
    val status: String = "",
    @SerialName("due_at") val dueAt: String? = null,
    @SerialName("notify_status") val notifyStatus: String? = null,
    @SerialName("delivered_at") val deliveredAt: String? = null,
    @SerialName("notified_at") val notifiedAt: String? = null,
    @SerialName("acknowledged_at") val acknowledgedAt: String? = null,
    @SerialName("speaker_prompt_until") val speakerPromptUntil: String? = null,
    @SerialName("speaker_fallback_at") val speakerFallbackAt: String? = null,
    @SerialName("notify_kind") val notifyKind: String? = null,
    @SerialName("snoozed_due_at") val snoozedDueAt: String? = null,
    @SerialName("snoozed_status") val snoozedStatus: String? = null,
)

@Serializable
data class JobAcknowledgeDto(
    val id: Long? = null,
    @SerialName("acknowledged_at") val acknowledgedAt: String? = null,
)

@Serializable
data class JobSnoozeDto(
    val id: Long? = null,
    @SerialName("due_at") val dueAt: String? = null,
    val status: String? = null,
)

@Serializable
data class MeScheduleDto(
    val id: Long = 0,
    val kind: String? = null,
    @SerialName("calendar_managed") val calendarManaged: Boolean = false,
    val title: String = "",
    val message: String = "",
    val rrule: String? = null,
    val repeats: String? = null,
    val dtstart: String? = null,
    val timezone: String? = null,
    @SerialName("next_run_at") val nextRunAt: String? = null,
    val until: String? = null,
    val channel: String? = null,
    @SerialName("area_id") val areaId: String? = null,
    val enabled: Boolean = true,
    @SerialName("paused_until") val pausedUntil: String? = null,
    @SerialName("created_by") val createdBy: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    val echo: String? = null,
)

@Serializable
data class MemoryDto(
    val id: Long = 0,
    val category: String? = null,
    val content: String = "",
    val status: String? = null,
    val confidence: Double? = null,
    val source: String? = null,
    @SerialName("source_turn_id") val sourceTurnId: String? = null,
    val sensitivity: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    val turn: Long? = null,
)

@Serializable
data class MemoryChangeResponseDto(
    val id: Long? = null,
    val status: String? = null,
)

enum class MemoryAction(
    val path: String,
) {
    Approve("approve"),
    Reject("reject"),
    Forget("forget"),
}
