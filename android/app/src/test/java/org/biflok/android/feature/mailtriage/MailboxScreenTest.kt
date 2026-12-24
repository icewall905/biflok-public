package org.biflok.android.feature.mailtriage

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performImeAction
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextInput
import kotlinx.serialization.decodeFromString
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class MailboxScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private inline fun <reified T> fixture(name: String): T = BiflokJson.decodeFromString(mailTriageFixture(name))

    private fun accounts(): List<MailAccountDto> = fixture("mail_accounts.json")

    private fun folders(): List<MailFolderDto> = fixture("mail_folders.json")

    private fun page(): MailMessagesPageDto = fixture("mail_messages_page.json")

    private fun loadedState(): MailboxUiState {
        val page = page()
        return MailboxUiState(
            loading = false,
            accounts = accounts(),
            selectedAccountId = 4L,
            folders = folders(),
            selectedFolder = "INBOX",
            messages = page.messages,
            nextOffset = page.nextOffset,
        )
    }

    @Test
    fun rendersListFromFixture() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = loadedState(),
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }

        // The three fixture rows: subject, sender, unread marker, attachment marker, triage badge.
        composeRule.onNodeWithText("Lunch on Friday?").assertExists()
        composeRule.onNodeWithText("Weekend deals").assertExists()
        composeRule.onNodeWithTag("mailbox").performScrollToNode(hasTestTag("mailbox_message_99"))
        composeRule.onNodeWithText("Your statement is ready").assertExists()
        composeRule.onNodeWithText("Ada <ada@example.net>").assertExists()
        composeRule.onNodeWithText("alerts@bank.example").assertExists()

        composeRule.onNodeWithTag("mailbox_message_unread_101", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithTag("mailbox_message_unread_100", useUnmergedTree = true).assertDoesNotExist()
        composeRule.onNodeWithTag("mailbox_message_attachment_100", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithTag("mailbox_message_attachment_101", useUnmergedTree = true).assertDoesNotExist()
        composeRule.onNodeWithTag("mailbox_message_triage_101", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("Important", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithTag("mailbox_message_triage_99", useUnmergedTree = true).assertDoesNotExist()

        // Two accounts: the picker shows; the folders and the unread toggle are there.
        composeRule.onNodeWithTag("mailbox_account_4").assertExists()
        composeRule.onNodeWithTag("mailbox_account_7").assertExists()
        composeRule.onNodeWithTag("mailbox_folder_INBOX").assertExists()
        composeRule.onNodeWithTag("mailbox_folder_Archive").assertExists()
        composeRule.onNodeWithTag("mailbox_unread_only").assertExists()

        // next_offset 3: the Load more button shows.
        composeRule.onNodeWithTag("mailbox").performScrollToNode(hasTestTag("mailbox_load_more"))
        composeRule.onNodeWithTag("mailbox_load_more").assertExists()
    }

    @Test
    fun accountPickerOnlyAppearsWithMoreThanOneAccount() {
        var state by mutableStateOf(loadedState().copy(accounts = accounts().take(1)))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = state,
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }
        // One account: no picker, just its label (04 §4.2).
        composeRule.onNodeWithTag("mailbox_account_4").assertDoesNotExist()
        composeRule.onNodeWithTag("mailbox_account_label").assertExists()
        composeRule.onNodeWithText("Personal · me@example.org").assertExists()

        state = loadedState()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailbox_account_4").assertExists()
        composeRule.onNodeWithTag("mailbox_account_7").assertExists()
        composeRule.onNodeWithTag("mailbox_account_label").assertDoesNotExist()
    }

    @Test
    fun clickingAMessageOpensIt() {
        var opened: Triple<Long, Long, String>? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = loadedState(),
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { accountId, uid, folder -> opened = Triple(accountId, uid, folder) },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_message_101").performClick()
        composeRule.waitForIdle()
        assertEquals(Triple(4L, 101L, "INBOX"), opened)

        composeRule.onNodeWithTag("mailbox").performScrollToNode(hasTestTag("mailbox_message_99"))
        composeRule.onNodeWithTag("mailbox_message_99").performClick()
        composeRule.waitForIdle()
        assertEquals(Triple(4L, 99L, "INBOX"), opened)
    }

    @Test
    fun pickersAndUnreadToggleCallBack() {
        var account: Long? = null
        var folder: String? = null
        var unreadOnly: Boolean? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = loadedState(),
                    onSelectAccount = { account = it },
                    onSelectFolder = { folder = it },
                    onUnreadOnlyChange = { unreadOnly = it },
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_account_7").performClick()
        composeRule.onNodeWithTag("mailbox_folder_Archive").performClick()
        composeRule.onNodeWithTag("mailbox_unread_only").performClick()
        composeRule.waitForIdle()
        assertEquals(7L, account)
        assertEquals("Archive", folder)
        assertEquals(true, unreadOnly)
    }

    @Test
    fun loadMoreCallsBackAndHidesAtTheEnd() {
        var loads = 0
        var state by mutableStateOf(loadedState())
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = state,
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = { loads += 1 },
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox").performScrollToNode(hasTestTag("mailbox_load_more"))
        composeRule.onNodeWithTag("mailbox_load_more").performClick()
        composeRule.waitForIdle()
        assertEquals(1, loads)

        // next_offset null: the list is at its end and the button is gone.
        state = state.copy(nextOffset = null)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailbox_load_more").assertDoesNotExist()
    }

    @Test
    fun loadingEmptyAndErrorStates() {
        var state by mutableStateOf(MailboxUiState(loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = state,
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_loading").assertExists()

        // No account at all: the empty mailbox, not an error.
        state = MailboxUiState(loading = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailbox_no_accounts").assertExists()
        composeRule.onNodeWithText("No mail account").assertExists()

        // A loaded account with an empty folder.
        state = loadedState().copy(messages = emptyList(), nextOffset = null)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailbox_empty").assertExists()
        composeRule.onNodeWithText("This folder is empty.").assertExists()

        state = loadedState().copy(messages = emptyList(), nextOffset = null, unreadOnly = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithText("No unread mail in this folder.").assertExists()

        // A failed load with nothing to show: the error and its Retry.
        state = MailboxUiState(loading = false, error = MAIL_TRIAGE_FORBIDDEN_MESSAGE)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailbox_error").assertExists()
        composeRule.onNodeWithText(MAIL_TRIAGE_FORBIDDEN_MESSAGE).assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun failedRefreshKeepsRowsWithAnInlineError() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = loadedState().copy(error = MAIL_TRIAGE_OFFLINE_MESSAGE),
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_inline_error").assertExists()
        composeRule.onNodeWithText("Lunch on Friday?").assertExists()
        composeRule.onNodeWithTag("mailbox_error").assertDoesNotExist()
    }

    @Test
    fun topTabsRenderAndCallBack() {
        var selected: MailTab? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = loadedState(),
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                    onSelectTab = { selected = it },
                )
            }
        }
        composeRule.onNodeWithTag("mail_top_tabs").assertExists()
        composeRule.onNodeWithTag("mail_tab_mailbox").assertExists()
        composeRule.onNodeWithTag("mail_tab_postmaster").assertExists()
        composeRule.onNodeWithTag("mail_tab_activity").assertExists()
        composeRule.onNodeWithTag("mail_tab_settings").assertExists()
        // Sent opens the Sent list (MC-23).
        composeRule.onNodeWithTag("mail_tab_sent").assertExists().assertIsEnabled()

        composeRule.onNodeWithTag("mail_tab_postmaster").performClick()
        composeRule.waitForIdle()
        assertEquals(MailTab.Postmaster, selected)

        composeRule.onNodeWithTag("mail_tab_settings").performClick()
        composeRule.waitForIdle()
        assertEquals(MailTab.Settings, selected)

        composeRule.onNodeWithTag("mail_tab_sent").performClick()
        composeRule.waitForIdle()
        assertEquals(MailTab.Sent, selected)
    }

    @Test
    fun searchFieldReportsTypingAndImeSearch() {
        var changed: String? = null
        var submitted = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = loadedState(),
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                    onSearchTextChange = { changed = it },
                    onSubmitSearch = { submitted += 1 },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_search").performTextInput("lunch")
        composeRule.waitForIdle()
        assertEquals("lunch", changed)

        composeRule.onNodeWithTag("mailbox_search").performImeAction()
        composeRule.waitForIdle()
        assertEquals(1, submitted)
    }

    @Test
    fun searchModesShowTheirLabelsAndEmptyText() {
        var state by mutableStateOf(loadedState().copy(searchText = "lunch"))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = state,
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_search_mode").assertExists()
        composeRule.onNodeWithText("Cached results — press Enter to search the mail server").assertExists()

        state = loadedState().copy(searchText = "lunch", submittedQuery = "lunch")
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Mail server results").assertExists()

        state = loadedState().copy(searchText = "lunch", messages = emptyList(), nextOffset = null)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailbox_empty").assertExists()
        composeRule.onNodeWithText("No cached messages match — press Search to search the mail server.").assertExists()

        state =
            loadedState().copy(
                searchText = "lunch",
                submittedQuery = "lunch",
                messages = emptyList(),
                nextOffset = null,
            )
        composeRule.waitForIdle()
        composeRule.onNodeWithText("No messages match your search.").assertExists()
    }

    @Test
    fun searchLoadingLabelsDistinguishCachedAndServerSearch() {
        var state by mutableStateOf(MailboxUiState(loading = true, searchText = "lunch"))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = state,
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_loading").assertExists()
        composeRule.onNodeWithText("Filtering cached mail…").assertExists()

        state = MailboxUiState(loading = true, searchText = "lunch", submittedQuery = "lunch")
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Searching the mail server…").assertExists()
    }

    @Test
    fun newMailOpensComposeForTheSelectedAccount() {
        var opened: Long? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailboxScreen(
                    state = loadedState(),
                    onSelectAccount = {},
                    onSelectFolder = {},
                    onUnreadOnlyChange = {},
                    onRefresh = {},
                    onRetry = {},
                    onLoadMore = {},
                    onRetryLoadMore = {},
                    onOpenMessage = { _, _, _ -> },
                    onNewMail = { opened = it },
                )
            }
        }
        composeRule.onNodeWithTag("mailbox_new_mail").performClick()
        composeRule.waitForIdle()
        assertEquals(loadedState().selectedAccountId, opened)
    }
}
