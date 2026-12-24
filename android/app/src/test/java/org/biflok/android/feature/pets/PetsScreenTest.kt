package org.biflok.android.feature.pets

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class PetsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun fixturePets(): List<PetSummaryDto> = BiflokJson.decodeFromString(PetListDto.serializer(), petFixture("pets_list.json")).pets

    private fun fixturePet(): PetDto = BiflokJson.decodeFromString(PetDto.serializer(), petFixture("pet_detail.json"))

    @Test
    fun petCardsShowAvatarNameSpeciesMoodActivityAndOpenDetail() {
        var opened: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                PetsScreen(
                    state = PetsUiState(loading = false, pets = fixturePets()),
                    onRefresh = {},
                    onRetry = {},
                    onOpenPet = { opened = it },
                )
            }
        }

        composeRule.onNodeWithContentDescription("Pip avatar").assertExists()
        composeRule.onNodeWithText("Pip").assertExists()
        composeRule.onNodeWithText("Bumblebee").assertExists()
        composeRule.onNodeWithText("Curious").assertExists()
        composeRule.onNodeWithText("Noticed a flower by the shed.", substring = true).assertExists()
        composeRule.onNodeWithText("Honey").assertExists()
        composeRule.onNodeWithText("Honeybee", substring = true).assertExists()
        composeRule.onNodeWithText("Asleep").assertExists()

        composeRule.onNodeWithTag("pet_card_pip").performClick()
        composeRule.waitForIdle()
        assertEquals("pip", opened)
    }

    @Test
    fun listShowsLoadingEmptyErrorAndRetry() {
        var state by mutableStateOf(PetsUiState(loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                PetsScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onOpenPet = {},
                )
            }
        }
        composeRule.onNodeWithTag("pets_loading").assertExists()

        state = PetsUiState(loading = false, pets = emptyList())
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("pets_empty").assertExists()
        composeRule.onNodeWithText("No pets yet").assertExists()

        state = PetsUiState(loading = false, error = "Biflok could not be reached. Check the connection and try again.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("pets_error").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun detailShowsHeaderDescriptionStoryAndJournal() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                PetDetailScreen(
                    state = PetDetailUiState(petId = "pip", loading = false, pet = fixturePet()),
                    onRetry = {},
                    onComposerChange = {},
                    onSend = {},
                    onRetryChat = {},
                )
            }
        }

        composeRule.onNodeWithContentDescription("Pip avatar").assertExists()
        composeRule.onNodeWithText("Pip").assertExists()
        composeRule.onNodeWithTag("pet_detail_kind").assertExists()
        composeRule.onNodeWithText("Bumblebee").assertExists()
        composeRule.onNodeWithText("Curious").assertExists()
        composeRule.onNodeWithText("Pip is a small, curious bumblebee", substring = true).assertExists()
        composeRule.onNodeWithText("Pip pottered about the garden and learned about lavender.").assertExists()
        composeRule.onNodeWithText("Journal").assertExists()
        composeRule.onNodeWithText("Noticed a flower by the shed.").assertExists()
        composeRule.onNodeWithText("Counted seven daisies.").assertExists()
    }

    @Test
    fun chatBubblesRenderMarkdownComposerSendsAndPendingDisablesSend() {
        val pet = fixturePet().copy(journal = emptyList(), story = "")
        var state by
            mutableStateOf(
                PetDetailUiState(
                    petId = "pip",
                    loading = false,
                    pet = pet,
                    messages =
                        listOf(
                            PetChatMessage(1, fromUser = true, text = "What flower do you like?"),
                            PetChatMessage(2, fromUser = false, text = "**Ooh!** I like lavender."),
                        ),
                    composerText = "Tell me more",
                ),
            )
        var sent = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                PetDetailScreen(
                    state = state,
                    onRetry = {},
                    onComposerChange = { state = state.copy(composerText = it) },
                    onSend = {
                        sent += 1
                        state = state.copy(composerText = "")
                    },
                    onRetryChat = {},
                )
            }
        }

        composeRule.onNodeWithTag("pet_bubble_user").assertExists()
        composeRule.onNodeWithTag("pet_bubble_assistant").assertExists()
        composeRule.onNodeWithTag("pet_markdown").assertExists()
        composeRule.waitUntil(timeoutMillis = 20_000) {
            composeRule
                .onAllNodesWithText("Ooh!", substring = true, useUnmergedTree = true)
                .fetchSemanticsNodes()
                .isNotEmpty()
        }
        composeRule.onNodeWithText("Ooh!", substring = true, useUnmergedTree = true).assertExists()
        composeRule.onNodeWithText("What flower do you like?").assertExists()
        composeRule.onNodeWithTag("pet_chat_input").performTextReplacement("Another question")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("pet_chat_send").assertIsEnabled().performClick()
        composeRule.waitForIdle()
        assertEquals(1, sent)

        state = state.copy(sending = true, composerText = "Again")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("pet_chat_pending").assertExists()
        composeRule.onNodeWithTag("pet_chat_send").assertIsNotEnabled()
        composeRule.onNodeWithTag("pet_chat_input").assertIsNotEnabled()
    }

    @Test
    fun chatErrorShowsRetryAndDetailErrorRetries() {
        var retriedChat = 0
        var retriedDetail = 0
        var state by
            mutableStateOf(
                PetDetailUiState(
                    petId = "pip",
                    loading = false,
                    pet = fixturePet().copy(journal = emptyList(), story = ""),
                    chatError = "You cannot read this pet",
                    canRetryChat = true,
                    composerText = "Hello",
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                PetDetailScreen(
                    state = state,
                    onRetry = { retriedDetail += 1 },
                    onComposerChange = { state = state.copy(composerText = it) },
                    onSend = {},
                    onRetryChat = { retriedChat += 1 },
                )
            }
        }
        composeRule.onNodeWithTag("pet_chat_error").assertExists()
        composeRule.onNodeWithText("You cannot read this pet").assertExists()
        composeRule.onNodeWithTag("pet_chat_retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retriedChat)

        state = PetDetailUiState(petId = "pip", loading = true)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("pet_detail_loading").assertExists()

        state =
            PetDetailUiState(
                petId = "pip",
                loading = false,
                error = "Biflok could not be reached. Check the connection and try again.",
            )
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("pet_detail_error").assertExists()
        composeRule.onNodeWithText("Biflok could not be reached. Check the connection and try again.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retriedDetail)
    }

    @Test
    fun emptyReplyNoticeIsShownWithoutAssistantBubble() {
        val pet = fixturePet().copy(journal = emptyList(), story = "")
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                PetDetailScreen(
                    state =
                        PetDetailUiState(
                            petId = "pip",
                            loading = false,
                            pet = pet,
                            messages = listOf(PetChatMessage(1, fromUser = true, text = "Hello")),
                            chatError = EMPTY_PET_REPLY_MESSAGE,
                        ),
                    onRetry = {},
                    onComposerChange = {},
                    onSend = {},
                    onRetryChat = {},
                )
            }
        }
        composeRule.onNodeWithTag("pet_bubble_user").assertExists()
        composeRule.onNodeWithTag("pet_bubble_assistant").assertDoesNotExist()
        composeRule.onNodeWithTag("pet_chat_error").assertExists()
        composeRule.onNodeWithText(EMPTY_PET_REPLY_MESSAGE).assertExists()
        composeRule.onNodeWithTag("pet_chat_retry").assertDoesNotExist()
        assertTrue(composeRule.onAllNodesWithText("Hello").fetchSemanticsNodes().isNotEmpty())
    }
}
