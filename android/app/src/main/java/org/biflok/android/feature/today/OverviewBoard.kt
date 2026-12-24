package org.biflok.android.feature.today

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.ui.parseServerInstant
import org.biflok.android.feature.calendar.CalendarApi
import org.biflok.android.feature.calendar.CalendarEventDto
import org.biflok.android.feature.calendar.EventsPageDto
import org.biflok.android.feature.calendar.eventKey
import org.biflok.android.feature.calendar.eventsOn
import org.biflok.android.feature.calendar.nowIn
import org.biflok.android.feature.calendar.spanOf
import org.biflok.android.feature.hive.HiveBee
import org.biflok.android.feature.mailtriage.ItemSummaryDto
import org.biflok.android.feature.mailtriage.MailTriageApi
import org.biflok.android.feature.mailtriage.OverviewDto
import org.biflok.android.feature.mailtriage.ProfileDto
import org.biflok.android.feature.research.ResearchListResponseDto
import org.biflok.android.feature.research.ResearchSummaryDto
import org.biflok.android.feature.teams.LIVE_TEAM_RUN_STATUSES
import org.biflok.android.feature.teams.TeamDto
import org.biflok.android.feature.teams.TeamsResponse
import retrofit2.http.GET
import retrofit2.http.Query
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime

/*
 * The console's Overview board on the phone (web/src/pages/home/widgets.tsx): the bees at work, the
 * last important mail, the week ahead, research and team runs. Each panel has its own endpoint and
 * is left out when the server refuses it or does not have it.
 */

interface OverviewBoardApi {
    @GET("hive/live")
    suspend fun bees(): BoardBeesDto

    @GET("hive/research")
    suspend fun research(
        @Query("limit") limit: Int,
    ): ResearchListResponseDto

    @GET("hive/team-runs")
    suspend fun teamRuns(
        @Query("limit") limit: Int,
    ): BoardTeamRunsDto

    @GET("hive/teams")
    suspend fun teams(): TeamsResponse
}

@Serializable
data class BoardBeesDto(
    val bees: List<HiveBee> = emptyList(),
)

@Serializable
data class BoardTeamRunDto(
    val id: Long = 0,
    @SerialName("team_id") val teamId: String = "",
    @SerialName("team_name") val teamName: String? = null,
    val question: String = "",
    val status: String = "queued",
    val round: Int = 0,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("finished_at") val finishedAt: String? = null,
) {
    val isLive: Boolean get() = status in LIVE_TEAM_RUN_STATUSES
}

@Serializable
data class BoardTeamRunsDto(
    val runs: List<BoardTeamRunDto> = emptyList(),
)

/** Where a mail row leads: the message itself, or Postmaster's page when its mailbox is not known. */
data class BoardMail(
    val item: ItemSummaryDto,
    val accountId: Long? = null,
    val folder: String = MailTriageApi.DEFAULT_FOLDER,
)

data class MailBoard(
    val items: List<BoardMail> = emptyList(),
    /** Null when the 24 hour summary could not be read. */
    val overview: OverviewDto? = null,
)

data class TeamsBoard(
    val runs: List<BoardTeamRunDto> = emptyList(),
    val teams: List<TeamDto> = emptyList(),
)

data class BoardData(
    val bees: Outcome<List<HiveBee>>,
    val mail: Outcome<MailBoard>,
    val calendar: Outcome<EventsPageDto>,
    val research: Outcome<List<ResearchSummaryDto>>,
    val teams: Outcome<TeamsBoard>,
)

/** A null section is one this person may not see, or one this server does not have. */
data class OverviewBoardState(
    val bees: TodaySection<List<HiveBee>>? = TodaySection.Loading,
    val mail: TodaySection<MailBoard>? = TodaySection.Loading,
    val calendar: TodaySection<EventsPageDto>? = TodaySection.Loading,
    val research: TodaySection<List<ResearchSummaryDto>>? = TodaySection.Loading,
    val teams: TodaySection<TeamsBoard>? = TodaySection.Loading,
)

// ── What each panel shows ───────────────────────────────────────────────────────────────────────

/** States in which a bee is resting; every other state means it is doing something. */
private val RESTING = setOf("idle", "done", "asleep", "pottering", "probe_quiet", "paused")

/** The bees doing something, the ones that need a person first. */
fun activeBees(bees: List<HiveBee>): List<HiveBee> =
    bees
        .filter { it.state.lowercase() !in RESTING }
        .sortedByDescending { it.state.equals("needs_you", ignoreCase = true) }

/** The newest important mail, without what the person has since called unimportant. */
fun latestImportant(
    items: List<ItemSummaryDto>,
    limit: Int = 5,
): List<ItemSummaryDto> =
    items
        .filter { it.userVerdict != "not_important" }
        .distinctBy { it.id }
        .sortedWith(
            compareByDescending<ItemSummaryDto> { parseServerInstant(it.receivedAt.orEmpty()) ?: Instant.MIN }
                .thenByDescending { it.id },
        ).take(limit)

/** Adds the mailbox place of a message when both its number and its profile's account are known. */
fun placeMail(
    item: ItemSummaryDto,
    profiles: List<ProfileDto>,
): BoardMail {
    val profile = profiles.firstOrNull { it.id == item.profileId }
    val account = profile?.accountId
    return if (item.uid != null && account != null) BoardMail(item, account, profile.folder) else BoardMail(item)
}

/** A day's events; on the current day, only those not over yet. */
fun remainingEvents(
    events: List<CalendarEventDto>,
    day: LocalDate,
    now: LocalDateTime,
): List<CalendarEventDto> =
    eventsOn(events, day).filter { event ->
        event.allDay || day != now.toLocalDate() || spanOf(event)?.second?.isBefore(now) == false
    }

