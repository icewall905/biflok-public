package org.biflok.android.feature.teams

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class TeamsRepositoryTest {
    private lateinit var harness: TeamsTestHarness
    private lateinit var repository: TeamsRepository

    @Before
    fun setUp() {
        harness = TeamsTestHarness()
        repository = harness.repository()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun teamsParsesFixtureAndUsesTeamsEndpoint() =
        runBlocking {
            harness.enqueueFixture(200, "teams.json")

            val result = repository.teams() as Outcome.Ok
            val teams = result.value.teams

            assertEquals(2, teams.size)
            val first = teams.first()
            assertEquals("research-debate", first.id)
            assertEquals("Research debate", first.name)
            assertEquals("Debate", first.displayProtocol)
            assertEquals(2, first.rounds)
            assertEquals(1, first.rev)
            assertTrue(first.seeded)
            assertEquals(16, first.budget?.modelCalls)
            assertEquals(600, first.budget?.seconds)
            assertEquals(3, first.members.size)
            val scoutSideA = first.members.first()
            assertEquals("scout", scoutSideA.beeId)
            assertEquals("side_a", scoutSideA.role)
            assertEquals("Side A", scoutSideA.displayRole)
            assertEquals("Scout", scoutSideA.displayName)
            assertEquals("/avatars/scout.png", scoutSideA.avatar)
            assertEquals("argue for the strongest reading of the evidence", scoutSideA.displayStance)
            val second = teams[1]
            assertEquals("config-review", second.id)
            assertEquals("Red team", second.displayProtocol)
            assertEquals(3, second.rev)
            assertFalse(second.seeded)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/teams", request.url.encodedPath)
            assertEquals(harness.serverUrl(), repository.serverOrigin)
        }

    @Test
    fun teamDetailParsesFixtureAndUsesIdPath() =
        runBlocking {
            harness.enqueueFixture(200, "team.json")

            val result = repository.team("research-debate") as Outcome.Ok
            val team = result.value

            assertEquals("research-debate", team.id)
            assertEquals("Research debate", team.name)
            assertEquals(2, team.rev)
            assertTrue(team.seeded)
            assertEquals(
                "Researcher argues both readings of the evidence; " +
                    "Verifier judges which case is stronger and names what remains uncertain.",
                team.description,
            )
            assertEquals(listOf("Side A", "Side B", "Judge"), team.members.map { it.displayRole })
            assertEquals("Verifier", team.members.last().displayName)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/teams/research-debate", request.url.encodedPath)
        }

    @Test
    fun historyParsesRevisionsAndUsesHistoryPath() =
        runBlocking {
            harness.enqueueFixture(200, "team_history.json")

            val result = repository.history("research-debate") as Outcome.Ok
            val revisions = result.value.revisions

            assertEquals(2, revisions.size)
            assertEquals(listOf(2, 1), revisions.map { it.rev })
            assertEquals(listOf("update", "seed"), revisions.map { it.op })
            assertEquals(listOf("Updated", "Seeded"), revisions.map { it.displayOp })
            val updated = revisions.first()
            assertEquals("Hugo", updated.displayAuthor)
            assertEquals("console", updated.via)
            assertEquals("Sharpen the judge stance", updated.reason)
            assertEquals("2026-12-16T16:30:00Z", updated.createdAt)
            assertNotNull(updated.body)
            val seeded = revisions.last()
            assertEquals("agents", seeded.displayAuthor)
            assertEquals("migration", seeded.via)
            assertEquals("Seeded built-in team", seeded.reason)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/teams/research-debate/history", request.url.encodedPath)
        }

    @Test
    fun startPostsQuestionAndParsesRunIds() =
        runBlocking {
            harness.enqueueFixture(200, "team_start.json")

            val result = repository.start("research-debate", "Should we do it?") as Outcome.Ok
            assertEquals(77L, result.value.teamRunId)
            assertEquals(88L, result.value.threadId)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/hive/teams/research-debate/start", request.url.encodedPath)
            val body = parseBody(request)
            assertEquals(setOf("question"), body.keys)
            assertEquals(JsonPrimitive("Should we do it?"), body["question"])
        }

    @Test
    fun runParsesQueuedRunningAndDoneFixtures() =
        runBlocking {
            harness.enqueueFixture(200, "team_run_queued.json")
            val queued = (repository.run(77L) as Outcome.Ok).value
            assertEquals(77L, queued.run.id)
            assertEquals("research-debate", queued.run.teamId)
            assertEquals(2, queued.run.teamRev)
            assertEquals("hugo", queued.run.personKey)
            assertEquals("queued", queued.run.status)
            assertEquals(0, queued.run.round)
            assertEquals(88L, queued.threadId)
            assertEquals(88L, queued.run.threadId)
            assertTrue(queued.run.isLive)
            assertNull(queued.run.answer)
            assertNull(queued.run.dissent)
            assertNull(queued.run.statSummary)
            val queuedRequest = harness.takeRequest()
            assertEquals("GET", queuedRequest.method)
            assertEquals("/admin/api/hive/team-runs/77", queuedRequest.url.encodedPath)

            harness.enqueueFixture(200, "team_run_running.json")
            val running = (repository.run(77L) as Outcome.Ok).value
            assertEquals("running", running.run.status)
            assertEquals(1, running.run.round)
            assertTrue(running.run.isLive)

            harness.enqueueFixture(200, "team_run_done.json")
            val done = (repository.run(77L) as Outcome.Ok).value
            assertEquals("done", done.run.status)
            assertEquals(2, done.run.round)
            assertFalse(done.run.isLive)
            assertEquals(
                "**Replace it now.**\n\n- Repair costs are rising.\n- Spring delivery is uncertain.",
                done.run.displayAnswer,
            )
            assertEquals("Verifier notes that waiting could find a sale.", done.run.displayDissent)
            assertNotNull(done.run.stats["model_calls"])
            assertEquals("4 model calls · 3 posts", done.run.statSummary)
            assertEquals("2026-12-16T17:01:10Z", done.run.finishedAt)
        }

    @Test
    fun cancelPostsEmptyBodyAndParsesStatus() =
        runBlocking {
            harness.enqueueFixture(200, "team_run_cancel.json")

            val result = repository.cancel(77L) as Outcome.Ok
            assertEquals("cancelled", result.value.status)

            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/hive/team-runs/77/cancel", request.url.encodedPath)
            val body = parseBody(request)
            assertTrue(body.isEmpty())
        }

    @Test
    fun threadParsesTranscriptAndSendsLimit() =
        runBlocking {
            harness.enqueueFixture(200, "team_thread.json")

            val result = repository.thread(88L) as Outcome.Ok
            val posts = result.value.posts

            assertEquals(2, posts.size)
            val first = posts.first()
            assertEquals(501L, first.id)
            assertEquals("bee", first.author.kind)
            assertEquals("scout", first.author.ref)
            assertEquals("Scout", first.author.name)
            assertEquals("/avatars/scout.png", first.author.avatar)
            assertEquals("Side A: replacing now avoids **another repair**.", first.body)
            assertEquals("2026-12-16T17:00:20Z", first.createdAt)
            assertFalse(first.hidden)
            assertEquals("verifier", posts.last().author.ref)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/board/threads/88", request.url.encodedPath)
            assertEquals("200", request.url.queryParameter("limit"))
        }

    @Test
    fun errorResponsesMapToApiErrors() =
        runBlocking {
            harness.enqueueFixture(403, "error_403.json")
            assertEquals(
                Outcome.Err(ApiError.Forbidden("Only an administrator can manage teams")),
                repository.teams(),
            )

            harness.enqueueFixture(404, "error_404.json")
            assertEquals(
                Outcome.Err(ApiError.NotFound),
                repository.team("research-debate"),
            )

            harness.enqueueFixture(409, "error_409.json")
            val conflict = repository.start("research-debate", "Question?")
            assertTrue(conflict is Outcome.Err)
            val conflictError = (conflict as Outcome.Err).error
            assertTrue(conflictError is ApiError.Conflict)
            assertEquals(
                "Someone changed this since the page loaded. Reload and try again.",
                (conflictError as ApiError.Conflict).message,
            )
            assertNotNull(conflictError.detail)

            harness.enqueueFixture(422, "error_422.json")
            assertEquals(
                Outcome.Err(ApiError.Validation("Invalid request")),
                repository.start("research-debate", "Question?"),
            )

            harness.enqueueFixture(500, "error_500.json")
            assertEquals(
                Outcome.Err(ApiError.Server("Internal error", traceId = "12345")),
                repository.run(77L),
            )
        }

    @Test
    fun offlineConnectionMapsToOffline() =
        runBlocking {
            val offlineClient =
                ApiClient(
                    serverUrl = "http://127.0.0.1:1",
                    cookieJar = harness.cookieJar,
                    enableLogging = false,
                    retryDelayMillis = 1,
                )
            val offlineRepository = TeamsRepository(offlineClient)
            val result = offlineRepository.teams()
            assertEquals(Outcome.Err(ApiError.Offline), result)
        }

    private fun parseBody(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()) as JsonObject
}
