package org.biflok.android.feature.calendar

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Query

/**
 * The calendar page's console routes under `/admin/api/calendar` (server/biflok/calendar_api.py):
 * the person's own CalDAV calendar, and assistant help that only suggests. Times come back in the
 * person's own timezone and a time sent without an offset is read in the same zone.
 */
interface CalendarApi {
    @GET("calendar/status")
    suspend fun status(): CalendarStatusDto

    @GET("calendar/events")
    suspend fun events(
        @Query("start") start: String,
        @Query("end") end: String,
    ): EventsPageDto

    @GET("calendar/calendars")
    suspend fun calendars(
        @Query("fresh") fresh: Boolean = false,
    ): CalendarListDto

    @PUT("calendar/calendars")
    suspend fun saveCalendars(
        @Body body: CalendarSelectionRequest,
    ): CalendarListDto

    @GET("calendar/bee")
    suspend fun bee(): BeeStateDto

    @PUT("calendar/bee")
    suspend fun saveBee(
        @Body body: BeeSettingsDto,
    ): BeeStateDto

    @POST("calendar/bee/test")
    suspend fun testBee(
        @Body body: BeeTestRequest,
    ): BeeTestDto

    @POST("calendar/events")
    suspend fun create(
        @Body body: NewEventRequest,
    ): WrittenDto

    /** Only the keys present change; `repeat: ""` stops a repetition, `alarm_minutes: null` removes alerts. */
    @PUT("calendar/events")
    suspend fun update(
        @Body body: JsonObject,
    ): WrittenDto

    @POST("calendar/events/delete")
    suspend fun delete(
        @Body body: DeleteRequest,
    ): JsonObject

    @POST("calendar/assist/quick-add")
    suspend fun quickAdd(
        @Body body: QuickAddRequest,
    ): DraftsDto

    @POST("calendar/assist/find-time")
    suspend fun findTime(
        @Body body: FindTimeRequest,
    ): FindTimeDto

    @POST("calendar/assist/briefing")
    suspend fun briefing(
        @Body body: BriefingRequest,
    ): BriefingDto

    @POST("calendar/assist/ask")
    suspend fun ask(
        @Body body: AskRequest,
    ): AskDto

    @POST("calendar/assist/prep")
    suspend fun prep(
        @Body body: PrepRequest,
    ): PrepDto
}

@Serializable
data class CalendarStatusDto(
    val connected: Boolean = false,
    val timezone: String = "UTC",
    val message: String? = null,
    val household: Boolean = false,
)

@Serializable
data class CalendarEventDto(
    val uid: String? = null,
    val href: String? = null,
    val summary: String? = null,
    val start: String? = null,
    val end: String? = null,
    @SerialName("all_day") val allDay: Boolean = false,
    val rrule: String? = null,
    val recurring: Boolean = false,
    val location: String? = null,
    val description: String? = null,
    @SerialName("alarm_minutes") val alarmMinutes: Int? = null,
    val editable: Boolean = true,
    val calendar: String? = null,
)

/** One of the person's calendars, with whether it is shown and takes new events. */
@Serializable
data class CalendarInfoDto(
    val url: String,
    val name: String = "Calendar",
    val color: String? = null,
    val writable: Boolean = true,
    val shown: Boolean = true,
    val default: Boolean = false,
)

@Serializable
data class CalendarListDto(
    val default: String = "",
    val calendars: List<CalendarInfoDto> = emptyList(),
)

@Serializable
data class CalendarSelectionRequest(
    val shown: List<String>,
    val default: String,
)

@Serializable
data class MorningSettingsDto(
    val enabled: Boolean = false,
    val time: String = "07:30",
    val weekends: Boolean = true,
    @SerialName("skip_empty") val skipEmpty: Boolean = false,
    @SerialName("use_model") val useModel: Boolean = true,
)

@Serializable
data class BeforeSettingsDto(
    val enabled: Boolean = false,
    val minutes: Int = 10,
)

@Serializable
data class BeeSettingsDto(
    val morning: MorningSettingsDto = MorningSettingsDto(),
    val before: BeforeSettingsDto = BeforeSettingsDto(),
)

@Serializable
data class BeeInfoDto(
    val id: String = "planner",
    val name: String = "Planner",
    val enabled: Boolean = true,
)

