package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.decodeFromString
import org.biflok.android.core.json.BiflokJson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.TimeUnit

private data class SavedCachePage(
    val accountId: Long,
    val folder: String,
    val unreadOnly: Boolean,
    val messages: List<MailMessageSummaryDto>,
    val nextOffset: Int?,
)

private class FakeMailboxLocalCache : MailboxLocalCache {
    override val persistent: Boolean = true

    private var accounts: List<MailAccountDto>? = null
    private val folders = mutableMapOf<Long, List<MailFolderDto>>()
    private var selection: CachedMailboxSelection? = null
    private val pages =
        mutableMapOf<Triple<Long, String, Boolean>, CachedMailboxPage>()
    private val savedPages = mutableListOf<SavedCachePage>()
    private val appendedPages = mutableListOf<SavedCachePage>()
    private val savedSelections = mutableListOf<CachedMailboxSelection>()
    private var clock = 0L

    var failReads = false
    var failWrites = false
    var clearCount = 0
        private set

    @Synchronized
    fun seedAccounts(accounts: List<MailAccountDto>) {
        this.accounts = accounts
    }

    @Synchronized
    fun seedFolders(
        accountId: Long,
        folders: List<MailFolderDto>,
    ) {
        this.folders[accountId] = folders
    }

    @Synchronized
    fun seedSelection(selection: CachedMailboxSelection) {
        this.selection = selection
    }

    @Synchronized
    fun seedPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        page: MailMessagesPageDto,
    ) {
        pages[Triple(accountId, folder, unreadOnly)] =
            CachedMailboxPage(page.messages, page.nextOffset, savedAt = ++clock)
    }

    @Synchronized
    fun seedPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    ) {
        pages[Triple(accountId, folder, unreadOnly)] = CachedMailboxPage(messages, nextOffset, savedAt = ++clock)
    }

    @Synchronized
    fun page(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
    ): CachedMailboxPage? = pages[Triple(accountId, folder, unreadOnly)]

    @Synchronized
    fun savedPagesSnapshot(): List<SavedCachePage> = savedPages.toList()

    @Synchronized
    fun appendedPagesSnapshot(): List<SavedCachePage> = appendedPages.toList()

    @Synchronized
    fun savedSelectionsSnapshot(): List<CachedMailboxSelection> = savedSelections.toList()

    override suspend fun loadAccounts(): List<MailAccountDto>? =
        synchronized(this) {
            if (failReads) error("accounts read failed")
            accounts
        }

    override suspend fun saveAccounts(accounts: List<MailAccountDto>) {
        synchronized(this) {
            if (failWrites) error("accounts write failed")
            this.accounts = accounts
        }
    }

    override suspend fun loadFolders(accountId: Long): List<MailFolderDto>? =
        synchronized(this) {
            if (failReads) error("folders read failed")
            folders[accountId]
        }

    override suspend fun saveFolders(
        accountId: Long,
        folders: List<MailFolderDto>,
    ) {
        synchronized(this) {
            if (failWrites) error("folders write failed")
            this.folders[accountId] = folders
        }
    }

    override suspend fun loadSelection(): CachedMailboxSelection? =
        synchronized(this) {
            if (failReads) error("selection read failed")
            selection
        }

    override suspend fun saveSelection(selection: CachedMailboxSelection) {
        synchronized(this) {
            if (failWrites) error("selection write failed")
            this.selection = selection
            savedSelections += selection
        }
    }

    override suspend fun loadPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
    ): CachedMailboxPage? =
        synchronized(this) {
            if (failReads) error("page read failed")
            pages[Triple(accountId, folder, unreadOnly)]
        }

    override suspend fun savePage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    ) {
        synchronized(this) {
            if (failWrites) error("page write failed")
            pages[Triple(accountId, folder, unreadOnly)] =
                CachedMailboxPage(messages, nextOffset, savedAt = ++clock)
            savedPages += SavedCachePage(accountId, folder, unreadOnly, messages, nextOffset)
        }
    }

    override suspend fun appendPage(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
    ) {
        synchronized(this) {
            if (failWrites) error("page append failed")
            val key = Triple(accountId, folder, unreadOnly)
            val existing = pages[key]
            val merged =
                if (existing == null) {
                    messages
                } else {
                    (existing.messages + messages).distinctBy { it.uid }
                }
            pages[key] = CachedMailboxPage(merged, nextOffset, savedAt = ++clock)
            appendedPages += SavedCachePage(accountId, folder, unreadOnly, messages, nextOffset)
        }
    }

    override suspend fun clear() {
        synchronized(this) {
            accounts = null
            folders.clear()
            selection = null
            pages.clear()
            savedPages.clear()
            appendedPages.clear()
            savedSelections.clear()
            clearCount += 1
        }
    }
}

