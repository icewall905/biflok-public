package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.TimeUnit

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

private fun MailboxViewModel.awaitReady() =
    awaitUntil {
        val state = uiState.value
        !state.loading && !state.refreshing && !state.loadingMore
    }

/** Waits for a query's answer; the fake server only counts a request once it has arrived. */
private fun MailTriageTestHarness.awaitRequests(count: Int) = awaitUntil { server.requestCount >= count }

@OptIn(ExperimentalCoroutinesApi::class)
class MailboxViewModelTest {
    private lateinit var harness: MailTriageTestHarness

    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    @Before
    fun setUp() {
        harness = MailTriageTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun loadsAccountsFoldersAndTheFirstPage() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()

            val state = vm.uiState.value
            assertFalse(state.loading)
            assertNull(state.error)
            assertEquals(2, state.accounts.size)
            assertEquals(4L, state.selectedAccountId)
            assertEquals(7, state.folders.size)
            // Inbox first (04 §4.2), then the server's order.
            assertEquals("INBOX", state.folders.first().name)
            assertEquals("INBOX", state.selectedFolder)
            assertEquals(3, state.messages.size)
            assertEquals(101L, state.messages.first().uid)
            assertEquals(3, state.nextOffset)
            assertFalse(state.unreadOnly)

            val accounts = harness.takeRequest()
            assertEquals("GET", accounts.method)
            assertEquals("/admin/api/mail/accounts", accounts.url.encodedPath)
            val folders = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/folders", folders.url.encodedPath)
            val messages = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", messages.url.encodedPath)
            assertEquals("INBOX", messages.url.queryParameter("folder"))
            assertEquals("0", messages.url.queryParameter("offset"))
            assertNull(messages.url.queryParameter("unread"))
        }

    @Test
    fun loadMoreAppendsTheNextPageByNextOffset() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page_last.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.loadMore()
            awaitUntil { !vm.uiState.value.loadingMore }

            val state = vm.uiState.value
            assertEquals(5, state.messages.size)
            assertEquals(listOf(101L, 100L, 99L, 98L, 97L), state.messages.map { it.uid })
            // The last page answers next_offset null: the list is at its end.
            assertNull(state.nextOffset)
            assertNull(state.loadMoreError)

