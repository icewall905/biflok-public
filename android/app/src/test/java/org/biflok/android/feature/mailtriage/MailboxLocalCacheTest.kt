package org.biflok.android.feature.mailtriage

import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.decodeFromString
import org.biflok.android.core.json.BiflokJson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class MailboxLocalCacheTest {
    private lateinit var database: MailboxCacheDatabase
    private lateinit var cache: RoomMailboxLocalCache
    private var now = 0L

    @Before
    fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        database =
            Room
                .inMemoryDatabaseBuilder(context, MailboxCacheDatabase::class.java)
                .allowMainThreadQueries()
                .build()
        cache =
            RoomMailboxLocalCache(database.mailboxCacheDao()) {
                now += 1
                now
            }
    }

    @After
    fun tearDown() {
        database.close()
    }

    private inline fun <reified T> fixture(name: String): T = BiflokJson.decodeFromString(mailTriageFixture(name))

    @Test
    fun noOpCacheIsNotPersistentAndNeverStoresAnything() =
        runBlocking {
            assertFalse(NoMailboxLocalCache.persistent)
            NoMailboxLocalCache.saveAccounts(listOf(MailAccountDto(id = 4, label = "Personal")))
            NoMailboxLocalCache.saveFolders(4, listOf(MailFolderDto(name = "INBOX", special = "inbox")))
            NoMailboxLocalCache.saveSelection(CachedMailboxSelection(4, "INBOX", false))
            NoMailboxLocalCache.savePage(4, "INBOX", false, listOf(MailMessageSummaryDto(uid = 1)), null)
            NoMailboxLocalCache.appendPage(4, "INBOX", false, listOf(MailMessageSummaryDto(uid = 2)), null)
            NoMailboxLocalCache.clear()

            assertNull(NoMailboxLocalCache.loadAccounts())
            assertNull(NoMailboxLocalCache.loadFolders(4))
            assertNull(NoMailboxLocalCache.loadSelection())
            assertNull(NoMailboxLocalCache.loadPage(4, "INBOX", false))
        }

    @Test
    fun roundTripsAccountsFoldersSelectionAndPageWithNullableFieldsAndTriage() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders4 = fixture<List<MailFolderDto>>("mail_folders.json")
            val folders7 = listOf(MailFolderDto(name = "Work", display = "Work", special = null))
            val page = fixture<MailMessagesPageDto>("mail_messages_page.json")
            val selection = CachedMailboxSelection(accountId = 7L, folder = "Archive", unreadOnly = true)

            assertTrue(cache.persistent)
            cache.saveAccounts(accounts)
            cache.saveFolders(4, folders4)
            cache.saveFolders(7, folders7)
            cache.saveSelection(selection)
            cache.savePage(4, "INBOX", false, page.messages, page.nextOffset)

            // A second store wrapper over the same database reads the persisted rows.
            val reader = RoomMailboxLocalCache(database.mailboxCacheDao()) { 100L }
            assertEquals(accounts, reader.loadAccounts())
            assertEquals(folders4, reader.loadFolders(4))
            assertEquals(folders7, reader.loadFolders(7))
            assertEquals(selection, reader.loadSelection())
            val cachedPage = checkNotNull(reader.loadPage(4, "INBOX", false))
            assertEquals(page.messages, cachedPage.messages)
            assertEquals(3, cachedPage.nextOffset)
            assertEquals(checkNotNull(cache.loadPage(4, "INBOX", false)).savedAt, cachedPage.savedAt)
            assertTrue(cachedPage.savedAt > 0)
            // Nested triage and nullable fields survive the JSON round trip.
            val first = cachedPage.messages.first()
            assertEquals(101L, first.uid)
            assertEquals(9001L, first.triage?.itemId)
            assertEquals("important", first.triage?.decision)
            assertEquals(true, first.triage?.important)
            assertNull(cachedPage.messages.last().triage)
            assertNull(cachedPage.messages.last().fromName)
            assertNull(reader.loadPage(4, "INBOX", true))
        }

    @Test
    fun appendMergesDistinctUidsInOrderAndUpdatesOffset() =
        runBlocking {
            val first = fixture<MailMessagesPageDto>("mail_messages_page.json")
            val last = fixture<MailMessagesPageDto>("mail_messages_page_last.json")
            cache.savePage(4, "INBOX", false, first.messages, first.nextOffset)
            val firstSavedAt = checkNotNull(cache.loadPage(4, "INBOX", false)).savedAt

            cache.appendPage(4, "INBOX", false, listOf(first.messages.last()) + last.messages, last.nextOffset)

            val merged = checkNotNull(cache.loadPage(4, "INBOX", false))
            assertEquals(listOf(101L, 100L, 99L, 98L, 97L), merged.messages.map { it.uid })
            assertNull(merged.nextOffset)
            assertTrue(merged.savedAt > firstSavedAt)
            // Separate keys stay untouched.
            assertNull(cache.loadPage(4, "INBOX", true))
            assertNull(cache.loadPage(4, "Archive", false))
            assertNull(cache.loadPage(7, "INBOX", false))
        }

    @Test
    fun savePageReplacesTheKeyAndClearDeletesEverything() =
        runBlocking {
            val page = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.saveAccounts(listOf(MailAccountDto(id = 4, label = "Personal")))
            cache.saveFolders(4, listOf(MailFolderDto(name = "INBOX", special = "inbox")))
            cache.saveSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.savePage(4, "INBOX", false, page.messages, page.nextOffset)
            cache.savePage(4, "INBOX", true, page.messages.take(1), null)

            cache.savePage(4, "INBOX", false, page.messages.take(2), 2)
            val replaced = checkNotNull(cache.loadPage(4, "INBOX", false))
            assertEquals(listOf(101L, 100L), replaced.messages.map { it.uid })
            assertEquals(2, replaced.nextOffset)

            cache.clear()

            assertNull(cache.loadAccounts())
            assertNull(cache.loadFolders(4))
            assertNull(cache.loadSelection())
            assertNull(cache.loadPage(4, "INBOX", false))
            assertNull(cache.loadPage(4, "INBOX", true))
        }

    @Test
    fun unknownJsonKeysAreIgnoredAndCorruptRowsReadAsMissing() =
        runBlocking {
            val dao = database.mailboxCacheDao()
            val rawMessages =
                """[{"uid":5,"folder":"INBOX","subject":"Hello","unread":true,""" +
                    """"extra_future":"ignored","triage":{"item_id":7,"decision":"important","important":true,"new":1}}]"""
            dao.upsertPage(
                MailboxPageEntity(
                    accountId = 4,
                    folder = "INBOX",
                    unreadOnly = false,
                    messagesJson = rawMessages,
                    nextOffset = 9,
                    savedAt = 12L,
                ),
            )
            val loaded = checkNotNull(cache.loadPage(4, "INBOX", false))
            assertEquals(5L, loaded.messages.single().uid)
            assertEquals("Hello", loaded.messages.single().subject)
            assertEquals(
                "important",
                loaded.messages
                    .single()
                    .triage
                    ?.decision,
            )
            assertEquals(9, loaded.nextOffset)
            assertEquals(12L, loaded.savedAt)

            dao.upsertPage(
                MailboxPageEntity(
                    accountId = 4,
                    folder = "Broken",
                    unreadOnly = false,
                    messagesJson = "{not json",
                    nextOffset = null,
                    savedAt = 13L,
                ),
            )
            assertNull(cache.loadPage(4, "Broken", false))

            dao.upsertMeta(MailboxMetaEntity("accounts", "{broken", 14L))
            assertNull(cache.loadAccounts())
            dao.upsertMeta(MailboxMetaEntity("selection", """{"folder":"Archive"}""", 15L))
            assertNull(cache.loadSelection())

            // Reads still work after corrupt rows.
            cache.saveAccounts(listOf(MailAccountDto(id = 4, label = "Personal")))
            assertEquals(listOf(MailAccountDto(id = 4, label = "Personal")), cache.loadAccounts())
        }
}