class MailboxViewModelCacheTest {
    private lateinit var harness: MailTriageTestHarness
    private lateinit var cache: FakeMailboxLocalCache

    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    @Before
    fun setUp() {
        harness = MailTriageTestHarness()
        cache = FakeMailboxLocalCache()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    private inline fun <reified T> fixture(name: String): T = BiflokJson.decodeFromString(mailTriageFixture(name))

    private fun singlePage(
        uid: Long,
        nextOffset: Int? = null,
    ): MailMessagesPageDto =
        MailMessagesPageDto(
            messages =
                listOf(
                    MailMessageSummaryDto(
                        uid = uid,
                        folder = "INBOX",
                        date = "2026-12-19T11:57:30Z",
                        fromName = "Sender $uid",
                        fromAddr = "sender$uid@example.net",
                        subject = "Cached $uid",
                        unread = true,
                    ),
                ),
            nextOffset = nextOffset,
        )

    private fun awaitUntil(
        timeoutMillis: Long = 5_000,
        condition: () -> Boolean,
    ) {
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMillis)
        while (!condition()) {
            check(System.nanoTime() < deadline) { "condition not met within $timeoutMillis ms" }
            Thread.sleep(10)
        }
    }

    private fun MailboxViewModel.awaitSettled() =
        awaitUntil {
            val state = uiState.value
            !state.loading && !state.refreshing && !state.loadingMore
        }

