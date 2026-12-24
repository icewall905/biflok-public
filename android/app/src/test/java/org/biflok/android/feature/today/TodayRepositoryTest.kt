package org.biflok.android.feature.today

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.time.Instant

class TodayRepositoryTest {
    private lateinit var harness: TodayTestHarness

    @Before
    fun setUp() {
        harness = TodayTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun loadsEveryCardFromFixturesForAdmin() =
        runBlocking {
            harness.enqueueJson("me_overview.json")
            harness.enqueueJson("me_jobs.json")
            harness.enqueueJson("desktop_sessions.json")
            harness.enqueueJson("hive_live.json")
            harness.enqueueJson("me_feed.json")

            val data = harness.todayRepository().load("admin")

            val overview = (data.overview as Outcome.Ok).value
            assertEquals("Hugo", overview.greeting?.name)
            assertEquals("Biflok", overview.assistant?.name)
            assertEquals(2, overview.today?.remindersDueToday)

            val reminders = (data.reminders as Outcome.Ok).value
            assertEquals(listOf(42L, 43L), reminders.map { it.id })
            assertEquals("Call the dentist before noon.", reminders.first().message)

            val desktop = (data.desktop as Outcome.Ok).value
            assertEquals(2, desktop.size)
            assertEquals("Hugo", desktop.first().personName)
            assertTrue(desktop.first().controllable)
            assertEquals("kde-wayland", desktop.first().platform)

            val hive = (data.hive as Outcome.Ok).value
            assertEquals(4, hive.totalBees)
            assertEquals(1, hive.busy)
            assertEquals(1, hive.failed)
            assertEquals(false, hive.paused)

            val feed = (data.feed as Outcome.Ok).value
            assertEquals(6, feed.size)
            assertEquals("research:42", feed.first().id)
            assertEquals("research_done", feed.first().kind)
            assertEquals("biflok://research/42", feed.first().link)

            val paths = (0 until 5).map { harness.server.takeRequest() }
            assertEquals(
                listOf(
                    "/admin/api/me/overview",
                    "/admin/api/me/jobs",
                    "/admin/api/desktop/live",
                    "/admin/api/hive/live",
                    "/admin/api/me/feed",
                ),
                paths.map { it.url.encodedPath },
            )
            assertEquals("50", paths.last().url.queryParameter("limit"))
            assertEquals(null, paths.last().url.queryParameter("after"))
        }

    @Test
    fun nonAdminUsesHiveOverviewEndpoint() =
        runBlocking {
            harness.enqueueJson("me_overview.json")
            harness.enqueueJson("me_jobs.json")
            harness.enqueueJson("desktop_sessions.json")
            harness.enqueueJson("hive_overview.json")
            harness.enqueueJson("me_feed.json")

            val data = harness.todayRepository().load("viewer")

            val hive = (data.hive as Outcome.Ok).value
            assertEquals(4, hive.totalBees)
            assertEquals(1, hive.failed)
            val requests = (0 until 5).map { harness.server.takeRequest() }
            assertTrue(requests.any { it.url.encodedPath == "/admin/api/hive/overview" })
            assertTrue(requests.none { it.url.encodedPath == "/admin/api/hive/live" })
        }

    @Test
    fun desktopNotFoundIsIsolatedFromOtherCards() =
        runBlocking {
            harness.enqueueJson("me_overview.json")
            harness.enqueueJson("me_jobs.json")
            harness.enqueueError(404, "Not Found")
            harness.enqueueJson("hive_live.json")
            harness.enqueueJson("me_feed.json")

            val data = harness.todayRepository().load("admin")

            assertEquals(Outcome.Err(ApiError.NotFound), data.desktop)
            assertTrue(data.overview is Outcome.Ok)
            assertTrue(data.reminders is Outcome.Ok)
            assertTrue(data.hive is Outcome.Ok)
            assertTrue(data.feed is Outcome.Ok)
        }

    @Test
    fun desktopSessionsAcceptsBareArrayShapeToo() =
        runBlocking {
            val arrayFixture =
                org.biflok.android.core.json.BiflokJson
                    .parseToJsonElement(todayFixture("desktop_sessions.json"))
                    .let { it as kotlinx.serialization.json.JsonObject }
                    .getValue("items")
                    .toString()
            harness.enqueueJson("me_overview.json")
            harness.enqueueJson("me_jobs.json")
            harness.enqueueRaw(arrayFixture)
            harness.enqueueJson("hive_live.json")
            harness.enqueueJson("me_feed.json")

            val data = harness.todayRepository().load("admin")

            val desktop = (data.desktop as Outcome.Ok).value
            assertEquals(2, desktop.size)
            assertEquals("Ada", desktop[1].personName)
        }

    @Test
    fun upcomingRemindersFilterAndSort() {
        val now = Instant.parse("2026-12-16T16:00:00Z")
        val jobs =
            listOf(
                JobDto(id = 3, kind = "reminder", status = "queued", message = "later", dueAt = "2026-12-19T09:00:00Z"),
                JobDto(id = 2, kind = "reminder", status = "leased", message = "soon", dueAt = "2026-12-16T18:30:00Z"),
                JobDto(id = 1, kind = "timer", status = "queued", message = "timer", dueAt = "2026-12-16T17:00:00Z"),
                JobDto(id = 4, kind = "reminder", status = "delivered", message = "old", dueAt = "2026-12-16T07:00:00Z"),
                JobDto(id = 5, kind = "reminder", status = "queued", message = "bad date", dueAt = "not-a-date"),
                JobDto(id = 6, kind = "reminder", status = "queued", message = "past due queued", dueAt = "2026-12-16T12:00:00Z"),
            )
        val upcoming = TodayRepository.upcomingReminders(jobs, now)
        assertEquals(listOf(2L, 3L), upcoming.map { it.id })
    }

    @Test
    fun loadsUseInjectedClockForPastDueReminders() =
        runBlocking {
            fun enqueueAdminCards() {
                harness.enqueueJson("me_overview.json")
                harness.enqueueJson("me_jobs.json")
                harness.enqueueJson("desktop_sessions.json")
                harness.enqueueJson("hive_live.json")
                harness.enqueueJson("me_feed.json")
            }

            enqueueAdminCards()
            val beforeDue = harness.todayRepository(now = { Instant.parse("2026-12-16T18:00:00Z") }).load("admin")
            assertEquals(listOf(42L, 43L), (beforeDue.reminders as Outcome.Ok).value.map { it.id })
            (0 until 5).forEach { harness.server.takeRequest() }

            // Fixture reminders are far in the future; move the injected clock past them to prove
            // the repository filters against the injected clock rather than wall time.
            enqueueAdminCards()
            val afterDue = harness.todayRepository(now = { Instant.parse("2100-01-01T00:00:00Z") }).load("admin")
            assertEquals(emptyList<Long>(), (afterDue.reminders as Outcome.Ok).value.map { it.id })
        }

    @Test
    fun cancellationFromClientFactoryIsRethrown() =
        runBlocking {
            val repository =
                TodayRepository(
                    clientFor = { throw CancellationException("cancelled") },
                    feedSource =
                        object : FeedSource {
                            override suspend fun latest(): Outcome<List<FeedItem>> = Outcome.Ok(emptyList())
                        },
                )
            try {
                repository.load("admin")
                fail("load() should rethrow CancellationException")
            } catch (_: CancellationException) {
                // expected
            }
        }
}
