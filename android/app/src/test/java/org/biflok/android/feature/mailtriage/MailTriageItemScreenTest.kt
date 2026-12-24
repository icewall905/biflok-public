package org.biflok.android.feature.mailtriage

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextReplacement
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
class MailTriageItemScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun detail(name: String): ItemDetailDto = BiflokJson.decodeFromString(ItemDetailDto.serializer(), mailTriageFixture(name))

    private data class Callbacks(
        val correct: (String, String?, Boolean) -> Unit = { _, _, _ -> },
        val rerun: () -> Unit = {},
        val apply: () -> Unit = {},
        val discard: () -> Unit = {},
        val retryNow: () -> Unit = {},
        val markUnread: () -> Unit = {},
        val reload: () -> Unit = {},
    )

    private val state = mutableStateOf(MailTriageItemUiState())

    private fun setScreen(
        initial: MailTriageItemUiState,
        callbacks: Callbacks = Callbacks(),
    ) {
        state.value = initial
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageItemScreen(
                    state = state.value,
                    onRetry = {},
                    onRefresh = callbacks.reload,
                    onCorrect = callbacks.correct,
                    onRerun = callbacks.rerun,
                    onApplyRerun = callbacks.apply,
                    onDiscardRerun = callbacks.discard,
                    onRetryNow = callbacks.retryNow,
                    onMarkUnread = callbacks.markUnread,
                )
            }
        }
    }

    private fun loaded(
        name: String = "item_detail.json",
        state: (MailTriageItemUiState) -> MailTriageItemUiState = { it },
    ): MailTriageItemUiState = state(MailTriageItemUiState(loading = false, item = detail(name)))

    private fun scrollTo(tag: String) {
        composeRule.onNodeWithTag("mailtriage_item").performScrollToNode(hasTestTag(tag))
    }

    @Test
    fun showsWhyAlertHeadersHistoryAndEvents() {
        val long = detail("item_detail.json").copy(bodyExcerpt = "Long excerpt. ".repeat(60))
        setScreen(MailTriageItemUiState(loading = false, item = long))
        composeRule.onNodeWithTag("mailtriage_item_reason").assertExists()
        composeRule.onNodeWithText("Ada asks about lunch on Friday.").assertExists()
        composeRule.onNodeWithText("<abc123@example.net>").assertExists()
        scrollTo("mailtriage_history_7001")
        composeRule.onNodeWithText("Initial decision (applied)").assertExists()
        scrollTo("mailtriage_event_3")
        composeRule.onNodeWithText("Alert sent").assertExists()
        scrollTo("mailtriage_item_excerpt_toggle")
        composeRule.onNodeWithTag("mailtriage_item_excerpt_toggle").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_item_excerpt_text").assertExists()
    }

    /**
     * Robolectric never settles the AlertDialog's popup once an item inside it is interacted
     * with, so these tests read the dialog without waiting for idle. The confirm button is the
     * same callback the screen passes to the dialog; the dialog's wiring is a one-line lambda.
     */
    private fun openDialog() {
        scrollTo("mailtriage_item_correct")
        composeRule.onNodeWithTag("mailtriage_item_correct").performClick()
    }

    @Test
    fun correctDialogShowsTheDecisionVerdictAndItsChoices() {
        setScreen(loaded())
        openDialog()
        composeRule.onNodeWithText("Correct this decision").assertExists()
        composeRule.onNodeWithText("Postmaster decided: Important. What should it have been?").assertExists()
        listOf(
            "mailtriage_correct_important",
            "mailtriage_correct_not_important",
            "mailtriage_correct_note",
            "mailtriage_correct_mark_unread",
            "mailtriage_correct_confirm",
            "mailtriage_correct_cancel",
        ).forEach { composeRule.onNodeWithTag(it).assertExists() }
    }

    @Test
    fun correctDialogCallbackCarriesVerdictNoteAndMarkUnread() {
        var verdict: String? = null
        var note: String? = null
        var markUnread: Boolean? = null
        setScreen(
            loaded(),
            Callbacks(
                correct = { v, n, m ->
                    verdict = v
                    note = n
                    markUnread = m
                },
            ),
        )
        openDialog()
        // showDialog is a plain composition state, so nothing waits for idle in between.
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_correct_note").performTextReplacement("It was a newsletter.")
        // The item was important, so the dialog starts on "not important"; pick the verdict and
        // leave "also mark unread" on (the toggle starts on for an important item).
        composeRule.onNodeWithTag("mailtriage_correct_important").performClick()
        composeRule.mainClock.autoAdvance = false
        composeRule.mainClock.advanceTimeBy(200)
        composeRule.mainClock.autoAdvance = true
        composeRule.onNodeWithTag("mailtriage_correct_confirm").performClick()
        composeRule.waitForIdle()
        assertEquals(VERDICT_IMPORTANT, verdict)
        assertEquals("It was a newsletter.", note)
        assertEquals(true, markUnread)
        composeRule.onNodeWithTag("mailtriage_correct_dialog").assertDoesNotExist()
    }

    @Test
    fun rerunResultOffersApplyAndDiscard() {
        var applied = 0
        var discarded = 0
        val rerun = BiflokJson.decodeFromString(DecisionDto.serializer(), mailTriageFixture("decision_rerun.json"))
        setScreen(
            loaded(state = { it.copy(rerun = MailTriageRerunResult(rerun, DecisionSnapshot.of(detail("item_detail.json")))) }),
            Callbacks(apply = { applied += 1 }, discard = { discarded += 1 }),
        )
        scrollTo("mailtriage_item_rerun_result")
        composeRule.onNodeWithText("Re-run result").assertExists()
        composeRule.onNodeWithText("Not applied yet. Apply to replace the current decision and act on it.").assertExists()
        composeRule.onNodeWithTag("mailtriage_item_apply").performClick()
        composeRule.onNodeWithTag("mailtriage_item_discard").performClick()
        composeRule.waitForIdle()
        assertEquals(1, applied)
        assertEquals(1, discarded)
    }

    @Test
    fun retryAndMarkUnreadOnlyShownWhenTheServerAllowsThem() {
        var retried = 0
        var unread = 0
        setScreen(
            loaded("item_detail_deferred.json"),
            Callbacks(retryNow = { retried += 1 }, markUnread = { unread += 1 }),
        )
        scrollTo("mailtriage_item_retry_now")
        composeRule.onNodeWithTag("mailtriage_item_retry_now").assertIsEnabled()
        composeRule.onNodeWithTag("mailtriage_item_mark_unread").assertIsNotEnabled()
        composeRule.onNodeWithTag("mailtriage_item_retry_now").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retried)
        assertEquals(0, unread)
    }

    @Test
    fun markedReadItemCanBeMarkedUnread() {
        var unread = 0
        setScreen(
            loaded("item_detail_corrected.json"),
            Callbacks(markUnread = { unread += 1 }),
        )
        scrollTo("mailtriage_item_mark_unread")
        composeRule.onNodeWithTag("mailtriage_item_mark_unread").assertIsEnabled()
        composeRule.onNodeWithTag("mailtriage_item_mark_unread").performClick()
        composeRule.waitForIdle()
        assertEquals(1, unread)
    }

    @Test
    fun loadingNotFoundAndErrorStates() {
        var reloads = 0
        state.value = MailTriageItemUiState(loading = true)
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailTriageItemScreen(
                    state = state.value,
                    onRetry = {},
                    onRefresh = { reloads += 1 },
                    onCorrect = { _, _, _ -> },
                    onRerun = {},
                    onApplyRerun = {},
                    onDiscardRerun = {},
                    onRetryNow = {},
                    onMarkUnread = {},
                )
            }
        }
        composeRule.onNodeWithTag("mailtriage_item_loading").assertExists()

        state.value = MailTriageItemUiState(loading = false, notFound = true, error = MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_item_not_found").assertExists()
        composeRule.onNodeWithText(MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE).assertExists()

        state.value = MailTriageItemUiState(loading = false, error = MAIL_TRIAGE_FORBIDDEN_MESSAGE, forbidden = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("mailtriage_item_error").assertExists()
        composeRule.onNodeWithText(MAIL_TRIAGE_FORBIDDEN_MESSAGE).assertExists()
    }

    @Test
    fun actionErrorAndNoticeShowAndOfflineOffersReload() {
        var reloads = 0
        setScreen(
            loaded(state = { it.copy(actionError = "You're offline. Reconnect to try again.", staleAfterAction = true) }),
            Callbacks(reload = { reloads += 1 }),
        )
        composeRule.onNodeWithTag("mailtriage_item_action_error").assertExists()
        composeRule.onNodeWithTag("mailtriage_item_action_reload").performClick()
        composeRule.waitForIdle()
        assertEquals(1, reloads)
    }

    @Test
    fun noticeShownAfterAnAction() {
        setScreen(loaded(state = { it.copy(notice = "Correction saved.") }))
        composeRule.onNodeWithTag("mailtriage_item_notice").assertExists()
        composeRule.onNodeWithText("Correction saved.").assertExists()
    }
}
