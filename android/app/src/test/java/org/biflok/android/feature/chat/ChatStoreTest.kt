package org.biflok.android.feature.chat

import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class ChatStoreTest {
    private lateinit var database: ChatDatabase
    private lateinit var store: ChatStore
    private var now = 0L

    @Before
    fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        database =
            Room
                .inMemoryDatabaseBuilder(context, ChatDatabase::class.java)
                .allowMainThreadQueries()
                .build()
        store =
            ChatStore(database.chatDao()) {
                now += 1
                now
            }
    }

    @After
    fun tearDown() {
        database.close()
    }

    @Test
    fun persistsConversationIdAndMessagesAndRestoresLastConversation() =
        runBlocking {
            store.ensureConversation("thread-1", "conv-abc123")
            val userId =
                store.addMessage(
                    threadId = "thread-1",
                    role = ChatRole.User,
                    content = "What is two plus two?",
                    images = listOf("data:image/jpeg;base64,AAAA"),
                )
            val assistantId = store.addMessage("thread-1", ChatRole.Assistant, "")
            store.updateMessageContent(assistantId, "Four")
            store.finishMessage(assistantId, "Four.", traceId = 42L)
            store.touchConversation("thread-1", "conv-abc123")

            val restored = checkNotNull(store.restoreLastConversation())
            assertEquals("thread-1", restored.threadId)
            assertEquals("conv-abc123", restored.conversationId)
            assertEquals(2, restored.messages.size)
            assertEquals(userId, restored.messages[0].id)
            assertEquals("user", restored.messages[0].role)
            assertEquals("What is two plus two?", restored.messages[0].content)
            assertEquals(listOf("data:image/jpeg;base64,AAAA"), restored.messages[0].images)
            assertEquals(assistantId, restored.messages[1].id)
            assertEquals("assistant", restored.messages[1].role)
            assertEquals("Four.", restored.messages[1].content)
            assertEquals(42L, restored.messages[1].traceId)
            assertTrue(restored.messages[1].images.isEmpty())
        }

    @Test
    fun updatingConversationKeepsItsMessages() =
        runBlocking {
            store.ensureConversation("thread-1", null)
            store.addMessage("thread-1", ChatRole.User, "What is two plus two?")
            store.ensureConversation("thread-1", "conv-abc123")
            store.touchConversation("thread-1", "conv-abc123")

            val restored = checkNotNull(store.restoreLastConversation())
            assertEquals("conv-abc123", restored.conversationId)
            assertEquals(1, restored.messages.size)
        }

    @Test
    fun deletingPendingMessagesRemovesFailedTurn() =
        runBlocking {
            store.ensureConversation("thread-1", "conv-abc123")
            val kept = store.addMessage("thread-1", ChatRole.User, "Hello")
            val userId = store.addMessage("thread-1", ChatRole.User, "What is two plus two?")
            val assistantId = store.addMessage("thread-1", ChatRole.Assistant, "")

            store.deleteMessages(listOf(userId, assistantId))

            val restored = checkNotNull(store.restoreLastConversation())
            assertEquals(listOf(kept), restored.messages.map { it.id })
        }

    @Test
    fun clearAllResetsConversationCacheAndNewConversationBecomesLatest() =
        runBlocking {
            store.ensureConversation("thread-1", "conv-1")
            store.addMessage("thread-1", ChatRole.User, "What is two plus two?")

            store.clearAll()
            assertNull(store.restoreLastConversation())

            store.ensureConversation("thread-2", "conv-2")
            val restored = checkNotNull(store.restoreLastConversation())
            assertEquals("thread-2", restored.threadId)
            assertEquals("conv-2", restored.conversationId)
            assertTrue(restored.messages.isEmpty())
        }
}
