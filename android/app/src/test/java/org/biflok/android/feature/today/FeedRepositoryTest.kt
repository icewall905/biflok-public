package org.biflok.android.feature.today

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

class FeedRepositoryTest {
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
    fun latestParsesFixtureWithoutMovingCursor() =
        runBlocking {
            harness.enqueueJson("me_feed.json")

            val result = harness.repository().latest()

            val items = (result as Outcome.Ok).value
            assertEquals(6, items.size)
            assertEquals(
                FeedItem(
                    id = "research:42",
                    kind = "research_done",
                    title = "Research finished: heat pumps",
                    body = "The report on heat pump running costs is ready to read.",
                    at = "2026-12-16T14:29:00Z",
                    link = "biflok://research/42",
                ),
                items.first(),
            )
            assertNull(harness.cursorStore.readCursor())
            val request = harness.server.takeRequest()
            assertNull(request.url.queryParameter("after"))
            assertEquals("50", request.url.queryParameter("limit"))
        }

    @Test
    fun firstPollBaselinesCursorAndDoesNotNotifyOldItems() =
        runBlocking {
            harness.enqueueJson("me_feed.json")

            val outcome = harness.repository().pollNew()

            val poll = (outcome as Outcome.Ok).value
            assertTrue(poll.initial)
            assertEquals(emptyList<FeedItem>(), poll.newItems)
            assertEquals("2026-12-16T14:29:00Z", poll.cursor)
            assertEquals("2026-12-16T14:29:00Z", harness.cursorStore.readCursor())
            assertEquals(6, harness.cursorStore.readSeenIds().size)
            val request = harness.server.takeRequest()
            assertNull(request.url.queryParameter("after"))
        }

    @Test
    fun pollAfterCursorReturnsOnlyStrictlyNewerUnseenItems() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T13:55:00Z")
            harness.cursorStore.recordSeen(listOf("board:reply:7"))
            harness.enqueueRaw(
                """
                {
                  "items": [
                    {"id":"new:1","kind":"reminder","title":"New","body":"Fresh","at":"2026-12-16T14:30:00Z","link":"biflok://reminders"},
                    {"id":"old:2","kind":"reminder","title":"Old","body":"Old","at":"2026-12-16T13:00:00Z","link":null},
                    {"id":"same:3","kind":"reminder","title":"Same","body":"Edge","at":"2026-12-16T13:55:00Z","link":null},
                    {"id":"board:reply:7","kind":"board_reply","title":"Seen","body":"Seen","at":"2026-12-16T14:10:00Z","link":null},
                    {"id":"new:1","kind":"reminder","title":"Duplicate","body":"Dup","at":"2026-12-16T14:30:00Z","link":null}
                  ],
                  "cursor": "2026-12-16T14:30:00Z"
                }
                """.trimIndent(),
            )

            val poll = (harness.repository().pollNew() as Outcome.Ok).value

            assertEquals(listOf("new:1"), poll.newItems.map { it.id })
            assertEquals("2026-12-16T14:30:00Z", poll.cursor)
            assertEquals("2026-12-16T14:30:00Z", harness.cursorStore.readCursor())
            // Old items are still recorded as seen, but never reported as new.
            assertTrue(harness.cursorStore.readSeenIds().containsAll(listOf("old:2", "same:3", "new:1")))

            val request = harness.server.takeRequest()
            assertEquals("2026-12-16T13:55:00Z", request.url.queryParameter("after"))
            assertTrue(request.url.queryParameter("after")!!.contains("2026-12-16T13:55:00Z"))
        }

    @Test
    fun cursorNeverMovesBackwards() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T15:00:00Z")
            harness.enqueueRaw(
                """
                {
                  "items": [
                    {"id":"older:1","kind":"reminder","title":"Older","body":"Old","at":"2026-12-16T14:00:00Z","link":null}
                  ],
                  "cursor": "2026-12-16T14:00:00Z"
                }
                """.trimIndent(),
            )

            val poll = (harness.repository().pollNew() as Outcome.Ok).value

            assertEquals(emptyList<FeedItem>(), poll.newItems)
            assertEquals("2026-12-16T15:00:00Z", poll.cursor)
            assertEquals("2026-12-16T15:00:00Z", harness.cursorStore.readCursor())
        }

    @Test
    fun pollReturnsErrorWithoutAdvancingCursor() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T13:55:00Z")
            harness.enqueueError(500, "Database unavailable")

            val outcome = harness.repository().pollNew()

            assertEquals(Outcome.Err(ApiError.Server("Database unavailable")), outcome)
            assertEquals("2026-12-16T13:55:00Z", harness.cursorStore.readCursor())
        }

    @Test
    fun cancellationFromClientFactoryIsRethrown() =
        runBlocking {
            val repository =
                FeedRepository(
                    clientFor = { throw CancellationException("cancelled") },
                    cursorStore = harness.cursorStore,
                )
            try {
                repository.latest()
                fail("latest() should rethrow CancellationException")
            } catch (_: CancellationException) {
                // expected
            }
            try {
                repository.pollNew()
                fail("pollNew() should rethrow CancellationException")
            } catch (_: CancellationException) {
                // expected
            }
        }

    @Test
    fun cursorInstantParserHandlesZuluAndOffset() {
        assertNotNull(FeedRepository.parseCursorInstant("2026-12-16T14:29:00Z"))
        assertEquals(
            FeedRepository.parseCursorInstant("2026-12-16T15:29:00+01:00"),
            FeedRepository.parseCursorInstant("2026-12-16T14:29:00Z"),
        )
        assertNull(FeedRepository.parseCursorInstant("bad"))
    }
}
