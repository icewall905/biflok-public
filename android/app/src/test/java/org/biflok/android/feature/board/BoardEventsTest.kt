package org.biflok.android.feature.board

import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.take
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

class BoardEventsTest {
    private lateinit var harness: BoardTestHarness

    @Before
    fun setUp() {
        harness = BoardTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun parsesBoardPostedAndResetFrames() {
        val posted =
            parseBoardEvent(
                "board.posted",
                """{"id":"b-1","kind":"board.posted","at":"2026-12-16T10:00:00Z","data":{"thread_id":7,"post_id":42}}""",
            )
        assertEquals(BoardEvent.Posted(threadId = 7, postId = 42), posted)

        val bare = parseBoardEvent("board.posted", """{"thread_id":9,"post_id":3}""")
        assertEquals(BoardEvent.Posted(threadId = 9, postId = 3), bare)

        assertEquals(BoardEvent.Reset, parseBoardEvent("reset", "{}"))
        assertNull(parseBoardEvent("run.step", "{}"))
        assertNull(parseBoardEvent("board.posted", "not json"))
        assertNull(parseBoardEvent(null, "{}"))
    }

    @Test
    fun trailingDebounceCollapsesBurstsAndWaitsForSilence() =
        runTest {
            val events =
                flow {
                    emit(1)
                    kotlinx.coroutines.delay(800)
                    emit(2)
                    kotlinx.coroutines.delay(800)
                    emit(3)
                    kotlinx.coroutines.delay(1_500)
                }.debounceTrailing(1_000)

            val received = events.toList()

            assertEquals(listOf(3), received)
            assertEquals(3_100L, currentTime)
        }

    @Test
    fun trailingDebounceEmitsAfterEachQuietPeriod() =
        runTest {
            val events =
                flow {
                    emit("a")
                    kotlinx.coroutines.delay(1_200)
                    emit("b")
                    kotlinx.coroutines.delay(1_200)
                }.debounceTrailing(1_000)

            val received = events.toList()

            assertEquals(listOf("a", "b"), received)
            assertEquals(2_400L, currentTime)
        }

    @Test
    fun sseBoardPostedEventsTriggerOneDebouncedRefreshForTheThread() =
        runBlocking {
            harness.enqueueSse(
                listOf(
                    sseFrame("1", "board.posted", """{"id":"1","kind":"board.posted","data":{"thread_id":10,"post_id":1}}"""),
                    sseFrame("2", "board.posted", """{"id":"2","kind":"board.posted","data":{"thread_id":10,"post_id":2}}"""),
                    sseFrame("3", "board.posted", """{"id":"3","kind":"board.posted","data":{"thread_id":10,"post_id":3}}"""),
                ).joinToString(""),
            )
            val events =
                BoardEvents(
                    apiClient = harness.apiClient(),
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 100L,
                )

            val received =
                withTimeoutOrNull(600L) {
                    events.debouncedRefresh(threadId = 10).first()
                }

            assertEquals(BoardEvent.Posted(threadId = 10, postId = 3), received)
            val request = harness.takeRequest()
            assertEquals("/admin/api/hive/events", request.url.encodedPath)
            assertEquals("text/event-stream", request.headers["Accept"])
        }

    @Test
    fun sseIgnoresPostsFromOtherThreadsAndRefreshesOnReset() =
        runBlocking {
            harness.enqueueSse(
                listOf(
                    sseFrame("1", "board.posted", """{"id":"1","kind":"board.posted","data":{"thread_id":20,"post_id":1}}"""),
                    sseFrame("2", "reset", "{}"),
                ).joinToString(""),
            )
            val events =
                BoardEvents(
                    apiClient = harness.apiClient(),
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 50L,
                )

            val received =
                withTimeoutOrNull(1_000L) {
                    events.debouncedRefresh(threadId = 10).first()
                }

            assertEquals(BoardEvent.Reset, received)
        }

    @Test
    fun reconnectWithinStreamSendsLastEventId() =
        runBlocking {
            harness.enqueueSse(sseFrame("1", "board.posted", postedData(10, 1)))
            harness.enqueueSse(sseFrame("2", "board.posted", postedData(10, 2)))
            val events =
                BoardEvents(
                    apiClient = harness.apiClient(),
                    reconnectDelayMillis = 30L,
                    debounceMillis = 30L,
                )

            val received =
                withTimeoutOrNull(3_000L) {
                    events.debouncedRefresh(threadId = 10).take(2).toList()
                }

            assertEquals(
                listOf(
                    BoardEvent.Posted(threadId = 10, postId = 1),
                    BoardEvent.Posted(threadId = 10, postId = 2),
                ),
                received,
            )
            val firstRequest = harness.takeRequest()
            assertNull(firstRequest.headers["Last-Event-ID"])
            val reconnectRequest = harness.takeRequest()
            assertEquals("1", reconnectRequest.headers["Last-Event-ID"])
        }

    @Test
    fun restartAfterStopSendsLastEventIdAndEmitsReset() =
        runBlocking {
            harness.enqueueSse(sseFrame("5", "board.posted", postedData(10, 1)))
            val events =
                BoardEvents(
                    apiClient = harness.apiClient(),
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 80L,
                )

            val first =
                withTimeoutOrNull(1_000L) {
                    events.debouncedRefresh(threadId = 10).first()
                }
            assertEquals(BoardEvent.Posted(threadId = 10, postId = 1), first)
            val firstRequest = harness.takeRequest()
            assertNull(firstRequest.headers["Last-Event-ID"])
            assertEquals("5", events.lastSeenEventId())

            harness.enqueueSse("")
            val restarted =
                withTimeoutOrNull(1_000L) {
                    events.debouncedRefresh(threadId = 10).first()
                }
            assertEquals(BoardEvent.Reset, restarted)
            val restartedRequest = harness.takeRequest()
            assertEquals("5", restartedRequest.headers["Last-Event-ID"])
        }

    @Test
    fun restartCoalescesResetAndBurstIntoOneDebouncedRefresh() =
        runBlocking {
            harness.enqueueSse(sseFrame("1", "board.posted", postedData(10, 1)))
            val events =
                BoardEvents(
                    apiClient = harness.apiClient(),
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 150L,
                )

            val first =
                withTimeoutOrNull(1_500L) {
                    events.debouncedRefresh(threadId = 10).first()
                }
            assertEquals(BoardEvent.Posted(threadId = 10, postId = 1), first)
            harness.takeRequest()

            harness.enqueueSse(
                listOf(
                    sseFrame("2", "board.posted", postedData(10, 2)),
                    sseFrame("3", "board.posted", postedData(10, 3)),
                    sseFrame("4", "board.posted", postedData(10, 4)),
                ).joinToString(""),
            )
            val received = mutableListOf<BoardEvent>()
            val job = launch { events.debouncedRefresh(threadId = 10).collect { received += it } }
            withTimeout(2_000L) {
                while (received.isEmpty()) delay(10)
            }
            delay(200)
            job.cancelAndJoin()

            assertEquals(listOf(BoardEvent.Posted(threadId = 10, postId = 4)), received)
            val restartedRequest = harness.takeRequest()
            assertEquals("1", restartedRequest.headers["Last-Event-ID"])
        }

    private fun postedData(
        threadId: Int,
        postId: Int,
    ): String = """{"id":"$postId","kind":"board.posted","data":{"thread_id":$threadId,"post_id":$postId}}"""

    private fun sseFrame(
        id: String,
        event: String,
        data: String,
    ): String = "id: $id\nevent: $event\ndata: $data\n\n"
}