@Serializable
data class BeeStateDto(
    val settings: BeeSettingsDto = BeeSettingsDto(),
    val bee: BeeInfoDto = BeeInfoDto(),
    val connected: Boolean = false,
    val channels: List<String> = emptyList(),
    @SerialName("lead_choices") val leadChoices: List<Int> = listOf(5, 10, 15, 30, 60, 120),
)

@Serializable
data class BeeTestRequest(
    val kind: String,
)

@Serializable
data class BeeTestDto(
    val queued: Boolean = false,
    val message: String = "",
)

@Serializable
data class EventsPageDto(
    val timezone: String = "UTC",
    val source: String = "caldav",
    val events: List<CalendarEventDto> = emptyList(),
    val calendars: List<CalendarInfoDto> = emptyList(),
    @SerialName("default_calendar") val defaultCalendar: String? = null,
)

@Serializable
data class NewEventRequest(
    val title: String,
    val start: String,
    val end: String? = null,
    @SerialName("all_day") val allDay: Boolean = false,
    val location: String? = null,
    val description: String? = null,
    val repeat: String? = null,
    @SerialName("alarm_minutes") val alarmMinutes: Int? = null,
    val calendar: String? = null,
)

@Serializable
data class WrittenDto(
    val uid: String? = null,
    val href: String? = null,
)

@Serializable
data class DeleteRequest(
    val href: String,
    val uid: String? = null,
    val scope: String = "series",
    @SerialName("occurrence_start") val occurrenceStart: String? = null,
)

@Serializable
data class EventDraftDto(
    val title: String = "",
    val start: String = "",
    val end: String = "",
    @SerialName("all_day") val allDay: Boolean = false,
    val location: String? = null,
    val description: String? = null,
    val repeat: String? = null,
)

@Serializable
data class QuickAddRequest(
    val text: String,
)

@Serializable
data class DraftsDto(
    val drafts: List<EventDraftDto> = emptyList(),
)

@Serializable
data class FindTimeRequest(
    val text: String? = null,
    @SerialName("duration_minutes") val durationMinutes: Int = 60,
    val start: String? = null,
    val days: Int = 7,
    @SerialName("day_start") val dayStart: String = "08:00",
    @SerialName("day_end") val dayEnd: String = "18:00",
    @SerialName("weekdays_only") val weekdaysOnly: Boolean = true,
)

@Serializable
data class SlotDto(
    val start: String,
    val end: String,
    @SerialName("free_minutes") val freeMinutes: Int = 0,
)

@Serializable
data class FindTimeDto(
    val title: String? = null,
    val slots: List<SlotDto> = emptyList(),
)

@Serializable
data class BriefingRequest(
    val start: String? = null,
    val days: Int = 1,
)

@Serializable
data class EventLabelDto(
    val uid: String? = null,
    val summary: String? = null,
    val start: String? = null,
    val end: String? = null,
)

@Serializable
data class ConflictDto(
    val a: EventLabelDto,
    val b: EventLabelDto,
    val minutes: Int = 0,
)

@Serializable
data class BackToBackDto(
    val a: EventLabelDto,
    val b: EventLabelDto,
    @SerialName("gap_minutes") val gapMinutes: Int = 0,
)

@Serializable
data class FreeDto(
    val start: String,
    val end: String,
    val minutes: Int = 0,
)

@Serializable
data class DayLoadDto(
    val date: String,
    val events: Int = 0,
    @SerialName("all_day") val allDay: List<String> = emptyList(),
    @SerialName("busy_minutes") val busyMinutes: Int = 0,
    @SerialName("longest_free") val longestFree: FreeDto? = null,
)

@Serializable
data class AnalysisDto(
    val conflicts: List<ConflictDto> = emptyList(),
    @SerialName("back_to_back") val backToBack: List<BackToBackDto> = emptyList(),
    val days: List<DayLoadDto> = emptyList(),
)

@Serializable
data class BriefingDto(
    val start: String = "",
    val days: Int = 1,
    val summary: String? = null,
    val tips: List<String> = emptyList(),
    val model: Boolean = false,
    val analysis: AnalysisDto = AnalysisDto(),
    val count: Int = 0,
)

