package org.biflok.android.feature.today

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

// DTOs follow the server Python shapes:
// - server/biflok/overview.py personal() for /me/overview
// - server/biflok/people_api.py get_person_jobs for /me/jobs
// - android-app-plan/03-server.md §3.6 for /me/feed (S-05)
// - server/biflok/hive/api.py live/overview for /hive/live and /hive/overview
// - android-app-plan/02-remote-protocol.md §A SessionItem for GET /desktop/live ({"items":[...]})
// Optional fields are nullable with defaults so old/new server shapes both parse.

@Serializable
data class MeOverviewDto(
    val greeting: GreetingDto? = null,
    val assistant: AssistantDto? = null,
    val today: TodaySummaryDto? = null,
    val weather: WeatherDto? = null,
    val memory: MemoryDto? = null,
    val accounts: List<AccountDto> = emptyList(),
    val lab: LabDto? = null,
    @SerialName("fun_fact") val funFact: String? = null,
)

@Serializable
data class GreetingDto(
    val name: String = "",
    @SerialName("part_of_day") val partOfDay: String = "",
    val timezone: String? = null,
    val now: String? = null,
)

@Serializable
data class AssistantDto(
    val id: String? = null,
    val name: String = "",
    val blurb: String? = null,
    val voice: String? = null,
    @SerialName("self_mood") val selfMood: String? = null,
    val traits: List<String> = emptyList(),
)

@Serializable
data class TodaySummaryDto(
    @SerialName("next_event") val nextEvent: NextEventDto? = null,
    @SerialName("reminders_due_today") val remindersDueToday: Int = 0,
    @SerialName("next_reminder") val nextReminder: NextEventDto? = null,
    @SerialName("packages_on_way") val packagesOnWay: Int = 0,
    @SerialName("active_watches") val activeWatches: Int = 0,
    @SerialName("pending_suggestions") val pendingSuggestions: Int = 0,
)

@Serializable
data class NextEventDto(
    val summary: String = "",
    val start: String? = null,
)

@Serializable
data class WeatherDto(
    val summary: String = "",
    @SerialName("temp_c") val tempC: Double? = null,
    val icon: String? = null,
)

@Serializable
data class MemoryDto(
    val facts: Int = 0,
    val preferences: Int = 0,
    val instructions: Int = 0,
)

@Serializable
data class AccountDto(
    val kind: String = "",
    val label: String = "",
    val ok: Boolean? = null,
)

@Serializable
data class LabDto(
    val connected: Boolean = false,
    @SerialName("act_now") val actNow: Int = 0,
    @SerialName("needs_you") val needsYou: Int = 0,
    val top: List<LabItemDto> = emptyList(),
    val error: String? = null,
)

@Serializable
data class LabItemDto(
    val title: String = "",
    val ref: String? = null,
)

@Serializable
data class JobDto(
    val id: Long = 0,
    val kind: String = "",
    val message: String = "",
    val status: String = "",
    @SerialName("due_at") val dueAt: String? = null,
    @SerialName("notify_status") val notifyStatus: String? = null,
    @SerialName("delivered_at") val deliveredAt: String? = null,
    @SerialName("notified_at") val notifiedAt: String? = null,
    @SerialName("acknowledged_at") val acknowledgedAt: String? = null,
    @SerialName("notify_kind") val notifyKind: String? = null,
)

@Serializable
data class FeedResponseDto(
    val items: List<FeedItemDto> = emptyList(),
    val cursor: String? = null,
)

@Serializable
data class FeedItemDto(
    val id: String = "",
    val kind: String = "",
    val title: String = "",
    val body: String = "",
    val at: String? = null,
    val link: String? = null,
)

@Serializable
data class HiveCountsDto(
    val bees: Int = 0,
    val automations: Int = 0,
    @SerialName("runs_today") val runsToday: Int = 0,
    @SerialName("changes_today") val changesToday: Int = 0,
    @SerialName("needs_you") val needsYou: Int = 0,
)

@Serializable
data class HiveBeeDto(
    val id: String = "",
    val name: String = "",
    val role: String = "",
    val state: String = "idle",
    val text: String = "",
    val avatar: String? = null,
    val accent: String? = null,
    val mood: String? = null,
)

@Serializable
data class HiveLiveDto(
    val counts: HiveCountsDto = HiveCountsDto(),
    val paused: Boolean = false,
    val bees: List<HiveBeeDto> = emptyList(),
    val now: String? = null,
)

@Serializable
data class DesktopSessionDto(
    val id: String = "",
    val person: String = "",
    @SerialName("person_name") val personName: String = "",
    val platform: String = "",
    @SerialName("client_version") val clientVersion: String = "",
    @SerialName("started_at") val startedAt: String? = null,
    val mode: String = "idle",
    @SerialName("remote_allowed") val remoteAllowed: Boolean = false,
    val controllable: Boolean = false,
    val busy: Boolean = false,
    @SerialName("active_app") val activeApp: String? = null,
)

@Serializable
data class DesktopSessionsDto(
    val items: List<DesktopSessionDto> = emptyList(),
)

/** Domain item for the Today feed (id/kind/title/body/at/link per 03 §3.6). */
data class FeedItem(
    val id: String,
    val kind: String,
    val title: String,
    val body: String,
    val at: String,
    val link: String?,
) {
    companion object {
        fun from(dto: FeedItemDto): FeedItem? {
            val id = dto.id.trim()
            if (id.isEmpty()) return null
            return FeedItem(
                id = id,
                kind = dto.kind.trim(),
                title = dto.title.trim(),
                body = dto.body.trim(),
                at = dto.at?.trim().orEmpty(),
                link = dto.link?.trim()?.takeIf { it.isNotEmpty() },
            )
        }
    }
}

/** Hive summary shown on the Today card: busy and failed/needs-attention counts. */
data class HiveSummary(
    val totalBees: Int,
    val busy: Int,
    val failed: Int,
    val paused: Boolean,
    val runsToday: Int,
)

/** Upcoming reminder for the Today card. */
data class UpcomingReminder(
    val id: Long,
    val message: String,
    val dueAt: String,
)

/** Parses the desktop sessions endpoint, accepting `{"items":[...]}` (02 §A) or a bare array. */
internal fun parseDesktopSessions(element: JsonElement): List<DesktopSessionDto> =
    when (element) {
        is JsonArray -> BiflokJsonCodec.decodeList(element)
        is JsonObject -> BiflokJsonCodec.decodeDesktop(element)
        else -> emptyList()
    }

internal object BiflokJsonCodec {
    private val json = org.biflok.android.core.json.BiflokJson

    fun decodeList(element: JsonArray): List<DesktopSessionDto> =
        json.decodeFromJsonElement(kotlinx.serialization.builtins.ListSerializer(DesktopSessionDto.serializer()), element)

    fun decodeDesktop(element: JsonObject): List<DesktopSessionDto> =
        json.decodeFromJsonElement(DesktopSessionsDto.serializer(), element).items
}

internal fun HiveLiveDto.toSummary(): HiveSummary {
    val activeStates =
        setOf(
            "running",
            "working",
            "probing",
            "probe_changed",
            "in_team",
            "researching",
            "posting",
            "pottering",
        )
    val busyCount = bees.count { it.state.lowercase() in activeStates }
    val failedCount =
        if (bees.isNotEmpty()) {
            bees.count { it.state.lowercase() in setOf("failed", "needs_you") }
        } else {
            counts.needsYou
        }
    return HiveSummary(
        totalBees = maxOf(counts.bees, bees.size),
        busy = busyCount,
        failed = failedCount,
        paused = paused,
        runsToday = counts.runsToday,
    )
}