            val page = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", page.url.encodedPath)
            assertEquals("3", page.url.queryParameter("offset"))
            assertEquals("INBOX", page.url.queryParameter("folder"))
        }

    @Test
    fun loadMoreRefusedWhileRefreshing() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.refresh()
            vm.loadMore()
            harness.awaitRequests(4)
            vm.awaitReady()
            // Only the refresh went out; loadMore was refused while it ran.
            checkNotNull(harness.server.takeRequest(2, TimeUnit.SECONDS))
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
        }

    @Test
    fun unreadOnlyReloadAsksForUnreadAndReplacesTheList() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.setUnreadOnly(true)
            vm.awaitReady()

            val state = vm.uiState.value
            assertTrue(state.unreadOnly)
            assertEquals(3, state.messages.size)
            val request = harness.takeRequest()
            assertEquals("true", request.url.queryParameter("unread"))
            assertEquals("0", request.url.queryParameter("offset"))
        }

    @Test
    fun selectFolderReloadsTheListForThatFolder() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page_last.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.selectFolder("Archive")
            vm.awaitReady()

            val state = vm.uiState.value
            assertEquals("Archive", state.selectedFolder)
            assertEquals(listOf(98L, 97L), state.messages.map { it.uid })
            val request = harness.takeRequest()
            assertEquals("Archive", request.url.queryParameter("folder"))
            assertEquals("0", request.url.queryParameter("offset"))
            // The folders of the same account are not fetched again.
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
        }

    @Test
    fun selectAccountRefetchesFoldersAndMessages() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page_last.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.selectAccount(7L)
            vm.awaitReady()

            val state = vm.uiState.value
            assertEquals(7L, state.selectedAccountId)
            assertEquals(7, state.folders.size)
            assertEquals(listOf(98L, 97L), state.messages.map { it.uid })

            val folders = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/7/folders", folders.url.encodedPath)
            val messages = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/7/messages", messages.url.encodedPath)
        }

    @Test
    fun folderChangeDuringLoadDropsTheStalePage() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            // The INBOX page is held until the folder has changed; the Archive page answers at once.
            harness.enqueueDelayedJson(200, mailTriageFixture("mail_messages_page.json"), delayMillis = 1_500)
            harness.enqueueFixture("mail_messages_page_last.json")
            val vm = MailboxViewModel(harness.repository())
            harness.awaitRequests(3)

            vm.selectFolder("Archive")
            // The stale INBOX page lands well after the change; wait past its delay.
            Thread.sleep(2_000)
            harness.awaitRequests(4)
            vm.awaitReady()

            val state = vm.uiState.value
            assertEquals("Archive", state.selectedFolder)
            // Neither the stale rows (101, 100, 99) nor their offset may land.
            assertEquals(listOf(98L, 97L), state.messages.map { it.uid })
            assertNull(state.nextOffset)
        }

    @Test
    fun accountsForbiddenShowsOwnMailboxesMessage() =
        runBlocking {
            harness.enqueueJson(403, mailTriageFixture("error_403.json"))
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()

            val state = vm.uiState.value
            assertFalse(state.loading)
            assertTrue(state.accounts.isEmpty())
            assertEquals(MAIL_TRIAGE_FORBIDDEN_MESSAGE, state.error)
        }

    @Test
    fun noAccountsLeavesAnEmptyMailboxWithoutError() =
        runBlocking {
            harness.enqueueJson(200, "[]")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()

            val state = vm.uiState.value
            assertFalse(state.loading)
            assertNull(state.error)
            assertTrue(state.accounts.isEmpty())
            assertNull(state.selectedAccountId)
            assertTrue(state.messages.isEmpty())
            assertNull(state.nextOffset)
            // No folder or message request follows an empty account list.
            harness.takeRequest()
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
        }

    @Test
    fun loadMoreFailureShowsRetryAndKeepsTheRows() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueJson(500, """{"detail":"boom"}""")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.loadMore()
            awaitUntil { !vm.uiState.value.loadingMore }

            val state = vm.uiState.value
            assertEquals(3, state.messages.size)
            assertEquals("boom", state.loadMoreError)
            assertEquals(3, state.nextOffset)
        }

    @Test
    fun searchModeRoutesBlankSubmittedAndTypedText() {
        assertEquals(MailSearchMode.Browse, searchMode("", null))
        assertEquals(MailSearchMode.Browse, searchMode("   ", "lunch"))
        assertEquals(MailSearchMode.Cached, searchMode("lunch", null))
        assertEquals(MailSearchMode.Cached, searchMode("lunch", "other"))
        assertEquals(MailSearchMode.Server, searchMode("lunch", "lunch"))
        assertEquals(MailSearchMode.Server, searchMode("  lunch  ", "lunch"))
    }

    @Test
    fun typingSearchesTheCacheAfterDebounceAndSendsExactQuery() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lunch")
            val immediate = vm.uiState.value
            assertEquals("lunch", immediate.searchText)
            assertNull(immediate.submittedQuery)
            assertEquals(MailSearchMode.Cached, immediate.searchMode)
            assertTrue(immediate.loading)
            // Nothing reaches the server before the debounce window ends.
            assertEquals(3, harness.server.requestCount)

            vm.awaitReady()
            val state = vm.uiState.value
            assertEquals(3, state.messages.size)
            assertNull(state.error)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/mail/accounts/4/messages/cached", request.url.encodedPath)
            assertEquals("lunch", request.url.queryParameter("q"))
            assertEquals("INBOX", request.url.queryParameter("folder"))
            assertEquals("0", request.url.queryParameter("offset"))
            assertEquals("50", request.url.queryParameter("limit"))
            assertNull(request.url.queryParameter("unread"))
        }

    @Test
    fun rapidTypingCoalescesIntoOneCachedRequestForTheLastText() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lun")
            vm.setSearchText("lunch")
            vm.awaitReady()

            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", request.url.encodedPath)
            assertEquals("lunch", request.url.queryParameter("q"))
            assertEquals(4, harness.server.requestCount)
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
        }

    @Test
    fun submitSearchQueriesTheLiveServerAndEditingReturnsToCached() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lunch")
            vm.submitSearch()
            val submitted = vm.uiState.value
            assertEquals("lunch", submitted.submittedQuery)
            assertEquals(MailSearchMode.Server, submitted.searchMode)
            assertTrue(submitted.loading)
            vm.awaitReady()

            val live = harness.takeRequest()
            assertEquals("GET", live.method)
            assertEquals("/admin/api/mail/accounts/4/messages", live.url.encodedPath)
            assertEquals("lunch", live.url.queryParameter("q"))
            assertEquals("INBOX", live.url.queryParameter("folder"))
            assertEquals("0", live.url.queryParameter("offset"))
            assertEquals("50", live.url.queryParameter("limit"))

            // Editing the text clears the submitted marker and filters the cache again.
            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lunch box")
            val edited = vm.uiState.value
            assertNull(edited.submittedQuery)
            assertEquals(MailSearchMode.Cached, edited.searchMode)
            vm.awaitReady()
            val cached = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", cached.url.encodedPath)
            assertEquals("lunch box", cached.url.queryParameter("q"))

            // Clearing the field returns to live folder browsing without q.
            harness.enqueueFixture("mail_messages_page_last.json")
            vm.setSearchText("")
            val cleared = vm.uiState.value
            assertNull(cleared.submittedQuery)
            assertEquals(MailSearchMode.Browse, cleared.searchMode)
            vm.awaitReady()
            val browse = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", browse.url.encodedPath)
            assertNull(browse.url.queryParameter("q"))
            assertEquals("INBOX", browse.url.queryParameter("folder"))
            assertEquals("0", browse.url.queryParameter("offset"))
        }

    @Test
    fun folderAndAccountChangesResetSubmittedQueryAndUseCachedMode() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lunch")
            vm.submitSearch()
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page_last.json")
            vm.selectFolder("Archive")
            val folderState = vm.uiState.value
            assertEquals("Archive", folderState.selectedFolder)
            assertNull(folderState.submittedQuery)
            assertEquals(MailSearchMode.Cached, folderState.searchMode)
            assertEquals("lunch", folderState.searchText)
            vm.awaitReady()
            val cached = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", cached.url.encodedPath)
            assertEquals("Archive", cached.url.queryParameter("folder"))
            assertEquals("lunch", cached.url.queryParameter("q"))

            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            vm.selectAccount(7L)
            val accountState = vm.uiState.value
            assertEquals(7L, accountState.selectedAccountId)
            assertNull(accountState.submittedQuery)
            assertEquals(MailSearchMode.Cached, accountState.searchMode)
            vm.awaitReady()
            assertEquals("/admin/api/mail/accounts/7/folders", harness.takeRequest().url.encodedPath)
            val accountCached = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/7/messages/cached", accountCached.url.encodedPath)
            assertEquals("lunch", accountCached.url.queryParameter("q"))
            assertEquals("INBOX", accountCached.url.queryParameter("folder"))
        }

    @Test
    fun cachedSearchSupportsUnreadAndPaging() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lunch")
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setUnreadOnly(true)
            vm.awaitReady()
            val unread = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", unread.url.encodedPath)
            assertEquals("lunch", unread.url.queryParameter("q"))
            assertEquals("true", unread.url.queryParameter("unread"))
            assertEquals("0", unread.url.queryParameter("offset"))

            harness.enqueueFixture("mail_messages_page_last.json")
            vm.loadMore()
            awaitUntil { !vm.uiState.value.loadingMore }
            val more = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", more.url.encodedPath)
            assertEquals("lunch", more.url.queryParameter("q"))
            assertEquals("true", more.url.queryParameter("unread"))
            assertEquals("3", more.url.queryParameter("offset"))
            val state = vm.uiState.value
            assertEquals(listOf(101L, 100L, 99L, 98L, 97L), state.messages.map { it.uid })
            assertNull(state.nextOffset)
        }

    @Test
    fun serverSearchPagingUsesTheLiveRouteWithQ() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lunch")
            vm.submitSearch()
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page_last.json")
            vm.loadMore()
            awaitUntil { !vm.uiState.value.loadingMore }
            val more = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", more.url.encodedPath)
            assertEquals("lunch", more.url.queryParameter("q"))
            assertEquals("3", more.url.queryParameter("offset"))
            assertEquals("INBOX", more.url.queryParameter("folder"))
        }

    @Test
    fun cachedSearchErrorsSurfaceTheServerText() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueJson(422, """{"detail": "Search text must be ASCII"}""")
            vm.setSearchText("héllo")
            vm.awaitReady()

            val state = vm.uiState.value
            assertTrue(state.messages.isEmpty())
            assertEquals("Search text must be ASCII", state.error)
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", request.url.encodedPath)
            assertEquals("héllo", request.url.queryParameter("q"))
        }

    @Test
    fun searchTextIsCappedAtTwoHundredCharacters() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("a".repeat(250))
            assertEquals(200, vm.uiState.value.searchText.length)
            vm.awaitReady()
            val request = harness.takeRequest()
            assertEquals(200, request.url.queryParameter("q")?.length)
        }

    @Test
    fun refreshInCachedModeRefreshesTheCachedResults() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page.json")
            vm.setSearchText("lunch")
            vm.awaitReady()
            harness.takeRequest()

            harness.enqueueFixture("mail_messages_page_last.json")
            vm.refresh()
            vm.awaitReady()
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/cached", request.url.encodedPath)
            assertEquals("lunch", request.url.queryParameter("q"))
            assertEquals("0", request.url.queryParameter("offset"))
        }

    @Test
    fun refreshKeepsTheLoadedAccountsAndFolders() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            harness.enqueueFixture("mail_messages_page_last.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.refresh()
            vm.awaitReady()

            val state = vm.uiState.value
            assertEquals(2, state.accounts.size)
            assertEquals(7, state.folders.size)
            assertEquals(listOf(98L, 97L), state.messages.map { it.uid })
            // Only the message page is fetched again.
            val request = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages", request.url.encodedPath)
            assertNull(harness.server.takeRequest(200, TimeUnit.MILLISECONDS))
        }

    @Test
    fun archivingARowDropsItAtOnceAndARefusalPutsItBack() =
        runBlocking {
            harness.enqueueFixture("mail_accounts.json")
            harness.enqueueFixture("mail_folders.json")
            harness.enqueueFixture("mail_messages_page.json")
            val vm = MailboxViewModel(harness.repository())
            vm.awaitReady()
            repeat(3) { harness.takeRequest() }
            val first =
                vm.uiState.value.messages
                    .first()

            harness.enqueueJson(200, """{"moved_to": "Archive", "deleted": false}""")
            vm.file(first, MailFileAction.Archive)
            assertFalse(
                vm.uiState.value.messages
                    .any { it.uid == first.uid },
            )
            val move = harness.takeRequest()
            assertEquals("/admin/api/mail/accounts/4/messages/${first.uid}/move", move.url.encodedPath)

            val second =
                vm.uiState.value.messages
                    .first()
            harness.enqueueJson(400, """{"detail": "The mail server could not move that message."}""")
            vm.file(second, MailFileAction.Archive)
            harness.takeRequest()
            awaitUntil {
                vm.uiState.value.messages
                    .firstOrNull()
                    ?.uid == second.uid
            }
            assertEquals(2, vm.uiState.value.messages.size)
        }
}