    @Test
    fun cachedSnapshotShowsBeforeSlowLiveAndLiveReplacesAndSaves() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            val cached = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(4, folders)
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, cached)
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page_last.json"), 1_200)

            val vm = MailboxViewModel(harness.repository(), cache)
            awaitUntil {
                val state = vm.uiState.value
                !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(101L, 100L, 99L)
            }
            val instant = vm.uiState.value
            assertEquals(2, instant.accounts.size)
            assertEquals(7, instant.folders.size)
            assertEquals(4L, instant.selectedAccountId)
            assertEquals("INBOX", instant.selectedFolder)
            assertFalse(instant.loading)
            assertTrue(instant.refreshing)
            assertNull(instant.error)
            assertEquals(3, instant.nextOffset)

            vm.awaitSettled()
            val settled = vm.uiState.value
            assertFalse(settled.loading)
            assertFalse(settled.refreshing)
            assertNull(settled.error)
            assertEquals(listOf(98L, 97L), settled.messages.map { it.uid })
            assertNull(settled.nextOffset)

            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertEquals("0", request.url.queryParameter("offset"))
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
            val saved = cache.savedPagesSnapshot()
            assertEquals(1, saved.size)
            assertEquals(listOf(98L, 97L), saved.last().messages.map { it.uid })
            assertNull(saved.last().nextOffset)
        }

    @Test
    fun bootstrapShowsServerCachedPageSavesThenLiveRefreshUpdates() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page_last.json"), 1_200)

            val vm = MailboxViewModel(harness.repository(), cache)
            awaitUntil {
                val state = vm.uiState.value
                !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(101L, 100L, 99L)
            }
            val instant = vm.uiState.value
            assertEquals(4L, instant.selectedAccountId)
            assertEquals("INBOX", instant.selectedFolder)
            assertNull(instant.error)
            assertEquals(3, instant.nextOffset)
            val savedDuring = cache.savedPagesSnapshot()
            assertEquals(1, savedDuring.size)
            assertEquals(listOf(101L, 100L, 99L), savedDuring.single().messages.map { it.uid })

            vm.awaitSettled()
            val settled = vm.uiState.value
            assertEquals(listOf(98L, 97L), settled.messages.map { it.uid })
            assertNull(settled.error)
            val paths = List(4) { harness.takeRequest().url.encodedPath }
            assertEquals(
                listOf(
                    "/admin/api/mail/accounts",
                    "/admin/api/mail/accounts/4/folders",
                    "/admin/api/mail/accounts/4/messages/cached",
                    "/admin/api/mail/accounts/4/messages",
                ),
                paths,
            )
            val saved = cache.savedPagesSnapshot()
            assertEquals(2, saved.size)
            assertEquals(listOf(98L, 97L), saved.last().messages.map { it.uid })
            assertNull(saved.last().nextOffset)
            assertTrue(cache.savedSelectionsSnapshot().contains(CachedMailboxSelection(4, "INBOX", false)))
        }

    @Test
    fun bootstrapEmptyServerCacheFallsBackToLiveWithLoading() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueJson(200, """{"messages":[],"next_offset":null}""")
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page.json"), 800)

            val vm = MailboxViewModel(harness.repository(), cache)
            awaitUntil { harness.server.requestCount >= 4 }
            val loading = vm.uiState.value
            assertTrue(loading.loading)
            assertFalse(loading.refreshing)
            assertTrue(loading.messages.isEmpty())
            assertNull(loading.error)

            vm.awaitSettled()
            val settled = vm.uiState.value
            assertEquals(listOf(101L, 100L, 99L), settled.messages.map { it.uid })
            assertNull(settled.error)
            val paths = List(4) { harness.takeRequest().url.encodedPath }
            assertEquals(
                listOf(
                    "/admin/api/mail/accounts",
                    "/admin/api/mail/accounts/4/folders",
                    "/admin/api/mail/accounts/4/messages/cached",
                    "/admin/api/mail/accounts/4/messages",
                ),
                paths,
            )
            // The empty server-cached answer is not saved; only the live page is.
            val saved = cache.savedPagesSnapshot()
            assertEquals(1, saved.size)
            assertEquals(listOf(101L, 100L, 99L), saved.single().messages.map { it.uid })
        }

    @Test
    fun bootstrapServerCacheErrorFallsBackToLive() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueJson(500, """{"detail":"cache offline"}""")
            harness.enqueueFixture("mail_messages_page.json")

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            val state = vm.uiState.value
            assertFalse(state.loading)
            assertFalse(state.refreshing)
            assertNull(state.error)
            assertEquals(listOf(101L, 100L, 99L), state.messages.map { it.uid })
            val paths = List(4) { harness.takeRequest().url.encodedPath }
            assertEquals(
                listOf(
                    "/admin/api/mail/accounts",
                    "/admin/api/mail/accounts/4/folders",
                    "/admin/api/mail/accounts/4/messages/cached",
                    "/admin/api/mail/accounts/4/messages",
                ),
                paths,
            )
            assertEquals(1, cache.savedPagesSnapshot().size)
        }

    @Test
    fun liveRefreshFailureKeepsCachedRowsAndInlineError() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            val cached = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(4, folders)
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, cached)
            harness.enqueueJson(500, """{"detail":"boom"}""")

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            val state = vm.uiState.value
            assertFalse(state.loading)
            assertFalse(state.refreshing)
            assertEquals("boom", state.error)
            assertEquals(listOf(101L, 100L, 99L), state.messages.map { it.uid })
            assertEquals(3, state.nextOffset)
            assertTrue(cache.savedPagesSnapshot().isEmpty())
        }

    @Test
    fun bootstrapLiveFailureKeepsServerCachedRowsAndInlineError() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueJson(500, """{"detail":"imap down"}""")

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            val state = vm.uiState.value
            assertFalse(state.loading)
            assertFalse(state.refreshing)
            assertEquals("imap down", state.error)
            assertEquals(listOf(101L, 100L, 99L), state.messages.map { it.uid })
            assertEquals(3, state.nextOffset)
            assertEquals(1, cache.savedPagesSnapshot().size)
        }

    @Test
    fun pullRefreshCallsLiveAndUpdatesCache() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            val cached = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(4, folders)
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, cached)
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page_last.json"), 800)

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            assertEquals(
                "/admin/api/mail/accounts/4/messages",
                harness.takeRequest().url.encodedPath,
            )

            vm.refresh()
            awaitUntil {
                val state = vm.uiState.value
                state.refreshing &&
                    !state.loading &&
                    state.messages.map { it.uid } == listOf(101L, 100L, 99L)
            }
            vm.awaitSettled()
            assertEquals(
                listOf(98L, 97L),
                vm.uiState.value.messages
                    .map { it.uid },
            )
            val refreshRequest = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", refreshRequest.url.encodedPath)
            assertEquals("INBOX", refreshRequest.url.queryParameter("folder"))
            assertEquals("0", refreshRequest.url.queryParameter("offset"))
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
            val saved = cache.savedPagesSnapshot()
            assertEquals(2, saved.size)
            assertEquals(listOf(98L, 97L), saved.last().messages.map { it.uid })
            assertNull(saved.last().nextOffset)
        }

    @Test
    fun loadMoreInBrowseCallsLiveWithOffsetAndAppendsCache() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            val cached = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(4, folders)
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, cached)
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page_last.json")

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            harness.takeRequest()

            vm.loadMore()
            awaitUntil {
                val state = vm.uiState.value
                !state.loadingMore && state.messages.size == 5
            }
            val state = vm.uiState.value
            assertEquals(listOf(101L, 100L, 99L, 98L, 97L), state.messages.map { it.uid })
            assertNull(state.nextOffset)
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", request.url.encodedPath)
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertEquals("3", request.url.queryParameter("offset"))
            assertNull(request.url.queryParameter("unread"))
            val appended = cache.appendedPagesSnapshot()
            assertEquals(1, appended.size)
            assertEquals(4L, appended.single().accountId)
            assertEquals("INBOX", appended.single().folder)
            assertFalse(appended.single().unreadOnly)
            assertEquals(listOf(98L, 97L), appended.single().messages.map { it.uid })
            assertNull(appended.single().nextOffset)
            val stored = checkNotNull(cache.page(4, "INBOX", false))
            assertEquals(listOf(101L, 100L, 99L, 98L, 97L), stored.messages.map { it.uid })
            assertNull(stored.nextOffset)
        }

    @Test
    fun restoresLastSelectionAndShowsItsCachedPage() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(7, folders)
            cache.seedSelection(CachedMailboxSelection(7, "Archive", true))
            cache.seedPage(7, "Archive", true, singlePage(uid = 70, nextOffset = 5).messages, 5)
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page_last.json"), 800)

            val vm = MailboxViewModel(harness.repository(), cache)
            awaitUntil {
                val state = vm.uiState.value
                !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(70L)
            }
            val instant = vm.uiState.value
            assertEquals(7L, instant.selectedAccountId)
            assertEquals("Archive", instant.selectedFolder)
            assertTrue(instant.unreadOnly)
            assertEquals(7, instant.folders.size)
            assertEquals(5, instant.nextOffset)

            vm.awaitSettled()
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/7/messages", request.url.encodedPath)
            assertEquals("Archive", request.url.queryParameter("folder"))
            assertEquals("true", request.url.queryParameter("unread"))
            assertEquals("0", request.url.queryParameter("offset"))
            assertTrue(cache.savedSelectionsSnapshot().contains(CachedMailboxSelection(7, "Archive", true)))
            val saved = cache.savedPagesSnapshot().last()
            assertEquals(7L, saved.accountId)
            assertEquals("Archive", saved.folder)
            assertTrue(saved.unreadOnly)
        }

    @Test
    fun selectionChangesUseSeparateCacheKeysAndSaveSelection() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            val inboxPage = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(4, folders)
            cache.seedFolders(7, folders)
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, inboxPage)
            cache.seedPage(4, "Archive", false, singlePage(uid = 50))
            cache.seedPage(4, "Archive", true, singlePage(uid = 51))
            cache.seedPage(4, "INBOX", true, singlePage(uid = 52))
            cache.seedPage(7, "INBOX", true, singlePage(uid = 53))

            // Initial + one live answer per selection change, each delayed so the cached
            // snapshot is observable first.
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page.json"), 400)
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page_last.json"), 400)
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page.json"), 400)
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page_last.json"), 400)

            val vm = MailboxViewModel(harness.repository(), cache)
            awaitUntil {
                val state = vm.uiState.value
                !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(101L, 100L, 99L)
            }
            vm.awaitSettled()
            assertEquals("/admin/api/mail/accounts/4/messages", harness.takeRequest().url.encodedPath)

            vm.selectFolder("Archive")
            awaitUntil {
                val state = vm.uiState.value
                state.selectedFolder == "Archive" &&
                    !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(50L)
            }
            vm.awaitSettled()
            val archiveRequest = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", archiveRequest.url.encodedPath)
            assertEquals("Archive", archiveRequest.url.queryParameter("folder"))
            assertNull(archiveRequest.url.queryParameter("unread"))

            vm.setUnreadOnly(true)
            awaitUntil {
                val state = vm.uiState.value
                state.unreadOnly &&
                    !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(51L)
            }
            vm.awaitSettled()
            val unreadRequest = harness.takeRequest()
            assertEquals("Archive", unreadRequest.url.queryParameter("folder"))
            assertEquals("true", unreadRequest.url.queryParameter("unread"))

            vm.selectAccount(7L)
            awaitUntil {
                val state = vm.uiState.value
                state.selectedAccountId == 7L &&
                    !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(53L)
            }
            val accountInstant = vm.uiState.value
            assertEquals("INBOX", accountInstant.selectedFolder)
            assertTrue(accountInstant.unreadOnly)
            assertEquals(7, accountInstant.folders.size)
            vm.awaitSettled()
            val accountRequest = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/7/messages", accountRequest.url.encodedPath)
            assertEquals("INBOX", accountRequest.url.queryParameter("folder"))
            assertEquals("true", accountRequest.url.queryParameter("unread"))

            val savedSelections = cache.savedSelectionsSnapshot()
            assertTrue(savedSelections.contains(CachedMailboxSelection(4, "INBOX", false)))
            assertTrue(savedSelections.contains(CachedMailboxSelection(4, "Archive", false)))
            assertTrue(savedSelections.contains(CachedMailboxSelection(4, "Archive", true)))
            assertEquals(CachedMailboxSelection(7, "INBOX", true), savedSelections.last())
        }

    @Test
    fun cacheReadAndWriteFailuresAreTolerated() =
        runBlocking {
            cache.failReads = true
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page_last.json")

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            val state = vm.uiState.value
            assertNull(state.error)
            assertEquals(2, state.accounts.size)
            assertEquals(7, state.folders.size)
            assertEquals(listOf(98L, 97L), state.messages.map { it.uid })
            val paths = List(4) { harness.takeRequest().url.encodedPath }
            assertEquals(
                listOf(
                    "/admin/api/mail/accounts",
                    "/admin/api/mail/accounts/4/folders",
                    "/admin/api/mail/accounts/4/messages/cached",
                    "/admin/api/mail/accounts/4/messages",
                ),
                paths,
            )
        }

    @Test
    fun cacheWriteFailuresDoNotBreakLiveRefresh() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            val cached = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(4, folders)
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, cached)
            cache.failWrites = true
            harness.enqueueFixture("mail_messages_page_last.json")

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            val state = vm.uiState.value
            assertNull(state.error)
            assertFalse(state.loading)
            assertFalse(state.refreshing)
            assertEquals(listOf(98L, 97L), state.messages.map { it.uid })
        }

    @Test
    fun cacheClearRemovesSeededData() =
        runBlocking {
            cache.seedAccounts(fixture("mail_accounts.json"))
            cache.seedFolders(4, fixture("mail_folders.json"))
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, fixture<MailMessagesPageDto>("mail_messages_page.json"))

            cache.clear()

            assertEquals(1, cache.clearCount)
            assertNull(cache.loadAccounts())
            assertNull(cache.loadFolders(4))
            assertNull(cache.loadSelection())
            assertNull(cache.loadPage(4, "INBOX", false))
        }

    @Test
    fun searchFlowsStayUnchangedAndClearingBackToBrowseUsesCacheFirst() =
        runBlocking {
            val accounts = fixture<List<MailAccountDto>>("mail_accounts.json")
            val folders = fixture<List<MailFolderDto>>("mail_folders.json")
            val cached = fixture<MailMessagesPageDto>("mail_messages_page.json")
            cache.seedAccounts(accounts)
            cache.seedFolders(4, folders)
            cache.seedSelection(CachedMailboxSelection(4, "INBOX", false))
            cache.seedPage(4, "INBOX", false, cached)
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page_last.json"), 600)

            val vm = MailboxViewModel(harness.repository(), cache)
            vm.awaitSettled()
            assertEquals("/admin/api/mail/accounts/4/messages", harness.takeRequest().url.encodedPath)
            val savedAfterBrowse = cache.savedPagesSnapshot().size

            vm.setSearchText("lunch")
            vm.awaitSettled()
            val cachedSearch = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", cachedSearch.url.encodedPath)
            assertEquals("lunch", cachedSearch.url.queryParameter("q"))
            assertEquals(savedAfterBrowse, cache.savedPagesSnapshot().size)

            vm.submitSearch()
            vm.awaitSettled()
            val serverSearch = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", serverSearch.url.encodedPath)
            assertEquals("lunch", serverSearch.url.queryParameter("q"))
            assertEquals(savedAfterBrowse, cache.savedPagesSnapshot().size)

            vm.setSearchText("")
            awaitUntil {
                val state = vm.uiState.value
                state.searchText.isEmpty() &&
                    state.searchMode == MailSearchMode.Browse &&
                    !state.loading &&
                    state.refreshing &&
                    state.messages.map { it.uid } == listOf(101L, 100L, 99L)
            }
            vm.awaitSettled()
            val browseAgain = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", browseAgain.url.encodedPath)
            assertNull(browseAgain.url.queryParameter("q"))
            assertEquals("INBOX", browseAgain.url.queryParameter("folder"))
            assertEquals(
                listOf(98L, 97L),
                vm.uiState.value.messages
                    .map { it.uid },
            )
            assertEquals(savedAfterBrowse + 1, cache.savedPagesSnapshot().size)
        }
}
