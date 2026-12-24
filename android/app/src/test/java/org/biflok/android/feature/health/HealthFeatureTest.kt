package org.biflok.android.feature.health

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import kotlinx.coroutines.runBlocking
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.mailtriage.MailTriageMainDispatcherRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class HealthFeatureTest {
    @get:Rule
    val composeRule = createComposeRule()

    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    private lateinit var harness: HealthTestHarness

    @Before
    fun setUp() {
        harness = HealthTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun overviewViewModelLoadsLastFiveHaleMessagesAndRunsDryRun() =
        runBlocking {
            harness.enqueue("overview.json")
            harness.enqueue("routines.json")
            harness.enqueue("activity.json")
            val vm = HealthOverviewViewModel(harness.repository())
            harness.awaitUntil { !vm.uiState.value.loading && harness.server.requestCount >= 3 }

            val state = vm.uiState.value
            assertNull(state.overview?.today?.steps)
            assertEquals(5, state.messages.size)
            assertEquals("You are on track this week.", state.messages.first().text)
            assertTrue(state.routines.containsKey("morning"))
            assertFalse(state.messages.any { it.text == "Six" })

            vm.setDryRun(true)
            harness.enqueue("run.json")
            vm.runRoutine("morning")
            harness.awaitUntil { vm.uiState.value.running == null && vm.uiState.value.runMessage != null }
            assertEquals("Morning check preview", vm.uiState.value.runMessage)
        }

    @Test
    fun chatViewModelStreamsAndRestoresFailedTurn() =
        runBlocking {
            harness.enqueue("chat.sse", contentType = "text/event-stream")
            val vm = HealthChatViewModel(harness.repository())
            vm.onInputChange("Hello")
            vm.addPhoto("data:image/png;base64,abc")
            vm.send()
            harness.awaitUntil { !vm.uiState.value.streaming && vm.uiState.value.messages.size == 2 }

            val state = vm.uiState.value
            assertEquals("Hello", state.messages.first().text)
            assertEquals(listOf("data:image/png;base64,abc"), state.messages.first().images)
            assertEquals("Hi there", state.messages.last().text)

            harness.enqueue("chat_error.sse", contentType = "text/event-stream")
            vm.onInputChange("Again")
            vm.send()
            harness.awaitUntil { !vm.uiState.value.streaming && vm.uiState.value.error != null }
            assertEquals("HealthHub could not be read just now.", vm.uiState.value.error)
            assertEquals("Again", vm.uiState.value.input)
            assertEquals(2, vm.uiState.value.messages.size)
        }

    @Test
    fun overviewScreenShowsNotMeasuredFindingEvidenceAndActions() {
        val overview = BiflokJson.decodeFromString(HealthOverviewDto.serializer(), harness.fixture("overview.json"))
        var dryRun: Boolean? = null
        var ran: String? = null
        var openedChat = false
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HealthOverviewScreen(
                    state =
                        HealthOverviewUiState(
                            loading = false,
                            overview = overview,
                            routines = mapOf("morning" to HealthRoutineDto(routine = "morning")),
                            messages = listOf(HealthChatTurn(null, "Latest note")),
                        ),
                    onOpenChat = { openedChat = true },
                    onSetDryRun = { dryRun = it },
                    onRunRoutine = { ran = it },
                )
            }
        }

        val chatTop =
            composeRule
                .onNodeWithTag("health_chat_card")
                .fetchSemanticsNode()
                .positionInRoot.y
        val todayTop =
            composeRule
                .onNodeWithTag("health_today")
                .fetchSemanticsNode()
                .positionInRoot.y
        assertTrue("chat sits above today's numbers", chatTop < todayTop)
        composeRule.onNodeWithText("Steps: Not measured").assertExists()
        composeRule.onNodeWithText("Reach 60: 42.5%").assertExists()
        composeRule.onNodeWithText("Latest note").assertExists()
        composeRule.onNodeWithTag("health_finding_toggle_logging_gap").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_finding_evidence_logging_gap").assertTextContains("Days: 4", substring = true)
        composeRule.onNodeWithTag("health_dry_run").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_run_morning").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_open_chat").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(true, dryRun)
        assertEquals("morning", ran)
        assertTrue(openedChat)
    }

    @Test
    fun chatScreenShowsErrorAndForwardsComposerActions() {
        var sent = 0
        var removed: Int? = null
        var state by
            mutableStateOf(
                HealthChatUiState(
                    messages = listOf(HealthChatMessage(1, true, "Hello")),
                    input = "Hello",
                    pendingImages = listOf("data:image/png;base64,abc"),
                    error = "HealthHub could not be read just now.",
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HealthChatScreen(
                    state = state,
                    actions =
                        HealthChatActions(
                            onSend = { sent += 1 },
                            onRemovePhoto = { removed = it },
                        ),
                )
            }
        }

        composeRule.onNodeWithTag("health_chat_error").assertTextContains("HealthHub could not be read just now.")
        composeRule.onNodeWithTag("health_chat_remove_photo_0").performClick()
        composeRule.onNodeWithTag("health_chat_send").performClick()
        assertEquals(0, removed ?: -1)
        assertEquals(1, sent)
    }
}
