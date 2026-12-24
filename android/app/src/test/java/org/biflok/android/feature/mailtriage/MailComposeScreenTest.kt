package org.biflok.android.feature.mailtriage

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import kotlinx.serialization.decodeFromString
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The compose and Ask Postmaster forms (MC-23, 04 §4.3 / §4.6) rendered from plain states. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class MailComposeScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val notEditable = SemanticsMatcher.keyNotDefined(SemanticsActions.SetText)

    private fun sentFixture(name: String): SentMailDto = BiflokJson.decodeFromString(mailTriageFixture(name))

    private fun showCompose(
        state: MailComposeUiState,
        onSend: () -> Unit = {},
    ) {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailComposeScreen(
                    state = state,
                    onToChange = {},
                    onCcChange = {},
                    onBccChange = {},
                    onSubjectChange = {},
                    onTextChange = {},
                    onSend = onSend,
                    onRetryPreview = {},
                )
            }
        }
    }

    @Test
    fun replyAllFormShowsTheServerRecipientsReadOnly() {
        var sends = 0
        showCompose(
            MailComposeUiState(
                kind = MailComposeKind.ReplyAll,
                replyTo = listOf("ada@example.net"),
                replyCc = listOf("team@example.net", "bo@example.net"),
                subject = "Re: Lunch on Friday?",
                quoted = "On 2026-12-19, Ada wrote:\n> Are you free for lunch on Friday?",
            ),
            onSend = { sends++ },
        )

        composeRule.onNodeWithTag("mail_compose_title").assertTextContains("Reply all")
        composeRule.onNodeWithTag("mail_compose_to_readonly").assertTextContains("ada@example.net").assert(notEditable)
        composeRule
            .onNodeWithTag("mail_compose_cc_readonly")
            .assertTextContains("team@example.net, bo@example.net")
            .assert(notEditable)
        // D4: there is no field to type a reply's recipients.
        composeRule.onNodeWithTag("mail_compose_to").assertDoesNotExist()
        composeRule.onNodeWithTag("mail_compose_cc").assertDoesNotExist()
        composeRule.onNodeWithTag("mail_compose_bcc").assertDoesNotExist()
        // Subject and text are editable; the quoted original is shown read-only.
        composeRule.onNodeWithTag("mail_compose_subject").assert(hasSetTextAction())
        composeRule.onNodeWithTag("mail_compose_text").assert(hasSetTextAction())
        composeRule.onNodeWithTag("mail_compose_quoted").assert(notEditable)
        composeRule.onNodeWithText("On 2026-12-19, Ada wrote:\n> Are you free for lunch on Friday?").assertExists()

        // Nothing is sent until Send is tapped.
        assertEquals(0, sends)
        composeRule.onNodeWithTag("mail_compose_send").assertIsEnabled().performClick()
        composeRule.waitForIdle()
        assertEquals(1, sends)
    }

    @Test
    fun replyWithoutAnAddressSaysSoAndCannotSend() {
        showCompose(MailComposeUiState(kind = MailComposeKind.Reply, replyTo = emptyList()))
        composeRule.onNodeWithTag("mail_compose_no_reply_address").assertTextContains("This mail has no address to reply to.")
        composeRule.onNodeWithTag("mail_compose_send").assertIsNotEnabled()
    }

    @Test
    fun aGoneOriginalShowsItsMessageInsteadOfTheForm() {
        showCompose(
            MailComposeUiState(kind = MailComposeKind.Reply, previewError = "That mail is no longer in the mailbox."),
        )
        composeRule.onNodeWithTag("mail_compose_preview_error").assertExists()
        composeRule.onNodeWithText("That mail is no longer in the mailbox.").assertExists()
        composeRule.onNodeWithTag("mail_compose_send").assertDoesNotExist()
    }

    @Test
    fun forwardAndNewTakeTypedRecipients() {
        showCompose(MailComposeUiState(kind = MailComposeKind.Forward))
        composeRule.onNodeWithTag("mail_compose_to").assert(hasSetTextAction())
        composeRule.onNodeWithTag("mail_compose_cc").assert(hasSetTextAction())
        composeRule.onNodeWithTag("mail_compose_bcc").assert(hasSetTextAction())
        composeRule.onNodeWithTag("mail_compose_to_readonly").assertDoesNotExist()
        composeRule.onNodeWithTag("mail_compose_forward_note").assertExists()
    }

    @Test
    fun errorsShowTheFixedMessage() {
        showCompose(
            MailComposeUiState(
                kind = MailComposeKind.New,
                to = "ada@example.net",
                subject = "Hi",
                text = "Hello",
                error = "You have sent a lot of mail in a short time. Try again later.",
            ),
        )
        composeRule
            .onNodeWithTag("mail_compose_error")
            .assertTextContains("You have sent a lot of mail in a short time. Try again later.")
        composeRule.onNodeWithTag("mail_compose_send").assertIsEnabled()
    }

    @Test
    fun afterSendingItShowsTheRecipientsAndNotSavedToSent() {
        val sent = sentFixture("mail_sent.json").copy(ccAddrs = listOf("team@example.net"), savedToSent = false)
        showCompose(MailComposeUiState(kind = MailComposeKind.Reply, replyTo = listOf("ada@example.net"), sent = sent))
        composeRule.onNodeWithTag("mail_compose_sent_to").assertTextContains("Sent to ada@example.net, team@example.net")
        composeRule.onNodeWithTag("mail_compose_not_saved").assertTextContains("Not saved to Sent")
        // The form is done: no second Send.
        composeRule.onNodeWithTag("mail_compose_send").assertDoesNotExist()
        composeRule.onNodeWithTag("mail_compose_text").assertIsNotEnabled()
    }

    @Test
    fun aReplyOffersGenerateAndAGeneratedTextSaysItIsReviewedFirst() {
        var generates = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MailComposeScreen(
                    state =
                        MailComposeUiState(
                            kind = MailComposeKind.Reply,
                            replyTo = listOf("ada@example.net"),
                            text = "Hi Ada",
                            generated = true,
                        ),
                    onToChange = {},
                    onCcChange = {},
                    onBccChange = {},
                    onSubjectChange = {},
                    onTextChange = {},
                    onSend = {},
                    onRetryPreview = {},
                    onGenerate = { generates++ },
                )
            }
        }
        composeRule.onNodeWithTag("mail_compose_assist").assertExists()
        composeRule.onNodeWithText("Regenerate").assertExists()
        composeRule.onNodeWithTag("mail_compose_generated_note").assertExists()
        composeRule.onNodeWithText("Review and send").assertExists()
        composeRule.onNodeWithTag("mail_compose_generate").performClick()
        composeRule.waitForIdle()
        assertEquals(1, generates)
    }

    @Test
    fun theConfirmationShowsWhoGetsItAndSendsOnlyOnSendNow() {
        var confirms = 0
        var cancels = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                ConfirmSendDialog(
                    state =
                        MailComposeUiState(
                            kind = MailComposeKind.Reply,
                            replyTo = listOf("ada@example.net"),
                            subject = "Re: Lunch",
                            text = "Friday works.",
                            generated = true,
                            confirming = true,
                        ),
                    onConfirm = { confirms++ },
                    onCancel = { cancels++ },
                )
            }
        }
        composeRule.onNodeWithText("Send this reply?").assertExists()
        composeRule.onNodeWithTag("mail_compose_confirm_to").assertTextContains("To: ada@example.net")
        composeRule.onNodeWithText("Friday works.").assertExists()
        composeRule.onNodeWithTag("mail_compose_confirm_cancel").performClick()
        composeRule.onNodeWithTag("mail_compose_confirm_send").performClick()
        composeRule.waitForIdle()
        assertEquals(1, confirms)
        assertEquals(1, cancels)
    }
}
