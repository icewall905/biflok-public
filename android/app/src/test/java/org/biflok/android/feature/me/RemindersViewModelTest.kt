package org.biflok.android.feature.me

import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test

class RemindersViewModelTest {
    @get:Rule
    val mainDispatcherRule = MeMainDispatcherRule()

    private lateinit var harness: MeTestHarness

    @Before
    fun setUp() {
        harness = MeTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private suspend fun waitUntil(
        timeoutMillis: Long = 5_000L,
        condition: () -> Boolean,
    ) {
        withTimeout(timeoutMillis) {
            while (!condition()) delay(10L)
        }
    }

    private suspend fun enqueueInitial() {
        harness.enqueueFixture("jobs_upcoming.json")
        harness.enqueueFixture("jobs_history.json")
        harness.enqueueFixture("schedules.json")
    }

    private fun drainInitialRequests() {
        harness.takeRequest()
        harness.takeRequest()
        harness.takeRequest()
    }

    @Test
    fun initialLoadSplitsUpcomingAndDeliveredAndLoadsSchedules() =
        runBlocking {
            enqueueInitial()

            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }

            val state = viewModel.uiState.value
            assertNull(state.error)
            assertEquals(listOf(50L, 51L, 52L, 53L), state.upcoming.map { it.id })
            assertEquals(listOf(42L, 41L, 43L, 44L), state.delivered.map { it.id })
            assertEquals(listOf(7L, 8L, 9L, 10L), state.schedules.map { it.id })
            assertEquals("Take out the bins.", state.delivered[1].message)

            val jobsRequest = harness.takeRequest()
            assertEquals("GET", jobsRequest.method)
            assertEquals("/admin/api/me/jobs", jobsRequest.url.encodedPath)
            assertNull(jobsRequest.url.queryParameter("history"))
            val historyRequest = harness.takeRequest()
            assertEquals("GET", historyRequest.method)
            assertEquals("/admin/api/me/jobs", historyRequest.url.encodedPath)
            assertEquals("true", historyRequest.url.queryParameter("history"))
            val schedulesRequest = harness.takeRequest()
            assertEquals("GET", schedulesRequest.method)
            assertEquals("/admin/api/me/schedules", schedulesRequest.url.encodedPath)
        }

    @Test
    fun initialErrorShowsMessageAndRetryRecovers() =
        runBlocking {
            harness.enqueueFixture("error_500.json", code = 500)
            harness.enqueueFixture("error_500.json", code = 500)
            harness.enqueueFixture("error_500.json", code = 500)
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }

            val failed = viewModel.uiState.value
            assertEquals("Database unavailable", failed.error)
            assertTrue(failed.upcoming.isEmpty())
            assertTrue(failed.delivered.isEmpty())
            assertTrue(failed.schedules.isEmpty())

            enqueueInitial()
            viewModel.retry()
            waitUntil { viewModel.uiState.value.upcoming.size == 4 && viewModel.uiState.value.error == null }

