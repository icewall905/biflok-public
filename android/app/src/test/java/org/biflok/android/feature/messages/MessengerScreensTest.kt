package org.biflok.android.feature.messages

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.height
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.board.BoardAuthorDto
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp-xhdpi")
class MessengerScreensTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val viewer = ViewerDto("person", "hugo")
    private val me = ConversationMemberDto(kind = "person", ref = "hugo", name = "Hugo")
    private val planner = ConversationMemberDto(kind = "bee", ref = "planner", name = "Planner")
    private val lena = ConversationMemberDto(kind = "person", ref = "lena", name = "Lena")

    private fun message(
        id: Int,
        from: ConversationMemberDto,
        body: String,
    ) = MessageDto(id, from.asAuthor(), body, Instant.now().minusSeconds(600L - id).toString())

    @Test
    fun theShortcutSaysHowManyAreUnreadAndOpens() {
        var opened = 0
        composeRule.setContent { BiflokTheme(dynamicColor = false) { MessagesShortcut(unread = 3, onOpen = { opened++ }) } }
        composeRule.onNodeWithContentDescription("Messages, 3 unread").performClick()
        assertEquals(1, opened)
    }

    @Test
    fun theInboxListsConversationsByPerson() {
        var opened = 0
        val state =
            InboxUiState(
                loading = false,
                viewer = viewer,
                unread = 2,
                conversations =
                    listOf(
                        summary(1, listOf(me, planner), "Friday", planner.asAuthor(), "Shall I move it?", unread = 2),
                        summary(2, listOf(me, planner, lena), "Dinner", lena.asAuthor(), "I'll cook"),
                        summary(3, listOf(me, lena), "Keys", me.asAuthor(), "On the shelf"),
                    ),
            )
        composeRule.setContent {
            BiflokTheme(darkTheme = true, dynamicColor = false) {
                Surface {
                    Column(Modifier.height(800.dp)) {
                        MessagesShortcut(unread = 2, onOpen = {})
                        InboxScreen(state, {}, {}, {}, { opened = it }, {}, { _, _, _ -> }, {})
                    }
                }
            }
        }
        composeRule.onNodeWithText("Planner, Lena").assertExists()
        composeRule.onNodeWithText("Lena: I'll cook").assertExists()
        composeRule.onNodeWithText("You: On the shelf").assertExists()
        composeRule.onNodeWithText("Planner").performClick()
        assertEquals(1, opened)
    }

    @Test
    fun aConversationNamesTheOtherOnceAndLeavesFromItsMenu() {
        var left = false
        val detail =
            ConversationDetailDto(
                conversation = ConversationDto(id = 1, subject = "Friday", members = listOf(me, planner)),
                messages =
                    listOf(
                        message(1, planner, "Your dentist moved to 14:00."),
                        message(2, planner, "Shall I move the meeting?"),
                        message(3, me, "Yes please"),
                    ),
                member = true,
                viewer = viewer,
            )
        composeRule.setContent {
            BiflokTheme(darkTheme = true, dynamicColor = false) {
                Surface {
                    ConversationScreen(
                        state = ConversationUiState(conversationId = 1, loading = false, detail = detail),
                        onRefresh = {},
                        onRetry = {},
                        onSend = { _, _ -> },
                        onLeave = { left = true },
                        onDismissActionError = {},
                    )
                }
            }
        }
        composeRule.onAllNodesWithText("Planner").assertCountEquals(1)
        composeRule.onNodeWithTag("conversation_menu").performClick()
        composeRule.onNodeWithTag("conversation_leave").performClick()
        composeRule.onNodeWithText("Leave").performClick()
        assertEquals(true, left)
    }

    private fun summary(
        id: Int,
        members: List<ConversationMemberDto>,
        subject: String,
        author: BoardAuthorDto,
        excerpt: String,
        unread: Int = 0,
    ) = ConversationSummaryDto(
        id = id,
        subject = subject,
        members = members,
        unread = unread,
        lastMessageAt = Instant.now().minusSeconds(3600L * id).toString(),
        lastMessage = ConversationLastMessageDto(id, author, excerpt),
    )
}
