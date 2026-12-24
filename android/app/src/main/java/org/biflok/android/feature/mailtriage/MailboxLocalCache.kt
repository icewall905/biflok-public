package org.biflok.android.feature.mailtriage

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json

/** One cached Browse page for an account/folder/unread selection. */
data class CachedMailboxPage(
    val messages: List<MailMessageSummaryDto>,
    val nextOffset: Int?,
    val savedAt: Long,
)

/** The last mailbox account/folder/unread selection the person had open. */
@Serializable
data class CachedMailboxSelection(
    val accountId: Long?,
    val folder: String,
    val unreadOnly: Boolean,
)

/**
 * On-device mailbox cache: accounts, folders per account, the last selection and Browse message
 * pages keyed by `(accountId, folder, unreadOnly)`. Only message summaries and triage are stored
 * (never bodies or attachments). [NoMailboxLocalCache] keeps the plain network-only flow.
 */
interface MailboxLocalCache {
    val persistent: Boolean

    suspend fun loadAccounts(): List<MailAccountDto>?

    suspend fun saveAccounts(accounts: List<MailAccountDto>)

    suspend fun loadFolders(accountId: Long): List<MailFolderDto>?

    suspend fun saveFolders(
        accountId: Long,
        folders: List<MailFolderDto>,
    )

    suspend fun loadSelection(): CachedMailboxSelection?

    suspend fun saveSelection(selection: CachedMailboxSelection)

    suspend fun loadPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
    ): CachedMailboxPage?

    suspend fun savePage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    )

    suspend fun appendPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    )

    suspend fun clear()
}

/** No-op cache for tests and the network-only default: every read is null, every write a no-op. */
object NoMailboxLocalCache : MailboxLocalCache {
    override val persistent: Boolean = false

    override suspend fun loadAccounts(): List<MailAccountDto>? = null

    override suspend fun saveAccounts(accounts: List<MailAccountDto>) = Unit

    override suspend fun loadFolders(accountId: Long): List<MailFolderDto>? = null

    override suspend fun saveFolders(
        accountId: Long,
        folders: List<MailFolderDto>,
    ) = Unit

    override suspend fun loadSelection(): CachedMailboxSelection? = null

    override suspend fun saveSelection(selection: CachedMailboxSelection) = Unit

    override suspend fun loadPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
    ): CachedMailboxPage? = null

    override suspend fun savePage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    ) = Unit

    override suspend fun appendPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    ) = Unit

    override suspend fun clear() = Unit
}

@Entity(
    tableName = "mailbox_pages",
    primaryKeys = ["accountId", "folder", "unreadOnly"],
)
data class MailboxPageEntity(
    val accountId: Long,
    val folder: String,
    val unreadOnly: Boolean,
    val messagesJson: String,
    val nextOffset: Int?,
    val savedAt: Long,
)

@Entity(tableName = "mailbox_meta")
data class MailboxMetaEntity(
    @PrimaryKey val key: String,
    val valueJson: String,
    val savedAt: Long,
)

@Dao
interface MailboxCacheDao {
    @Query(
        "SELECT * FROM mailbox_pages WHERE accountId = :accountId AND folder = :folder " +
            "AND unreadOnly = :unreadOnly LIMIT 1",
    )
    suspend fun page(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
    ): MailboxPageEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertPage(page: MailboxPageEntity)

    @Query("SELECT * FROM mailbox_meta WHERE `key` = :key LIMIT 1")
    suspend fun meta(key: String): MailboxMetaEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertMeta(meta: MailboxMetaEntity)

    @Query("DELETE FROM mailbox_pages")
    suspend fun deleteAllPages()

    @Query("DELETE FROM mailbox_meta")
    suspend fun deleteAllMeta()
}

@Database(
    entities = [MailboxPageEntity::class, MailboxMetaEntity::class],
    version = 1,
    exportSchema = false,
)
abstract class MailboxCacheDatabase : RoomDatabase() {
    abstract fun mailboxCacheDao(): MailboxCacheDao

    companion object {
        internal const val DATABASE_NAME = "biflok_mailbox_cache.db"

        @Volatile
        private var instance: MailboxCacheDatabase? = null

        fun get(context: Context): MailboxCacheDatabase =
            instance ?: synchronized(this) {
                instance ?: buildDatabase(context).also { instance = it }
            }

        private fun buildDatabase(context: Context): MailboxCacheDatabase =
            Room
                .databaseBuilder(context.applicationContext, MailboxCacheDatabase::class.java, DATABASE_NAME)
                .fallbackToDestructiveMigration()
                .build()
    }
}

/**
 * Room-backed [MailboxLocalCache]. All JSON and DAO work runs on [Dispatchers.IO]; read/parse and
 * write failures are swallowed (read returns null, write is a no-op) so the cache can never break
 * or fail the mailbox.
 */