/** One event of the week and the day it is listed under. */
data class BoardEvent(
    val day: LocalDate,
    val event: CalendarEventDto,
)

/** The events of [days] under the day each is first seen on; one that runs for days is listed once. */
fun weekAgenda(
    events: List<CalendarEventDto>,
    days: List<LocalDate>,
    now: LocalDateTime,
): List<BoardEvent> =
    days
        .flatMap { day ->
            remainingEvents(events, day, now).map { BoardEvent(day, it) }
        }.distinctBy { eventKey(it.event) }

/** Running research first, then the newest finished ones. */
fun boardResearch(
    reports: List<ResearchSummaryDto>,
    limit: Int = 3,
): List<ResearchSummaryDto> = reports.sortedByDescending { isResearchLive(it) }.take(limit)

fun isResearchLive(report: ResearchSummaryDto): Boolean = report.status !in setOf("done", "partial", "failed", "cancelled")

fun teamRunLine(run: BoardTeamRunDto): String {
    val status =
        when (run.status) {
            "queued" -> "is waiting to start"
            "running" -> if (run.round > 0) "is discussing, round ${run.round}" else "is discussing"
            "done" -> "answered"
            "partial" -> "answered in part"
            "failed" -> "couldn't answer"
            "cancelled" -> "was cancelled"
            else -> run.status
        }
    return "${run.teamName ?: run.teamId} $status"
}

// ── Loading ─────────────────────────────────────────────────────────────────────────────────────

interface OverviewBoardSource {
    suspend fun load(): BoardData
}

class OverviewBoardRepository(
    private val client: ApiClient,
    private val today: () -> LocalDate = LocalDate::now,
) : OverviewBoardSource {
    override suspend fun load(): BoardData =
        coroutineScope {
            val board = client.create(OverviewBoardApi::class.java)
            val calendarApi = client.create(CalendarApi::class.java)
            val bees = async { client.outcome { board.bees().bees } }
            val mail = async { mail(client.create(MailTriageApi::class.java)) }
            // One day either side: the person's own timezone comes with the answer and may differ from the phone's.
            val calendar =
                async {
                    client.outcome {
                        calendarApi.events(today().minusDays(1).toString(), today().plusDays(BOARD_DAYS + 1).toString())
                    }
                }
            val research = async { client.outcome { board.research(LIST_LIMIT).reports } }
            val teams = async { teams(board) }
            BoardData(bees.await(), mail.await(), calendar.await(), research.await(), teams.await())
        }

    private suspend fun mail(api: MailTriageApi): Outcome<MailBoard> =
        coroutineScope {
            val important = async { client.outcome { api.items(decision = "important", limit = MAIL_LIMIT).items } }
            // Mail raised to important because Postmaster was unsure has a decision of its own.
            val upgraded = async { client.outcome { api.items(decision = "upgraded", limit = MAIL_LIMIT).items } }
            val profiles = async { client.outcome { api.listProfiles() } }
            val overview = async { client.outcome { api.overview(range = "24h") } }
            when (val first = important.await()) {
                is Outcome.Err -> {
                    upgraded.cancel()
                    profiles.cancel()
                    overview.cancel()
                    first
                }
                is Outcome.Ok -> {
                    val places = profiles.await().orNull().orEmpty()
                    val items = latestImportant(first.value + upgraded.await().orNull().orEmpty())
                    Outcome.Ok(MailBoard(items.map { placeMail(it, places) }, overview.await().orNull()))
                }
            }
        }

    private suspend fun teams(api: OverviewBoardApi): Outcome<TeamsBoard> =
        when (val runs = client.outcome { api.teamRuns(LIST_LIMIT).runs }) {
            is Outcome.Err -> runs
            is Outcome.Ok -> {
                val teams = if (runs.value.isEmpty()) emptyList() else client.outcome { api.teams().teams }.orNull().orEmpty()
                Outcome.Ok(TeamsBoard(runs.value, teams))
            }
        }

    private fun <T> Outcome<T>.orNull(): T? = (this as? Outcome.Ok)?.value

    companion object {
        const val BOARD_DAYS = 7L
        private const val LIST_LIMIT = 6
        private const val MAIL_LIMIT = 8
    }
}

class OverviewBoardViewModel(
    private val source: OverviewBoardSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(OverviewBoardState())
    val uiState: StateFlow<OverviewBoardState> = _uiState.asStateFlow()

    private var inFlight = false

    fun refresh() {
        if (inFlight) return
        inFlight = true
        viewModelScope.launch {
            try {
                val data = source.load()
                _uiState.update { old ->
                    OverviewBoardState(
                        bees = data.bees.over(old.bees),
                        mail = data.mail.over(old.mail),
                        calendar = data.calendar.over(old.calendar),
                        research = data.research.over(old.research),
                        teams = data.teams.over(old.teams),
                    )
                }
            } finally {
                inFlight = false
            }
        }
    }

    /** A failed refresh keeps what is already on screen; a refusal takes the panel away. */
    private fun <T> Outcome<T>.over(old: TodaySection<T>?): TodaySection<T>? =
        when (this) {
            is Outcome.Ok -> TodaySection.Ready(value)
            is Outcome.Err ->
                when {
                    error is ApiError.Forbidden || error == ApiError.NotFound -> null
                    old is TodaySection.Ready -> old
                    else -> TodaySection.Failed(error.displayMessage)
                }
        }

    companion object {
        const val REFRESH_MILLIS = 60_000L

        fun factory(source: OverviewBoardSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = OverviewBoardViewModel(source) as T
            }
    }
}

/** The person's wall clock, from the zone the calendar answered with. */
fun boardNow(page: EventsPageDto): LocalDateTime = nowIn(page.timezone)
