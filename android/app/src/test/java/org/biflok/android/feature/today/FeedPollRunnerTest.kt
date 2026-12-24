package org.biflok.android.feature.today

import kotlinx.coroutines.runBlocking
import org.biflok.android.core.settings.NotificationToggles
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.time.Instant

private class RecordingNotifier(
    var permitted: Boolean = true,
    private val failIds: Set<String> = emptySet(),
) : FeedNotifier {
    val posted = mutableListOf<PlannedNotification>()

    override fun isPermitted(): Boolean = permitted

    override fun notify(
        itemId: String,
        notification: PlannedNotification,
    ): Boolean {
        if (!permitted) return false
        if (itemId in failIds) return false
        posted += notification
        return true
    }
}

class FeedPollRunnerTest {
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
    fun postsOneNotificationPerNewItemOnTheRightChannel() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T07:00:00Z")
            harness.enqueueJson("me_feed.json")
            val notifier = RecordingNotifier()

            val result = FeedPollRunner.poll(harness.repository(), harness.settings, notifier)

            assertTrue(result.success)
            assertFalse(result.retry)
            assertFalse(result.permissionMissing)
            assertEquals(6, result.planned)
            assertEquals(6, result.posted)
            assertEquals(6, notifier.posted.size)
            assertEquals(
                listOf(
                    FeedChannel.RESEARCH,
                    FeedChannel.MENTIONS,
                    FeedChannel.RUNS,
                    FeedChannel.RUNS,
                    FeedChannel.REMINDERS,
                    FeedChannel.REMINDERS,
                ),
                notifier.posted.map { it.channel },
            )
            assertEquals(
                listOf(
                    "biflok://research/42",
                    "biflok://board/thread/7",
                    "biflok://team-run/9",
                    "biflok://run/12",
                    "biflok://reminders",
                    "biflok://today",
                ),
                notifier.posted.map { it.uri },
            )
            assertEquals("2026-12-16T14:29:00Z", harness.cursorStore.readCursor())
        }

    @Test
    fun emptyInitialFeedBaselinesSoFirstNewItemNotifies() =
        runBlocking {
            val fixedNow = Instant.parse("2026-12-16T12:00:00Z")
            val repository = harness.repository { fixedNow }
            harness.enqueueRaw("""{"items":[],"cursor":null}""")
            val notifier = RecordingNotifier()

            val first = FeedPollRunner.poll(repository, harness.settings, notifier)
            assertTrue(first.success)
            assertEquals(0, first.posted)
            assertEquals(0, notifier.posted.size)
            assertEquals(fixedNow.toString(), harness.cursorStore.readCursor())

            harness.enqueueRaw(
                """
                {
                  "items": [
                    {"id":"research:99","kind":"research_done","title":"New research","body":"Ready","at":"2026-12-16T12:05:00Z","link":"biflok://research/99"}
                  ],
                  "cursor": "2026-12-16T12:05:00Z"
                }
                """.trimIndent(),
            )
            val second = FeedPollRunner.poll(repository, harness.settings, notifier)
            assertTrue(second.success)
            assertEquals(1, second.planned)
            assertEquals(1, second.posted)
            assertEquals(listOf("research:99"), notifier.posted.map { it.itemId })
            assertEquals(FeedChannel.RESEARCH, notifier.posted.single().channel)
            val firstRequest = harness.server.takeRequest()
            val secondRequest = harness.server.takeRequest()
            assertNull(firstRequest.url.queryParameter("after"))
            assertEquals(fixedNow.toString(), secondRequest.url.queryParameter("after"))
        }

    @Test
    fun postsMailAlertOnMailChannelAndRespectsMailToggle() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T07:00:00Z")
            harness.enqueueRaw(
                """
                {
                  "items": [
                    {"id":"mail:9001","kind":"mail_alert","title":"Mail from Ada","body":"Invoice ready","at":"2026-12-16T14:29:00Z","link":"biflok://mail-triage/items/9001"}
                  ],
                  "cursor": "2026-12-16T14:29:00Z"
                }
                """.trimIndent(),
            )
            val notifier = RecordingNotifier()

            val result = FeedPollRunner.poll(harness.repository(), harness.settings, notifier)

            assertTrue(result.success)
            assertEquals(1, result.planned)
            assertEquals(1, result.posted)
            val posted = notifier.posted.single()
            assertEquals("mail:9001", posted.itemId)
            assertEquals(FeedChannel.MAIL, posted.channel)
            assertEquals("Mail from Ada", posted.title)
            assertEquals("Invoice ready", posted.body)
            assertEquals("biflok://mail-triage/items/9001", posted.uri)

            harness.settings.setNotificationToggles(
                NotificationToggles(mail = false),
            )
            harness.cursorStore.saveCursor("2026-12-16T07:00:00Z")
            harness.enqueueRaw(
                """
                {
                  "items": [
                    {"id":"mail:9002","kind":"mail_alert","title":"Mail from Grace","body":"Contract ready","at":"2026-12-16T14:30:00Z","link":null}
                  ],
                  "cursor": "2026-12-16T14:30:00Z"
                }
                """.trimIndent(),
            )

            val suppressed = FeedPollRunner.poll(harness.repository(), harness.settings, notifier)

            assertTrue(suppressed.success)
            assertEquals(0, suppressed.planned)
            assertEquals(0, suppressed.posted)
            assertEquals(1, notifier.posted.size)
        }

    @Test
    fun respectsTogglesWhenPlanningWorkerNotifications() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T11:00:00Z")
            harness.settings.setNotificationToggles(
                org.biflok.android.core.settings.NotificationToggles(
                    desktop = true,
                    mentions = false,
                    research = false,
                    runs = true,
                    reminders = false,
                ),
            )
            harness.enqueueJson("me_feed.json")
            val notifier = RecordingNotifier()

            val result = FeedPollRunner.poll(harness.repository(), harness.settings, notifier)

            assertEquals(2, result.posted)
            assertEquals(
                listOf("team_run:9", "automation_run:12"),
                notifier.posted.map { it.itemId },
            )
            assertTrue(notifier.posted.all { it.channel == FeedChannel.RUNS })
        }

    @Test
    fun secondRunWithSameFeedIsIdempotent() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T07:00:00Z")
            harness.enqueueJson("me_feed.json")
            val notifier = RecordingNotifier()
            val repository = harness.repository()

            FeedPollRunner.poll(repository, harness.settings, notifier)
            assertEquals(6, notifier.posted.size)

            // Server returns the same items again (or overlapping items): nothing new is notified.
            harness.enqueueJson("me_feed.json")
            val second = FeedPollRunner.poll(repository, harness.settings, notifier)
            assertTrue(second.success)
            assertEquals(0, second.planned)
            assertEquals(6, notifier.posted.size)
        }

    @Test
    fun missingPermissionSkipsNotificationsWithoutCrashing() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T07:00:00Z")
            harness.enqueueJson("me_feed.json")
            val notifier = RecordingNotifier(permitted = false)

            val result = FeedPollRunner.poll(harness.repository(), harness.settings, notifier)

            assertTrue(result.success)
            assertTrue(result.permissionMissing)
            assertEquals(6, result.planned)
            assertEquals(0, result.posted)
            assertEquals(0, notifier.posted.size)
            // The cursor still advances so the items are not replayed later.
            assertEquals("2026-12-16T14:29:00Z", harness.cursorStore.readCursor())
        }

    @Test
    fun unauthorizedDoesNotRetryAndServerErrorRetries() =
        runBlocking {
            harness.cursorStore.saveCursor("2026-12-16T11:00:00Z")
            harness.enqueueError(401, "Sign in to continue")
            val unauthorized = FeedPollRunner.poll(harness.repository(), harness.settings, RecordingNotifier())
            assertFalse(unauthorized.success)
            assertFalse(unauthorized.retry)

            harness.enqueueError(500, "Database unavailable")
            val serverError = FeedPollRunner.poll(harness.repository(), harness.settings, RecordingNotifier())
            assertFalse(serverError.success)
            assertTrue(serverError.retry)
        }

    @Test
    fun normalizesPollIntervalToAllowedValues() {
        assertEquals(15, FeedWorker.normalizeIntervalMinutes(5))
        assertEquals(15, FeedWorker.normalizeIntervalMinutes(15))
        assertEquals(30, FeedWorker.normalizeIntervalMinutes(30))
        assertEquals(60, FeedWorker.normalizeIntervalMinutes(60))
        assertEquals(60, FeedWorker.normalizeIntervalMinutes(120))
    }
}
