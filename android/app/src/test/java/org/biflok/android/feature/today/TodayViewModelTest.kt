package org.biflok.android.feature.today

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class TodayViewModelTest {
    private class FakeTodayDataSource(
        var result: TodayData,
    ) : TodayDataSource {
        var loads = 0
        var lastRole: String? = null

        override suspend fun load(role: String?): TodayData {
            loads += 1
            lastRole = role
            return result
        }
    }

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private fun readyData(): TodayData =
        TodayData(
            overview =
                Outcome.Ok(
                    MeOverviewDto(
                        greeting = GreetingDto(name = "Hugo", partOfDay = "evening"),
                        assistant = AssistantDto(name = "Biflok"),
                    ),
                ),
            reminders = Outcome.Ok(listOf(UpcomingReminder(1, "Call dentist", "2026-12-16T18:30:00Z"))),
            desktop = Outcome.Ok(emptyList()),
            hive = Outcome.Ok(HiveSummary(totalBees = 4, busy = 1, failed = 0, paused = false, runsToday = 9)),
            feed =
                Outcome.Ok(
                    listOf(
                        FeedItem(
                            "research:42",
                            "research_done",
                            "Done",
                            "Ready",
                            "2026-12-16T14:29:00Z",
                            "biflok://research/42",
                        ),
                    ),
                ),
        )

    @Test
    fun loadsAndPopulatesSections() =
        runBlocking {
            val source = FakeTodayDataSource(readyData())
            val viewModel = TodayViewModel(source)
            assertTrue(viewModel.uiState.value.loading)

            viewModel.ensureLoaded("admin")
            viewModel.ensureLoaded("admin")

            assertEquals(1, source.loads)
            assertEquals("admin", source.lastRole)
            val state = viewModel.uiState.value
            assertEquals(false, state.loading)
            assertEquals("Hugo", state.greetingName)
            assertEquals("evening", state.partOfDay)
            assertEquals("Biflok", state.assistantName)
            assertTrue(state.reminders is TodaySection.Ready)
            assertEquals(1, (state.feed as TodaySection.Ready).value.size)
            assertNull(state.fatalError)
        }

    @Test
    fun allSectionsFailingSetsFatalError() =
        runBlocking {
            val failure = ApiError.Offline
            val data =
                TodayData(
                    overview = Outcome.Err(failure),
                    reminders = Outcome.Err(failure),
                    desktop = Outcome.Err(failure),
                    hive = Outcome.Err(failure),
                    feed = Outcome.Err(failure),
                )
            val viewModel = TodayViewModel(FakeTodayDataSource(data))
            viewModel.ensureLoaded("viewer")
            assertEquals("Biflok could not be reached. Check the connection and try again.", viewModel.uiState.value.fatalError)
            assertEquals(false, viewModel.uiState.value.loading)
        }

    @Test
    fun desktopNotFoundAloneDoesNotFailTheWholeScreen() =
        runBlocking {
            val data = readyData().copy(desktop = Outcome.Err(ApiError.NotFound))
            val viewModel = TodayViewModel(FakeTodayDataSource(data))
            viewModel.ensureLoaded("admin")
            val state = viewModel.uiState.value
            assertNull(state.fatalError)
            assertTrue(state.desktop is TodaySection.Failed)
            assertTrue(state.feed is TodaySection.Ready)
        }

    @Test
    fun refreshReloadsLatestData() =
        runBlocking {
            val source = FakeTodayDataSource(readyData())
            val viewModel = TodayViewModel(source)
            viewModel.ensureLoaded("admin")

            source.result =
                readyData().copy(
                    reminders = Outcome.Ok(listOf(UpcomingReminder(2, "New reminder", "2026-12-17T09:00:00Z"))),
                )
            viewModel.refresh("admin")

            assertEquals(2, source.loads)
            val reminders = (viewModel.uiState.value.reminders as TodaySection.Ready).value
            assertEquals("New reminder", reminders.single().message)
            assertEquals(false, viewModel.uiState.value.refreshing)
        }
}