class RoomMailboxLocalCache(
    private val dao: MailboxCacheDao,
    private val clock: () -> Long = System::currentTimeMillis,
) : MailboxLocalCache {
    constructor(
        context: Context,
        clock: () -> Long = System::currentTimeMillis,
    ) : this(MailboxCacheDatabase.get(context.applicationContext).mailboxCacheDao(), clock)

    override val persistent: Boolean = true

    private val json =
        Json {
            ignoreUnknownKeys = true
            encodeDefaults = true
        }

    private val writeMutex = Mutex()

    override suspend fun loadAccounts(): List<MailAccountDto>? =
        cacheCall(null) {
            withContext(Dispatchers.IO) {
                val row = dao.meta(KEY_ACCOUNTS) ?: return@withContext null
                json.decodeFromString(ListSerializer(MailAccountDto.serializer()), row.valueJson)
            }
        }

    override suspend fun saveAccounts(accounts: List<MailAccountDto>) {
        cacheCall(Unit) {
            withContext(Dispatchers.IO) {
                val encoded = json.encodeToString(ListSerializer(MailAccountDto.serializer()), accounts)
                writeMutex.withLock {
                    dao.upsertMeta(MailboxMetaEntity(KEY_ACCOUNTS, encoded, clock()))
                }
            }
        }
    }

    override suspend fun loadFolders(accountId: Long): List<MailFolderDto>? =
        cacheCall(null) {
            withContext(Dispatchers.IO) {
                val row = dao.meta(foldersKey(accountId)) ?: return@withContext null
                json.decodeFromString(ListSerializer(MailFolderDto.serializer()), row.valueJson)
            }
        }

    override suspend fun saveFolders(
        accountId: Long,
        folders: List<MailFolderDto>,
    ) {
        cacheCall(Unit) {
            withContext(Dispatchers.IO) {
                val encoded = json.encodeToString(ListSerializer(MailFolderDto.serializer()), folders)
                writeMutex.withLock {
                    dao.upsertMeta(MailboxMetaEntity(foldersKey(accountId), encoded, clock()))
                }
            }
        }
    }

    override suspend fun loadSelection(): CachedMailboxSelection? =
        cacheCall(null) {
            withContext(Dispatchers.IO) {
                val row = dao.meta(KEY_SELECTION) ?: return@withContext null
                json.decodeFromString(CachedMailboxSelection.serializer(), row.valueJson)
            }
        }

    override suspend fun saveSelection(selection: CachedMailboxSelection) {
        cacheCall(Unit) {
            withContext(Dispatchers.IO) {
                val encoded = json.encodeToString(CachedMailboxSelection.serializer(), selection)
                writeMutex.withLock {
                    dao.upsertMeta(MailboxMetaEntity(KEY_SELECTION, encoded, clock()))
                }
            }
        }
    }

    override suspend fun loadPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
    ): CachedMailboxPage? =
        cacheCall(null) {
            withContext(Dispatchers.IO) {
                val row = dao.page(accountId, folder, unreadOnly) ?: return@withContext null
                val messages =
                    json.decodeFromString(ListSerializer(MailMessageSummaryDto.serializer()), row.messagesJson)
                CachedMailboxPage(
                    messages = messages,
                    nextOffset = row.nextOffset,
                    savedAt = row.savedAt,
                )
            }
        }

    override suspend fun savePage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    ) {
        cacheCall(Unit) {
            withContext(Dispatchers.IO) {
                val encoded = json.encodeToString(ListSerializer(MailMessageSummaryDto.serializer()), messages)
                writeMutex.withLock {
                    dao.upsertPage(
                        MailboxPageEntity(
                            accountId = accountId,
                            folder = folder,
                            unreadOnly = unreadOnly,
                            messagesJson = encoded,
                            nextOffset = nextOffset,
                            savedAt = clock(),
                        ),
                    )
                }
            }
        }
    }

    override suspend fun appendPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    ) {
        cacheCall(Unit) {
            withContext(Dispatchers.IO) {
                writeMutex.withLock {
                    val existing = dao.page(accountId, folder, unreadOnly)
                    val merged =
                        if (existing == null) {
                            messages
                        } else {
                            val previous =
                                runCatching {
                                    json.decodeFromString(
                                        ListSerializer(MailMessageSummaryDto.serializer()),
                                        existing.messagesJson,
                                    )
                                }.getOrDefault(emptyList())
                            (previous + messages).distinctBy { it.uid }
                        }
                    val encoded = json.encodeToString(ListSerializer(MailMessageSummaryDto.serializer()), merged)
                    dao.upsertPage(
                        MailboxPageEntity(
                            accountId = accountId,
                            folder = folder,
                            unreadOnly = unreadOnly,
                            messagesJson = encoded,
                            nextOffset = nextOffset,
                            savedAt = clock(),
                        ),
                    )
                }
            }
        }
    }

    override suspend fun clear() {
        cacheCall(Unit) {
            withContext(Dispatchers.IO) {
                writeMutex.withLock {
                    dao.deleteAllPages()
                    dao.deleteAllMeta()
                }
            }
        }
    }

    private suspend fun <T> cacheCall(
        default: T,
        block: suspend () -> T,
    ): T =
        try {
            block()
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            default
        }

    companion object {
        private const val KEY_ACCOUNTS = "accounts"
        private const val KEY_SELECTION = "selection"

        private fun foldersKey(accountId: Long): String = "folders_$accountId"
    }
}