            assertEquals(4, viewModel.uiState.value.delivered.size)
            assertEquals(4, viewModel.uiState.value.schedules.size)
            assertFalse(viewModel.uiState.value.refreshing)
        }

    @Test
    fun refreshFailureKeepsSnapshotAndShowsInlineError() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueFixture("error_500.json", code = 500)
            harness.enqueueFixture("error_500.json", code = 500)
            harness.enqueueFixture("error_500.json", code = 500)
            viewModel.refresh()
            waitUntil { !viewModel.uiState.value.refreshing && viewModel.uiState.value.error != null }

            val state = viewModel.uiState.value
            assertEquals("Database unavailable", state.error)
            assertEquals(4, state.upcoming.size)
            assertEquals(4, state.delivered.size)
            assertEquals(4, state.schedules.size)
        }

    @Test
    fun acknowledgeSendsRequestUpdatesJobAndShowsNotice() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueFixture("job_acknowledge.json")
            viewModel.acknowledge(41)
            waitUntil { viewModel.uiState.value.busyJobId == null && viewModel.uiState.value.notice != null }

            val state = viewModel.uiState.value
            assertEquals("Marked as received.", state.notice)
            assertNull(state.actionError)
            val acknowledged = state.delivered.first { it.id == 41L }
            assertEquals("2026-12-16T09:00:00Z", acknowledged.acknowledgedAt)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/me/jobs/41/acknowledge", request.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject
            assertTrue(body.isEmpty())
        }

    @Test
    fun snoozeSendsMinutesUpdatesJobAndShowsNotice() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueFixture("job_snooze.json")
            viewModel.snooze(41)
            waitUntil { viewModel.uiState.value.busyJobId == null && viewModel.uiState.value.notice != null }

            val state = viewModel.uiState.value
            assertEquals("Reminder snoozed.", state.notice)
            val snoozed = state.delivered.first { it.id == 41L }
            assertEquals("2026-12-16T09:15:00Z", snoozed.snoozedDueAt)
            assertEquals("queued", snoozed.snoozedStatus)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/me/jobs/41/snooze", request.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject
            assertEquals(JsonPrimitive(10), body["minutes"])

            harness.enqueueFixture("job_snooze_cancelled.json")
            viewModel.snooze(43)
            waitUntil {
                viewModel.uiState.value.busyJobId == null &&
                    viewModel.uiState.value.notice == "The previous snooze was cancelled."
            }
            val current = viewModel.uiState.value.delivered
            val cancelledJob = current.first { it.id == 43L }
            assertEquals("cancelled", cancelledJob.snoozedStatus)
        }

    @Test
    fun pauseAndResumeUpdateSchedulesAndShowNotice() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueFixture("schedule_pause.json")
            viewModel.pauseSchedule(7)
            waitUntil { viewModel.uiState.value.busyScheduleId == null && viewModel.uiState.value.notice != null }

            val pausedState = viewModel.uiState.value
            assertFalse(pausedState.schedules.first { it.id == 7L }.enabled)
            assertEquals(
                "Bin day is due Tuesday at 07:00, repeating every Tuesday at 07:00.",
                pausedState.notice,
            )
            val pauseRequest = harness.takeRequest()
            assertEquals("POST", pauseRequest.method)
            assertEquals("/admin/api/me/schedules/7/pause", pauseRequest.url.encodedPath)
            assertTrue(
                BiflokJson.parseToJsonElement(checkNotNull(pauseRequest.body).utf8()).jsonObject.isEmpty(),
            )

            harness.enqueueFixture("schedule_resume.json")
            viewModel.resumeSchedule(8)
            waitUntil {
                val state = viewModel.uiState.value
                state.busyScheduleId == null && state.notice?.startsWith("Pills is due") == true
            }

            val resumedState = viewModel.uiState.value
            assertTrue(resumedState.schedules.first { it.id == 8L }.enabled)
            val resumeRequest = harness.takeRequest()
            assertEquals("POST", resumeRequest.method)
            assertEquals("/admin/api/me/schedules/8/resume", resumeRequest.url.encodedPath)
            assertTrue(
                BiflokJson.parseToJsonElement(checkNotNull(resumeRequest.body).utf8()).jsonObject.isEmpty(),
            )
        }

    @Test
    fun actionErrorsShowMessageAndKeepState() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueFixture("error_422.json", code = 422)
            viewModel.snooze(41, minutes = 2000)
            waitUntil { viewModel.uiState.value.busyJobId == null && viewModel.uiState.value.actionError != null }

            val state = viewModel.uiState.value
            assertEquals("Input should be less than or equal to 1440", state.actionError)
            assertNull(state.notice)
            assertNull(state.delivered.first { it.id == 41L }.snoozedDueAt)

            harness.enqueueFixture("error_404.json", code = 404)
            viewModel.pauseSchedule(999)
            waitUntil { viewModel.uiState.value.busyScheduleId == null && viewModel.uiState.value.actionError == "Not found." }

            val current = viewModel.uiState.value
            assertNotNull(current.schedules)
            assertTrue(current.schedules.any { it.id == 7L && it.enabled })
        }

    @Test
    fun newReminderPreviewsTheTimeAndPostsMessageAndWhen() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueRaw(200, """{"at":"2026-12-19T07:00:00Z","echo":"tomorrow at 08:00","timezone":"Europe/Copenhagen"}""")
            viewModel.openDraft()
            viewModel.onDraftMessageChange("Water the plants")
            viewModel.onDraftWhenChange("tomorrow at 8")
            mainDispatcherRule.dispatcher.scheduler.advanceUntilIdle()
            waitUntil {
                viewModel.uiState.value.draft
                    ?.preview != null
            }
            assertEquals(
                "tomorrow at 08:00",
                viewModel.uiState.value.draft
                    ?.preview,
            )
            val parse = harness.takeRequest()
            assertEquals("/admin/api/me/parse-when", parse.url.encodedPath)
            assertEquals("tomorrow at 8", parse.url.queryParameter("text"))

            harness.enqueueRaw(
                201,
                """{"id":99,"title":"Water the plants","message":"Water the plants","echo":"Water the plants is due tomorrow at 08:00"}""",
            )
            viewModel.saveDraft()
            waitUntil { viewModel.uiState.value.draft == null }
            val create = harness.takeRequest()
            assertEquals("POST", create.method)
            assertEquals("/admin/api/me/schedules", create.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(checkNotNull(create.body).utf8()).jsonObject
            assertEquals(JsonPrimitive("Water the plants"), body["message"])
            assertEquals(JsonPrimitive("tomorrow at 8"), body["when"])
            assertNull(body["repeat"])
            val state = viewModel.uiState.value
            assertEquals(99L, state.schedules.first().id)
            assertEquals("Water the plants is due tomorrow at 08:00", state.notice)
        }

    @Test
    fun repeatingReminderSendsThePhraseAsRepeatAndItsFirstFiringAsWhen() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueRaw(
                200,
                """{"at":"2026-12-21T06:00:00+00:00","echo":"weekdays at 07:00","timezone":"Europe/Copenhagen","repeat":"every weekday at 7"}""",
            )
            viewModel.openDraft()
            viewModel.onDraftMessageChange("Vitamins")
            viewModel.onDraftWhenChange("every weekday at 7")
            mainDispatcherRule.dispatcher.scheduler.advanceUntilIdle()
            waitUntil {
                viewModel.uiState.value.draft
                    ?.previewAt != null
            }
            harness.takeRequest()

            harness.enqueueRaw(201, """{"id":100,"title":"Vitamins","message":"Vitamins"}""")
            viewModel.saveDraft()
            waitUntil { viewModel.uiState.value.draft == null }
            val body = BiflokJson.parseToJsonElement(checkNotNull(harness.takeRequest().body).utf8()).jsonObject
            assertEquals(JsonPrimitive("2026-12-21T06:00:00+00:00"), body["when"])
            assertEquals(JsonPrimitive("every weekday at 7"), body["repeat"])
        }

    @Test
    fun deleteScheduleRemovesItAfterTheServerAgrees() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueRaw(204, "")
            viewModel.deleteSchedule(7L)
            waitUntil { viewModel.uiState.value.busyScheduleId == null && viewModel.uiState.value.notice != null }
            val request = harness.takeRequest()
            assertEquals("DELETE", request.method)
            assertEquals("/admin/api/me/schedules/7", request.url.encodedPath)
            assertFalse(
                viewModel.uiState.value.schedules
                    .any { it.id == 7L },
            )
        }

    @Test
    fun failedDeleteKeepsTheScheduleAndShowsTheError() =
        runBlocking {
            enqueueInitial()
            val viewModel = RemindersViewModel(harness.repository())
            waitUntil { !viewModel.uiState.value.loading }
            drainInitialRequests()

            harness.enqueueRaw(409, """{"detail":"Manage this reminder in its connected calendar."}""")
            viewModel.deleteSchedule(7L)
            waitUntil { viewModel.uiState.value.actionError != null }
            assertTrue(
                viewModel.uiState.value.schedules
                    .any { it.id == 7L },
            )
        }
}
