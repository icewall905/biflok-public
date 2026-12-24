package org.biflok.android.feature.today

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.nio.file.Files

class FeedCursorStoreTest {
    private lateinit var directory: File
    private lateinit var scope: CoroutineScope

    @Before
    fun setUp() {
        directory = Files.createTempDirectory("biflok-cursor-test").toFile()
        scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    }

    @After
    fun tearDown() {
        scope.cancel()
        directory.deleteRecursively()
    }

    @Test
    fun cursorAndSeenIdsPersistAcrossRestart() =
        runBlocking {
            val file = File(directory, "feed.preferences_pb")
            val first = FeedCursorStore(newStore(file, scope))
            first.saveCursor("2026-12-16T14:29:00Z")
            first.recordSeen(listOf("research:42", "reminder:5"))

            // Simulate a new process opening the same file after the first store is closed.
            // cancel() returns before the first store lets go of the file; wait until it has.
            scope.coroutineContext[Job]!!.cancelAndJoin()
            val secondScope = CoroutineScope(Dispatchers.IO + SupervisorJob())
            try {
                val second = FeedCursorStore(newStore(file, secondScope))
                assertEquals("2026-12-16T14:29:00Z", second.readCursor())
                assertEquals(setOf("research:42", "reminder:5"), second.readSeenIds())
                second.clear()
                assertNull(second.readCursor())
                assertEquals(emptySet<String>(), second.readSeenIds())
            } finally {
                secondScope.cancel()
            }
        }

    @Test
    fun seenIdsAreBounded() =
        runBlocking {
            val store = FeedCursorStore(newStore(File(directory, "bounded.preferences_pb"), scope))
            // Server feed order is newest-first.
            store.recordSeen((700 downTo 1).map { "item:$it" })
            val seen = store.readSeenIds()
            assertEquals(FeedCursorStore.MAX_SEEN_IDS, seen.size)
            // Newest ids are kept.
            assertTrue("item:700" in seen)
            assertFalse("item:1" in seen)
        }

    @Test
    fun boundedSeenIdsKeepNewestBatchAcrossTwoPolls() =
        runBlocking {
            val store = FeedCursorStore(newStore(File(directory, "two-batches.preferences_pb"), scope))
            store.recordSeen((1..400).map { "old:$it" })
            store.recordSeen((1..400).map { "new:$it" })
            val seen = store.readSeenIds()
            assertEquals(FeedCursorStore.MAX_SEEN_IDS, seen.size)
            assertTrue((1..400).all { "new:$it" in seen })
            assertEquals(100, seen.count { it.startsWith("old:") })
        }

    private fun newStore(
        file: File,
        scope: CoroutineScope,
    ) = androidx.datastore.preferences.core.PreferenceDataStoreFactory.create(
        scope = scope,
        produceFile = { file },
    )
}
