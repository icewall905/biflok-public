package org.biflok.android.feature.today

import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.RecordedRequest
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.calendar.CalendarEventDto
import org.biflok.android.feature.calendar.EventsPageDto
import org.biflok.android.feature.hive.HiveBee
import org.biflok.android.feature.mailtriage.ItemSummaryDto
import org.biflok.android.feature.mailtriage.OverviewDto
import org.biflok.android.feature.mailtriage.OverviewProfileDto
import org.biflok.android.feature.mailtriage.ProfileDto
import org.biflok.android.feature.research.ResearchSummaryDto
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate
import java.time.LocalDateTime

class OverviewBoardLogicTest {
    private val day = LocalDate.of(2026, 12, 22)

    @Test
    fun beesThatNeedYouComeFirstAndRestingOnesAreLeftOut() {
        val bees =
            listOf("a" to "running", "b" to "idle", "c" to "needs_you", "d" to "asleep").map { (id, state) ->
                HiveBee(id, state = state)
            }
        assertEquals(listOf("c", "a"), activeBees(bees).map { it.id })
    }

    @Test
    fun importantMailIsNewestFirstWithoutWhatThePersonRejected() {
        val items =
            listOf(
                ItemSummaryDto(id = 1, receivedAt = "2026-12-20T08:00:00Z"),
                ItemSummaryDto(id = 2, receivedAt = "2026-12-22T08:00:00Z"),
                ItemSummaryDto(id = 3, receivedAt = "2026-12-22T09:00:00Z", userVerdict = "not_important"),
                ItemSummaryDto(id = 4, receivedAt = "2026-12-21T08:00:00+01:00"),
            )
        assertEquals(listOf(2L, 4L), latestImportant(items, 2).map { it.id })
    }

    @Test
    fun mailOpensInTheMailboxOnlyWhenItsPlaceIsKnown() {
        val profiles = listOf(ProfileDto(id = 7, accountId = 3, folder = "Work"))
        assertEquals(
            BoardMail(ItemSummaryDto(uid = 9, profileId = 7), 3, "Work"),
            placeMail(ItemSummaryDto(uid = 9, profileId = 7), profiles),
        )
        assertNull(placeMail(ItemSummaryDto(profileId = 7), profiles).accountId)
        assertNull(placeMail(ItemSummaryDto(uid = 9, profileId = 8), profiles).accountId)
    }

    @Test
    fun todayKeepsOnlyWhatIsNotOver() {
        val events =
            listOf(
                CalendarEventDto(uid = "over", start = "2026-12-22T08:00:00+01:00", end = "2026-12-22T09:00:00+01:00"),
                CalendarEventDto(uid = "now", start = "2026-12-22T11:30:00+01:00", end = "2026-12-22T12:30:00+01:00"),
                CalendarEventDto(uid = "all", start = "2026-12-22", end = "2026-12-23", allDay = true),
            )
        assertEquals(listOf("all", "now"), remainingEvents(events, day, day.atTime(12, 0)).map { it.uid })
        assertEquals(3, remainingEvents(events, day, day.minusDays(1).atTime(12, 0)).size)
    }

    @Test
    fun aLongEventIsListedOnceAndDoesNotHideTheRestOfTheWeek() {
        val events =
            listOf(
                CalendarEventDto(uid = "trip", start = "2026-12-21", end = "2027-01-04", allDay = true),
                CalendarEventDto(uid = "dinner", start = "2026-12-27T18:00:00+01:00", end = "2026-12-27T20:00:00+01:00"),
            )
        val week = List(7) { day.plusDays(it.toLong()) }
        val listed = weekAgenda(events, week, day.atTime(19, 0))
        assertEquals(listOf(day to "trip", day.plusDays(5) to "dinner"), listed.map { it.day to it.event.uid })
        assertEquals(2, weekAgenda(events, listOf(day.plusDays(5)), day.atTime(19, 0)).size)
    }