@Serializable
data class AskTurnDto(
    val role: String,
    val text: String,
)

@Serializable
data class AskRequest(
    val message: String,
    val history: List<AskTurnDto> = emptyList(),
)

/** One suggested change: `create` carries a [draft]; `update` and `delete` name a real [event]. */
@Serializable
data class ProposalDto(
    val action: String,
    val draft: EventDraftDto? = null,
    val event: CalendarEventDto? = null,
    val changes: EventChangesDto? = null,
    val reason: String? = null,
)

@Serializable
data class EventChangesDto(
    val title: String? = null,
    val start: String? = null,
    val end: String? = null,
    @SerialName("all_day") val allDay: Boolean? = null,
    val location: String? = null,
    val description: String? = null,
)

@Serializable
data class AskDto(
    val reply: String = "",
    val proposals: List<ProposalDto> = emptyList(),
)

@Serializable
data class PrepRequest(
    val href: String,
    val uid: String? = null,
    val start: String,
)

@Serializable
data class PrepDto(
    val checklist: List<String> = emptyList(),
    val notes: String? = null,
    @SerialName("leave_by") val leaveBy: String? = null,
)

/** What the calendar screen reads and writes; a fake stands in for it in tests. */
interface CalendarDataSource {
    suspend fun status(): Outcome<CalendarStatusDto>

    suspend fun events(
        start: String,
        end: String,
    ): Outcome<EventsPageDto>

    suspend fun create(request: NewEventRequest): Outcome<WrittenDto>

    suspend fun update(body: JsonObject): Outcome<WrittenDto>

    suspend fun delete(request: DeleteRequest): Outcome<JsonObject>

    suspend fun quickAdd(text: String): Outcome<DraftsDto>

    suspend fun findTime(request: FindTimeRequest): Outcome<FindTimeDto>

    suspend fun briefing(request: BriefingRequest): Outcome<BriefingDto>

    suspend fun ask(request: AskRequest): Outcome<AskDto>

    suspend fun prep(request: PrepRequest): Outcome<PrepDto>

    suspend fun calendars(fresh: Boolean = false): Outcome<CalendarListDto>

    suspend fun saveCalendars(request: CalendarSelectionRequest): Outcome<CalendarListDto>

    suspend fun bee(): Outcome<BeeStateDto>

    suspend fun saveBee(settings: BeeSettingsDto): Outcome<BeeStateDto>

    suspend fun testBee(kind: String): Outcome<BeeTestDto>
}

class CalendarRepository(
    private val apiClient: ApiClient,
) : CalendarDataSource {
    private val api: CalendarApi by lazy { apiClient.create(CalendarApi::class.java) }

    override suspend fun status() = apiClient.outcome { api.status() }

    override suspend fun events(
        start: String,
        end: String,
    ) = apiClient.outcome { api.events(start, end) }

    override suspend fun create(request: NewEventRequest) = apiClient.outcome { api.create(request) }

    override suspend fun update(body: JsonObject) = apiClient.outcome { api.update(body) }

    override suspend fun delete(request: DeleteRequest) = apiClient.outcome { api.delete(request) }

    override suspend fun quickAdd(text: String) = apiClient.outcome { api.quickAdd(QuickAddRequest(text)) }

    override suspend fun findTime(request: FindTimeRequest) = apiClient.outcome { api.findTime(request) }

    override suspend fun briefing(request: BriefingRequest) = apiClient.outcome { api.briefing(request) }

    override suspend fun ask(request: AskRequest) = apiClient.outcome { api.ask(request) }

    override suspend fun prep(request: PrepRequest) = apiClient.outcome { api.prep(request) }

    override suspend fun calendars(fresh: Boolean) = apiClient.outcome { api.calendars(fresh) }

    override suspend fun saveCalendars(request: CalendarSelectionRequest) = apiClient.outcome { api.saveCalendars(request) }

    override suspend fun bee() = apiClient.outcome { api.bee() }

    override suspend fun saveBee(settings: BeeSettingsDto) = apiClient.outcome { api.saveBee(settings) }

    override suspend fun testBee(kind: String) = apiClient.outcome { api.testBee(BeeTestRequest(kind)) }
}
