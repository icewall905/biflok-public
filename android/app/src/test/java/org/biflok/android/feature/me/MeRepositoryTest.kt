package org.biflok.android.feature.me

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class MeRepositoryTest {
    private lateinit var harness: MeTestHarness
    private lateinit var repository: MeRepository

    @Before
    fun setUp() {
        harness = MeTestHarness()
        repository = harness.repository()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private fun bodyOf(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

    @Test
    fun listJobsUsesExactPathWithoutHistoryAndParsesFixture() =
        runBlocking {
            harness.enqueueFixture("jobs_upcoming.json")

            val jobs = (repository.listJobs() as Outcome.Ok).value

            assertEquals(listOf(50L, 51L, 52L, 53L), jobs.map { it.id })
            val first = jobs.first()
            assertEquals("reminder", first.kind)
            assertEquals("Call the dentist before noon.", first.message)
            assertEquals("queued", first.status)
            assertEquals("2026-12-16T18:30:00Z", first.dueAt)
            assertNull(first.notifyStatus)
            assertNull(first.deliveredAt)
            assertNull(first.acknowledgedAt)
            val leased = jobs[1]
            assertEquals("timer", leased.kind)
            assertEquals("leased", leased.status)
            assertEquals("pending", leased.notifyStatus)
            assertEquals("speaker_area", leased.notifyKind)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/me/jobs", request.url.encodedPath)
            assertNull(request.url.query)
        }

    @Test
    fun listJobsHistorySendsHistoryQueryAndParsesSnoozeFields() =
        runBlocking {
            harness.enqueueFixture("jobs_history.json")

            val jobs = (repository.listJobs(history = true) as Outcome.Ok).value

            assertEquals(listOf(41L, 42L, 43L, 44L), jobs.map { it.id })
            val delivered = jobs.first()
            assertEquals("delivered", delivered.status)
            assertEquals("sent", delivered.notifyStatus)
            assertEquals("ha_notify", delivered.notifyKind)
            assertEquals("2026-12-16T07:00:05Z", delivered.deliveredAt)
            assertNull(delivered.acknowledgedAt)
            assertNull(delivered.snoozedDueAt)
            assertEquals("2026-12-16T08:00:30Z", jobs[1].acknowledgedAt)
            assertEquals("2026-12-15T09:10:00Z", jobs[2].snoozedDueAt)
            assertEquals("queued", jobs[2].snoozedStatus)
            assertEquals("cancelled", jobs[3].status)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/me/jobs", request.url.encodedPath)
            assertEquals("true", request.url.queryParameter("history"))
        }

    @Test
    fun acknowledgePostsEmptyBodyAndParsesResponse() =
        runBlocking {
            harness.enqueueFixture("job_acknowledge.json")

            val result = (repository.acknowledgeJob(41) as Outcome.Ok).value

            assertEquals(41L, result.id)
            assertEquals("2026-12-16T09:00:00Z", result.acknowledgedAt)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/me/jobs/41/acknowledge", request.url.encodedPath)
            assertTrue(bodyOf(request).isEmpty())
        }

    @Test
    fun snoozePostsMinutesBodyAndParsesResponse() =
        runBlocking {
            harness.enqueueFixture("job_snooze.json")

            val result = (repository.snoozeJob(41) as Outcome.Ok).value

            assertEquals(45L, result.id)
            assertEquals("2026-12-16T09:15:00Z", result.dueAt)
            assertEquals("queued", result.status)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/me/jobs/41/snooze", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(setOf("minutes"), body.keys)
            assertEquals(JsonPrimitive(10), body["minutes"])

            harness.enqueueFixture("job_snooze_cancelled.json")
            val cancelled = (repository.snoozeJob(43, minutes = 30) as Outcome.Ok).value
            assertEquals("cancelled", cancelled.status)
            val second = harness.takeRequest()
            assertEquals("/admin/api/me/jobs/43/snooze", second.url.encodedPath)
            assertEquals(JsonPrimitive(30), bodyOf(second)["minutes"])
        }

    @Test
    fun listSchedulesParsesFixtureAndUsesSchedulesEndpoint() =
        runBlocking {
            harness.enqueueFixture("schedules.json")

            val schedules = (repository.listSchedules() as Outcome.Ok).value

            assertEquals(listOf(7L, 8L, 9L, 10L), schedules.map { it.id })
            val first = schedules.first()
            assertEquals("reminder", first.kind)
            assertEquals(false, first.calendarManaged)
            assertEquals("Bin day", first.title)
            assertEquals("Take out the bins.", first.message)
            assertEquals("FREQ=WEEKLY;BYDAY=TU;BYHOUR=7;BYMINUTE=0", first.rrule)
            assertEquals("every Tuesday at 07:00", first.repeats)
            assertEquals("2026-12-22T07:00:00+01:00", first.nextRunAt)
            assertEquals("phone", first.channel)
            assertNull(first.areaId)
            assertTrue(first.enabled)
            assertNull(first.pausedUntil)
            val calendar = schedules[2]
            assertTrue(calendar.calendarManaged)
            assertEquals("calendar_alarm", calendar.kind)
            assertEquals("2099-01-01T00:00:00+01:00", schedules[3].pausedUntil)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/me/schedules", request.url.encodedPath)
        }

    @Test
    fun pauseAndResumePostExactBodiesAndParseSchedules() =
        runBlocking {
            harness.enqueueFixture("schedule_pause.json")

            val paused = (repository.pauseSchedule(7) as Outcome.Ok).value
            assertEquals(7L, paused.id)
            assertEquals(false, paused.enabled)
            assertNull(paused.pausedUntil)

            val pauseRequest = harness.takeRequest()
            assertEquals("POST", pauseRequest.method)
            assertEquals("/admin/api/me/schedules/7/pause", pauseRequest.url.encodedPath)
            assertTrue(bodyOf(pauseRequest).isEmpty())

            harness.enqueueFixture("schedule_pause.json")
            repository.pauseSchedule(7, until = "2026-12-20T00:00:00Z")
            val untilRequest = harness.takeRequest()
            assertEquals("/admin/api/me/schedules/7/pause", untilRequest.url.encodedPath)
            assertEquals(JsonPrimitive("2026-12-20T00:00:00Z"), bodyOf(untilRequest)["until"])

            harness.enqueueFixture("schedule_resume.json")
            val resumed = (repository.resumeSchedule(8) as Outcome.Ok).value
            assertEquals(8L, resumed.id)
            assertEquals(true, resumed.enabled)
            assertNull(resumed.pausedUntil)

            val resumeRequest = harness.takeRequest()
            assertEquals("POST", resumeRequest.method)
            assertEquals("/admin/api/me/schedules/8/resume", resumeRequest.url.encodedPath)
            assertTrue(bodyOf(resumeRequest).isEmpty())
        }

    @Test
    fun listMemoriesSendsStatusQueryAndParsesEveryStatusFixture() =
        runBlocking {
            harness.enqueueFixture("memories_active.json")
            val active = (repository.listMemories("active") as Outcome.Ok).value
            assertEquals(listOf(101L, 102L), active.map { it.id })
            val first = active.first()
            assertEquals("preference", first.category)
            assertEquals("Prefers tea over coffee in the afternoon.", first.content)
            assertEquals("active", first.status)
            assertEquals(0.9, first.confidence ?: 0.0, 0.001)
            assertEquals("learned", first.source)
            assertEquals("a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d", first.sourceTurnId)
            assertEquals("private", first.sensitivity)
            assertEquals("2026-12-16T07:30:00Z", first.updatedAt)
            assertEquals(12L, first.turn)
            val activeRequest = harness.takeRequest()
            assertEquals("GET", activeRequest.method)
            assertEquals("/admin/api/me/memories", activeRequest.url.encodedPath)
            assertEquals("active", activeRequest.url.queryParameter("status"))

            harness.enqueueFixture("memories_pending.json")
            val pending = (repository.listMemories("pending") as Outcome.Ok).value
            assertEquals(listOf(301L, 302L), pending.map { it.id })
            assertEquals("pending", pending.first().status)
            assertEquals("pending", harness.takeRequest().url.queryParameter("status"))

            harness.enqueueFixture("memories_rejected.json")
            val rejected = (repository.listMemories("rejected") as Outcome.Ok).value
            assertEquals("rejected", rejected.single().status)
            assertEquals("rejected", harness.takeRequest().url.queryParameter("status"))

            harness.enqueueFixture("memories_forgotten.json")
            val forgotten = (repository.listMemories("forgotten") as Outcome.Ok).value
            assertEquals("forgotten", forgotten.single().status)
            assertEquals("forgotten", harness.takeRequest().url.queryParameter("status"))

            harness.enqueueFixture("memories_active.json")
            repository.listMemories()
            assertNull(harness.takeRequest().url.queryParameter("status"))
        }

    @Test
    fun changeMemoryPostsExactActionPathAndBody() =
        runBlocking {
            harness.enqueueFixture("memory_approve.json")
            val approved =
                (repository.changeMemory(MemoryAction.Approve, 301, "2026-12-16T08:15:00Z") as Outcome.Ok).value
            assertEquals(301L, approved.id)
            assertEquals("active", approved.status)
            val approveRequest = harness.takeRequest()
            assertEquals("POST", approveRequest.method)
            assertEquals("/admin/api/me/memories/approve", approveRequest.url.encodedPath)
            val approveBody = bodyOf(approveRequest)
            assertEquals(setOf("memory_id", "updated_at"), approveBody.keys)
            assertEquals(JsonPrimitive(301), approveBody["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T08:15:00Z"), approveBody["updated_at"])

            harness.enqueueFixture("memory_reject.json")
            val rejected =
                (repository.changeMemory(MemoryAction.Reject, 302, "2026-12-16T06:00:00Z") as Outcome.Ok).value
            assertEquals("rejected", rejected.status)
            val rejectRequest = harness.takeRequest()
            assertEquals("/admin/api/me/memories/reject", rejectRequest.url.encodedPath)
            assertEquals(JsonPrimitive(302), bodyOf(rejectRequest)["memory_id"])

            harness.enqueueFixture("memory_forget.json")
            val forgotten =
                (repository.changeMemory(MemoryAction.Forget, 101, "2026-12-16T07:30:00Z") as Outcome.Ok).value
            assertEquals(101L, forgotten.id)
            assertEquals("forgotten", forgotten.status)
            val forgetRequest = harness.takeRequest()
            assertEquals("/admin/api/me/memories/forget", forgetRequest.url.encodedPath)
            assertEquals(JsonPrimitive(101), bodyOf(forgetRequest)["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T07:30:00Z"), bodyOf(forgetRequest)["updated_at"])
        }

    @Test
    fun httpErrorsMapToApiErrors() =
        runBlocking {
            harness.enqueueFixture("error_403.json", code = 403)
            assertEquals(
                Outcome.Err(ApiError.Forbidden("You can only see your own pages.")),
                repository.listJobs(),
            )

            harness.enqueueFixture("error_404.json", code = 404)
            assertEquals(Outcome.Err(ApiError.NotFound), repository.acknowledgeJob(41))

            harness.enqueueFixture("error_409.json", code = 409)
            val conflict = repository.changeMemory(MemoryAction.Forget, 101, "2026-12-16T07:30:00Z") as Outcome.Err
            val conflictError = conflict.error as ApiError.Conflict
            assertEquals("Reload this memory before saving", conflictError.message)
            assertTrue(conflictError.detail != null)

            harness.enqueueFixture("error_422.json", code = 422)
            assertEquals(
                Outcome.Err(ApiError.Validation("Input should be less than or equal to 1440")),
                repository.snoozeJob(41, minutes = 2000),
            )

            harness.enqueueFixture("error_500.json", code = 500)
            assertEquals(
                Outcome.Err(ApiError.Server("Database unavailable", traceId = "7")),
                repository.listSchedules(),
            )
        }

    @Test
    fun offlineFailureMapsToOffline() =
        runBlocking {
            val offline = MeRepository(harness.apiClient(serverUrl = "http://127.0.0.1:1"))

            assertEquals(Outcome.Err(ApiError.Offline), offline.listJobs())
            assertEquals(Outcome.Err(ApiError.Offline), offline.listSchedules())
            assertEquals(Outcome.Err(ApiError.Offline), offline.listMemories("active"))
            assertEquals(Outcome.Err(ApiError.Offline), offline.acknowledgeJob(41))
            assertEquals(
                Outcome.Err(ApiError.Offline),
                offline.changeMemory(MemoryAction.Approve, 301, "2026-12-16T08:15:00Z"),
            )
        }
}