    @Test
    fun runningResearchComesFirst() {
        val reports = listOf(ResearchSummaryDto(id = 3, status = "done"), ResearchSummaryDto(id = 2, status = "writing"))
        assertEquals(listOf(2, 3), boardResearch(reports).map { it.id })
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class OverviewBoardLoadTest {
    @Before
    fun setUp() = Dispatchers.setMain(UnconfinedTestDispatcher())

    @After
    fun tearDown() = Dispatchers.resetMain()

    @Test
    fun readsEveryPanelFromItsOwnEndpoint() =
        runBlocking {
            TodayTestHarness().use { harness ->
                harness.server.dispatcher =
                    object : Dispatcher() {
                        override fun dispatch(request: RecordedRequest): MockResponse {
                            val body =
                                when (request.url.encodedPath.removePrefix("/admin/api/")) {
                                    "hive/live" -> """{"bees":[{"id":"scout","state":"running"}]}"""
                                    "hive/research" -> """{"reports":[{"id":4,"question":"Q","status":"writing"}],"more":false}"""
                                    "hive/team-runs" -> """{"runs":[{"id":5,"team_id":"t","team_name":"T","status":"running","round":2}]}"""
                                    "hive/teams" -> """{"teams":[{"id":"t","name":"T"}]}"""
                                    "calendar/events" -> """{"timezone":"Europe/Copenhagen","events":[{"uid":"e"}]}"""
                                    "mail-triage/profiles" -> """[{"id":7,"account_id":3,"folder":"INBOX"}]"""
                                    "mail-triage/overview" -> """{"totals":{"handled":12}}"""
                                    "mail-triage/items" ->
                                        if (request.url.queryParameter("decision") == "important") {
                                            """{"items":[{"id":1,"uid":70,"profile_id":7,"received_at":"2026-12-22T08:00:00Z"}]}"""
                                        } else {
                                            """{"items":[{"id":2,"uid":71,"profile_id":7,"received_at":"2026-12-22T09:00:00Z"}]}"""
                                        }
                                    else -> return MockResponse.Builder().code(404).build()
                                }
                            return MockResponse
                                .Builder()
                                .addHeader("Content-Type", "application/json")
                                .body(body)
                                .build()
                        }
                    }
                val data = OverviewBoardRepository(harness.apiClient()) { LocalDate.of(2026, 12, 22) }.load()
                assertEquals("scout", (data.bees as Outcome.Ok).value.single().id)
                val mail = (data.mail as Outcome.Ok).value
                assertEquals(listOf(71L, 70L), mail.items.map { it.item.uid })
                assertEquals(3L, mail.items.first().accountId)
                assertEquals(12, mail.overview?.totals?.handled)
                assertEquals("Europe/Copenhagen", (data.calendar as Outcome.Ok).value.timezone)
                assertEquals(4, (data.research as Outcome.Ok).value.single().id)
                val teams = (data.teams as Outcome.Ok).value
                assertEquals("T is discussing, round 2", teamRunLine(teams.runs.single()))
                assertEquals("t", teams.teams.single().id)
            }
        }

    @Test
    fun refusedPanelsGoAwayAndAFailedRefreshKeepsWhatIsShown() {
        val ready =
            BoardData(
                Outcome.Ok(emptyList()),
                Outcome.Ok(MailBoard()),
                Outcome.Ok(EventsPageDto()),
                Outcome.Err(ApiError.Offline),
                Outcome.Err(ApiError.Forbidden("no")),
            )
        var next = ready
        val vm =
            OverviewBoardViewModel(
                object : OverviewBoardSource {
                    override suspend fun load() = next
                },
            )
        vm.refresh()
        assertNull(vm.uiState.value.teams)
        assertTrue(vm.uiState.value.research is TodaySection.Failed)
        next = ready.copy(mail = Outcome.Err(ApiError.Offline), calendar = Outcome.Err(ApiError.NotFound))
        vm.refresh()
        assertTrue(vm.uiState.value.mail is TodaySection.Ready)
        assertNull(vm.uiState.value.calendar)
    }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp-xhdpi")
class OverviewBoardCardsTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun rowsOpenTheirOwnThing() {
        val opened = mutableListOf<String>()
        val actions =
            BoardActions(
                onOpenBee = { opened += "bee $it" },
                onOpenMail = { opened += "mail ${it.accountId} ${it.item.uid}" },
                onOpenResearch = { opened += "research $it" },
                onOpenTeamRun = { opened += "team $it" },
            )
        composeRule.setContent {
            BiflokTheme(darkTheme = true, dynamicColor = false) {
                TodayScreen(
                    state = TodayUiState(loading = false, hive = TodaySection.Ready(HiveSummary(3, 1, 1, false, 9))),
                    onRefresh = {},
                    onRetry = {},
                    onOpenDeepLink = {},
                    board = sampleBoard(),
                    boardActions = actions,
                )
            }
        }
        listOf("board_bee_scout", "board_mail_1", "board_research_4", "board_team_run_5").forEach { tag ->
            composeRule.onNodeWithTag("today_list").performScrollToNode(hasTestTag(tag))
            composeRule.onNodeWithTag(tag).performClick()
        }
        assertEquals(listOf("bee scout", "mail 3 70", "research 4", "team 5"), opened)
    }

    @Test
    fun pickingADayShowsItsEventsAndOpensThem() {
        var opened: Pair<LocalDate?, String?>? = null
        composeRule.setContent {
            BiflokTheme(darkTheme = false, dynamicColor = false) {
                BoardCalendarCard(
                    TodaySection.Ready(sampleEvents()),
                    BoardActions(onOpenCalendar = { day, event -> opened = day to event?.uid }),
                    now = { LocalDateTime.of(2026, 12, 22, 12, 0) },
                )
            }
        }
        // The whole week shows until a day is picked.
        composeRule.onNodeWithText("Tomorrow").assertExists()
        composeRule.onNodeWithText("Dentist").assertExists()
        composeRule.onNodeWithText("Christmas dinner").assertExists()
        composeRule.onNodeWithTag("board_day_2026-12-24").performClick()
        composeRule.onNodeWithText("Dentist").assertDoesNotExist()
        composeRule.onNodeWithText("Christmas dinner").performClick()
        assertEquals(LocalDate.of(2026, 12, 24) to "xmas", opened)
        composeRule.onNodeWithTag("board_day_2026-12-24").performClick()
        composeRule.onNodeWithText("Dentist").assertExists()
    }
}

internal fun sampleEvents() =
    EventsPageDto(
        timezone = "Europe/Copenhagen",
        events =
            listOf(
                CalendarEventDto(
                    uid = "past",
                    summary = "Stand-up",
                    start = "2026-12-22T09:00:00+01:00",
                    end = "2026-12-22T09:15:00+01:00",
                ),
                CalendarEventDto(
                    uid = "dent",
                    summary = "Dentist",
                    start = "2026-12-23T10:00:00+01:00",
                    end = "2026-12-23T10:30:00+01:00",
                    location = "Main Street 4",
                ),
                CalendarEventDto(
                    uid = "xmas",
                    summary = "Christmas dinner",
                    start = "2026-12-24T18:00:00+01:00",
                    end = "2026-12-24T22:00:00+01:00",
                ),
            ),
    )

internal fun sampleBoard() =
    OverviewBoardState(
        bees =
            TodaySection.Ready(
                listOf(
                    HiveBee("scout", name = "Scout", state = "running", text = "Reading three sources about heat pumps"),
                    HiveBee("ada", name = "Ada", state = "needs_you", text = "a backup job failed", accent = "teal"),
                    HiveBee("bumble", name = "Bumble", accent = "bronze"),
                ),
            ),
        mail =
            TodaySection.Ready(
                MailBoard(
                    listOf(
                        BoardMail(
                            ItemSummaryDto(
                                id = 1,
                                uid = 70,
                                fromName = "Ada Lind",
                                subject = "Contract ready to sign",
                                receivedAt = "2026-12-22T08:00:00Z",
                            ),
                            3,
                        ),
                        BoardMail(
                            ItemSummaryDto(
                                id = 2,
                                uid = 71,
                                fromAddr = "bank@example.net",
                                subject = "Your card expires soon",
                                receivedAt = "2026-12-21T08:00:00Z",
                            ),
                            3,
                        ),
                    ),
                    OverviewDto(
                        profiles = listOf(OverviewProfileDto(id = 7, name = "Work", status = "active")),
                        attention = listOf(ItemSummaryDto(id = 9)),
                    ),
                ),
            ),
        calendar = TodaySection.Ready(sampleEvents()),
        research =
            TodaySection.Ready(
                listOf(
                    ResearchSummaryDto(
                        id = 4,
                        question = "Which heat pump suits a 1970s house?",
                        status = "writing",
                        createdAt = "2026-12-22T10:00:00Z",
                    ),
                ),
            ),
        teams =
            TodaySection.Ready(
                TeamsBoard(
                    listOf(
                        BoardTeamRunDto(
                            id = 5,
                            teamId = "t",
                            teamName = "Debaters",
                            question = "Lease or buy?",
                            status = "running",
                            round = 2,
                            createdAt = "2026-12-22T10:00:00Z",
                        ),
                    ),
                ),
            ),
    )
