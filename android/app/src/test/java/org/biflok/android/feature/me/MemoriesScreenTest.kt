package org.biflok.android.feature.me

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class MemoriesScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val fixedNow: Instant = Instant.parse("2026-12-16T12:00:00Z")

    private fun activeState(): MemoriesUiState =
        MemoriesUiState(
            loading = false,
            tab = MemoryTab.Active,
            memories = MeFixtures.memoriesActive(),
        )

    private fun pendingState(): MemoriesUiState =
        MemoriesUiState(
            loading = false,
            tab = MemoryTab.Pending,
            memories = MeFixtures.memoriesPending(),
        )

    private fun hasText(text: String): Boolean =
        composeRule
            .onAllNodesWithText(text, substring = true, useUnmergedTree = true)
            .fetchSemanticsNodes()
            .isNotEmpty()

    @Test
    fun activeTabRendersCardsMetadataAndForgetsWithConfirmation() {
        val forgotten = mutableListOf<Long>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MemoriesScreen(
                    state = activeState(),
                    onRefresh = {},
                    onRetry = {},
                    onSelectTab = {},
                    onApprove = {},
                    onReject = {},
                    onForget = { forgotten += it.id },
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithText("Memories").assertExists()
        composeRule.onNodeWithTag("memories_tab_active").assertExists()
        composeRule.onNodeWithTag("memories_tab_pending").assertExists()
        composeRule.onNodeWithTag("memory_card_101").assertExists()
        composeRule.onNodeWithText("Prefers tea over coffee in the afternoon.").assertExists()
        composeRule.onNodeWithTag("memory_category_101").assertExists()
        composeRule.onNodeWithTag("memory_sensitivity_101").assertExists()
        assertTrue(hasText("Preference"))
        assertTrue(hasText("Private"))
        assertTrue(hasText("Learned by Biflok"))
        assertTrue(hasText("4 hr ago"))
        composeRule.onNodeWithTag("memory_card_102").assertExists()
        composeRule.onNodeWithText("Works from home on Thursdays.").assertExists()
        assertTrue(hasText("Saved by you"))
        assertTrue(hasText("18 hr ago"))
        composeRule.onNodeWithTag("memory_sensitivity_102").assertDoesNotExist()

        composeRule.onNodeWithTag("memory_forget_101").performClick()
        composeRule.onNodeWithText("Forget this memory?").assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertTrue(forgotten.isEmpty())
        composeRule.onNodeWithText("Forget this memory?").assertDoesNotExist()

        composeRule.onNodeWithTag("memory_forget_101").performClick()
        composeRule.onNodeWithText("Forget it").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(101L), forgotten)
    }

    @Test
    fun pendingTabApprovesDirectlyAndRejectsWithConfirmation() {
        val approved = mutableListOf<Long>()
        val rejected = mutableListOf<Long>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MemoriesScreen(
                    state = pendingState(),
                    onRefresh = {},
                    onRetry = {},
                    onSelectTab = {},
                    onApprove = { approved += it.id },
                    onReject = { rejected += it.id },
                    onForget = {},
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithTag("memory_card_301").assertExists()
        composeRule.onNodeWithText("Might be training for a marathon.").assertExists()
        composeRule.onNodeWithTag("memory_approve_301").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(301L), approved)

        composeRule.onNodeWithTag("memory_reject_301").performClick()
        composeRule.onNodeWithText("Reject this memory?").assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertTrue(rejected.isEmpty())

        composeRule.onNodeWithTag("memory_reject_301").performClick()
        composeRule.onNodeWithText("Reject it").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(301L), rejected)
    }

    @Test
    fun tabClickSelectsPending() {
        val selected = mutableListOf<MemoryTab>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MemoriesScreen(
                    state = activeState(),
                    onRefresh = {},
                    onRetry = {},
                    onSelectTab = { selected += it },
                    onApprove = {},
                    onReject = {},
                    onForget = {},
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithTag("memories_tab_pending").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(MemoryTab.Pending), selected)
    }

    @Test
    fun showsLoadingEmptyErrorRetryAndStatusCopy() {
        var state by mutableStateOf(MemoriesUiState(loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MemoriesScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onSelectTab = {},
                    onApprove = {},
                    onReject = {},
                    onForget = {},
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithTag("memories_loading").assertExists()

        state = MemoriesUiState(loading = false, tab = MemoryTab.Active, memories = emptyList())
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("memories_empty").assertExists()
        composeRule.onNodeWithText("No memories yet").assertExists()

        state = MemoriesUiState(loading = false, tab = MemoryTab.Pending, memories = emptyList())
        composeRule.waitForIdle()
        composeRule.onNodeWithText("No suggestions to review").assertExists()

        state = MemoriesUiState(loading = false, error = "Biflok is unavailable.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("memories_error").assertExists()
        composeRule.onNodeWithText("Biflok is unavailable.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun showsInlineErrorNoticeAndActionError() {
        var state by
            mutableStateOf(
                activeState().copy(
                    error = "Refresh failed",
                    notice = "Forgotten.",
                    actionError = "Reload this memory before saving",
                ),
            )
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                MemoriesScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onSelectTab = {},
                    onApprove = {},
                    onReject = {},
                    onForget = {},
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithTag("memories_inline_error").assertExists()
        composeRule.onNodeWithTag("memories_notice").assertExists()
        composeRule.onNodeWithTag("memories_action_error").assertExists()
        composeRule.onNodeWithText("Forgotten.").assertExists()
        composeRule.onNodeWithTag("memories_action_retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
        composeRule.onNodeWithTag("memories_inline_error_retry").performClick()
        composeRule.waitForIdle()
        assertEquals(2, retries)

        state = state.copy(error = null, notice = null, actionError = null)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("memories_inline_error").assertDoesNotExist()
        composeRule.onNodeWithTag("memories_notice").assertDoesNotExist()
        composeRule.onNodeWithTag("memories_action_error").assertDoesNotExist()
    }

    @Test
    fun canceledConfirmationsSendNoRequestAndConfirmedActionsSendExactRequests() {
        val harness = MeTestHarness()
        try {
            val repository = harness.repository()
            val calls = mutableListOf<String>()
            var state by mutableStateOf(activeState())
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    MemoriesScreen(
                        state = state,
                        onRefresh = {},
                        onRetry = {},
                        onSelectTab = {},
                        onApprove = { memory ->
                            calls += "approve:${memory.id}"
                            runBlocking {
                                repository.changeMemory(
                                    MemoryAction.Approve,
                                    memory.id,
                                    memory.updatedAt.orEmpty(),
                                )
                            }
                        },
                        onReject = { memory ->
                            calls += "reject:${memory.id}"
                            runBlocking {
                                repository.changeMemory(
                                    MemoryAction.Reject,
                                    memory.id,
                                    memory.updatedAt.orEmpty(),
                                )
                            }
                        },
                        onForget = { memory ->
                            calls += "forget:${memory.id}"
                            runBlocking {
                                repository.changeMemory(
                                    MemoryAction.Forget,
                                    memory.id,
                                    memory.updatedAt.orEmpty(),
                                )
                            }
                        },
                        now = fixedNow,
                    )
                }
            }

            composeRule.onNodeWithTag("memory_forget_101").performClick()
            composeRule.onNodeWithText("Cancel").performClick()
            composeRule.waitForIdle()
            assertTrue(calls.isEmpty())
            assertEquals(0, harness.server.requestCount)

            harness.enqueueFixture("memory_forget.json")
            composeRule.onNodeWithTag("memory_forget_101").performClick()
            composeRule.onNodeWithText("Forget it").performClick()
            composeRule.waitForIdle()
            assertEquals(listOf("forget:101"), calls)
            val forgetRequest = harness.takeRequest()
            assertEquals("POST", forgetRequest.method)
            assertEquals("/admin/api/me/memories/forget", forgetRequest.url.encodedPath)
            val forgetBody = parseBody(forgetRequest)
            assertEquals(JsonPrimitive(101), forgetBody["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T07:30:00Z"), forgetBody["updated_at"])

            state = pendingState()
            composeRule.waitForIdle()
            harness.enqueueFixture("memory_approve.json")
            composeRule.onNodeWithTag("memory_approve_301").performClick()
            composeRule.waitForIdle()
            assertEquals(listOf("forget:101", "approve:301"), calls)
            val approveRequest = harness.takeRequest()
            assertEquals("POST", approveRequest.method)
            assertEquals("/admin/api/me/memories/approve", approveRequest.url.encodedPath)
            val approveBody = parseBody(approveRequest)
            assertEquals(JsonPrimitive(301), approveBody["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T08:15:00Z"), approveBody["updated_at"])

            composeRule.onNodeWithTag("memory_reject_302").performClick()
            composeRule.onNodeWithText("Cancel").performClick()
            composeRule.waitForIdle()
            assertEquals(2, calls.size)
            assertEquals(2, harness.server.requestCount)

            harness.enqueueFixture("memory_reject.json")
            composeRule.onNodeWithTag("memory_reject_302").performClick()
            composeRule.onNodeWithText("Reject it").performClick()
            composeRule.waitForIdle()
            assertEquals(listOf("forget:101", "approve:301", "reject:302"), calls)
            val rejectRequest = harness.takeRequest()
            assertEquals("POST", rejectRequest.method)
            assertEquals("/admin/api/me/memories/reject", rejectRequest.url.encodedPath)
            val rejectBody = parseBody(rejectRequest)
            assertEquals(JsonPrimitive(302), rejectBody["memory_id"])
            assertEquals(JsonPrimitive("2026-12-16T06:00:00Z"), rejectBody["updated_at"])
        } finally {
            harness.close()
        }
    }

    private fun parseBody(request: mockwebserver3.RecordedRequest) =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

    @Test
    fun helpersCoverLabelsAndMemoryFormatters() {
        assertNotNull(memoryCategoryLabel("fact"))
        assertEquals("Fact", memoryCategoryLabel("fact"))
        assertEquals("Preference", memoryCategoryLabel("preference"))
        assertEquals("Event", memoryCategoryLabel("event"))
        assertEquals("Routine", memoryCategoryLabel("routine"))
        assertEquals("Learned by Biflok", memorySourceLabel("learned"))
        assertEquals("Saved by you", memorySourceLabel("explicit"))
        assertEquals("In use", memoryStatusLabel("active"))
        assertEquals("Waiting for you", memoryStatusLabel("pending"))
        assertEquals("Rejected", memoryStatusLabel("rejected"))
        assertEquals("Forgotten", memoryStatusLabel("forgotten"))
    }
}
