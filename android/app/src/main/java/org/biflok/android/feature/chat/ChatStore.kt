package org.biflok.android.feature.chat

import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.serializer
import org.biflok.android.core.json.BiflokJson

data class StoredConversation(
    val threadId: String,
    val conversationId: String?,
    val messages: List<StoredMessage>,
    val createdAt: Long? = null,
)

data class StoredMessage(
    val id: Long,
    val role: String,
    val content: String,
    val images: List<String>,
    val traceId: Long?,
    val createdAt: Long? = null,
)

/** Room-backed cache of the current chat thread and its persisted conversation id. */
class ChatStore(
    private val dao: ChatDao,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    suspend fun restoreLastConversation(): StoredConversation? {
        val conversation = dao.lastConversation() ?: return null
        return StoredConversation(
            threadId = conversation.threadId,
            conversationId = conversation.conversationId,
            messages = dao.messages(conversation.threadId).map { it.toStoredMessage() },
            createdAt = conversation.createdAt,
        )
    }

    suspend fun ensureConversation(
        threadId: String,
        conversationId: String?,
        createdAt: Long? = null,
    ) {
        val now = clock()
        val inserted =
            dao.insertConversation(
                ConversationEntity(
                    threadId = threadId,
                    conversationId = conversationId,
                    createdAt = createdAt ?: now,
                    updatedAt = now,
                ),
            )
        if (inserted == -1L) {
            dao.updateConversation(threadId, conversationId, now)
        }
    }

    suspend fun touchConversation(
        threadId: String,
        conversationId: String?,
        existingCreatedAt: Long? = null,
    ) {
        val now = clock()
        val updated = dao.updateConversation(threadId, conversationId, now)
        if (updated == 0) {
            dao.insertConversation(
                ConversationEntity(
                    threadId = threadId,
                    conversationId = conversationId,
                    createdAt = existingCreatedAt ?: now,
                    updatedAt = now,
                ),
            )
        }
    }

    suspend fun addMessage(
        threadId: String,
        role: ChatRole,
        content: String,
        images: List<String> = emptyList(),
        traceId: Long? = null,
    ): Long =
        dao.insertMessage(
            MessageEntity(
                threadId = threadId,
                role = role.storageKey,
                content = content,
                imagesJson = encodeImages(images),
                traceId = traceId,
                createdAt = clock(),
            ),
        )

    suspend fun updateMessageContent(
        id: Long,
        content: String,
    ) {
        dao.updateContent(id, content)
    }

    suspend fun finishMessage(
        id: Long,
        content: String,
        traceId: Long?,
    ) {
        dao.finishMessage(id, content, traceId)
    }

    suspend fun deleteMessages(ids: List<Long>) {
        if (ids.isNotEmpty()) dao.deleteMessages(ids)
    }

    suspend fun clearAll() {
        dao.deleteAllMessages()
        dao.deleteAllConversations()
    }

    private fun MessageEntity.toStoredMessage(): StoredMessage =
        StoredMessage(
            id = id,
            role = role,
            content = content,
            images = decodeImages(imagesJson),
            traceId = traceId,
            createdAt = createdAt,
        )

    private fun encodeImages(images: List<String>): String? =
        if (images.isEmpty()) {
            null
        } else {
            BiflokJson.encodeToString(ListSerializer(String.serializer()), images)
        }

    private fun decodeImages(raw: String?): List<String> {
        if (raw.isNullOrBlank()) return emptyList()
        return runCatching {
            BiflokJson.decodeFromString(ListSerializer(String.serializer()), raw)
        }.getOrDefault(emptyList())
    }

    companion object {
        private val ChatRole.storageKey: String
            get() =
                when (this) {
                    ChatRole.User -> "user"
                    ChatRole.Assistant -> "assistant"
                }
    }
}
