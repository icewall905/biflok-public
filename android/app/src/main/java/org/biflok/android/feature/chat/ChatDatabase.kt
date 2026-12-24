package org.biflok.android.feature.chat

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.ForeignKey
import androidx.room.Index
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase

@Entity(tableName = "conversations")
data class ConversationEntity(
    @PrimaryKey val threadId: String,
    val conversationId: String? = null,
    val createdAt: Long,
    val updatedAt: Long,
)

@Entity(
    tableName = "messages",
    foreignKeys = [
        ForeignKey(
            entity = ConversationEntity::class,
            parentColumns = ["threadId"],
            childColumns = ["threadId"],
            onDelete = ForeignKey.CASCADE,
        ),
    ],
    indices = [Index("threadId")],
)
data class MessageEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val threadId: String,
    val role: String,
    val content: String,
    val imagesJson: String? = null,
    val traceId: Long? = null,
    val createdAt: Long,
)

@Dao
abstract class ChatDao {
    @Query("SELECT * FROM conversations ORDER BY updatedAt DESC LIMIT 1")
    abstract suspend fun lastConversation(): ConversationEntity?

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    abstract suspend fun insertConversation(conversation: ConversationEntity): Long

    @Query(
        "UPDATE conversations SET conversationId = :conversationId, updatedAt = :updatedAt WHERE threadId = :threadId",
    )
    abstract suspend fun updateConversation(
        threadId: String,
        conversationId: String?,
        updatedAt: Long,
    ): Int

    @Query("SELECT * FROM messages WHERE threadId = :threadId ORDER BY id ASC")
    abstract suspend fun messages(threadId: String): List<MessageEntity>

    @Insert
    abstract suspend fun insertMessage(message: MessageEntity): Long

    @Query("UPDATE messages SET content = :content WHERE id = :id")
    abstract suspend fun updateContent(
        id: Long,
        content: String,
    )

    @Query("UPDATE messages SET content = :content, traceId = :traceId WHERE id = :id")
    abstract suspend fun finishMessage(
        id: Long,
        content: String,
        traceId: Long?,
    )

    @Query("DELETE FROM messages WHERE id IN (:ids)")
    abstract suspend fun deleteMessages(ids: List<Long>)

    @Query("DELETE FROM messages")
    abstract suspend fun deleteAllMessages()

    @Query("DELETE FROM conversations")
    abstract suspend fun deleteAllConversations()
}

@Database(
    entities = [ConversationEntity::class, MessageEntity::class],
    version = 1,
    exportSchema = false,
)
abstract class ChatDatabase : RoomDatabase() {
    abstract fun chatDao(): ChatDao

    companion object {
        internal const val DATABASE_NAME = "biflok_chat.db"

        @Volatile
        private var instance: ChatDatabase? = null

        fun get(context: Context): ChatDatabase =
            instance ?: synchronized(this) {
                instance ?: buildDatabase(context).also { instance = it }
            }

        internal fun resetForTests() {
            synchronized(this) {
                instance?.close()
                instance = null
            }
        }

        private fun buildDatabase(context: Context): ChatDatabase {
            val builder =
                Room.databaseBuilder(
                    context.applicationContext,
                    ChatDatabase::class.java,
                    DATABASE_NAME,
                )
            return builder.fallbackToDestructiveMigration().build()
        }
    }
}
