package org.biflok.android.feature.me

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeLeft
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class RemindersScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val fixedNow: Instant = Instant.parse("2026-12-16T12:00:00Z")

    private fun loadedState(): RemindersUiState =
        RemindersUiState(
            loading = false,
            upcoming = MeFixtures.jobsUpcoming(),
            delivered = MeFixtures.jobsHistory(),
            schedules = MeFixtures.schedules(),
        )

    private fun hasText(text: String): Boolean =
        composeRule
            .onAllNodesWithText(text, substring = true, useUnmergedTree = true)
            .fetchSemanticsNodes()
            .isNotEmpty()

    private fun scrollTo(tag: String) {
        composeRule.onNodeWithTag("reminders_list").performScrollToNode(hasTestTag(tag))
        composeRule.waitForIdle()
    }

    @Test
    fun rendersUpcomingDeliveredSchedulesAndStates() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RemindersScreen(
                    state = loadedState(),
                    onRefresh = {},
                    onRetry = {},
                    onAcknowledge = {},
                    onSnooze = { _, _ -> },
                    onPauseSchedule = {},
                    onResumeSchedule = {},
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithTag("reminders_screen").assertExists()
        composeRule.onNodeWithText("Reminders").assertExists()
        assertTrue(hasText("Upcoming"))
        assertTrue(hasText("Call the dentist before noon."))
        assertTrue(hasText("Pasta timer"))

        scrollTo("job_card_41")
        assertTrue(hasText("Take out the bins."))
        assertTrue(hasText("Sent via phone"))
        composeRule.onNodeWithTag("job_acknowledge_41").assertExists()
        composeRule.onNodeWithTag("job_snooze_41").assertExists()
        assertTrue(hasText("Due"))
        composeRule.onNodeWithTag("reminders_list").performScrollToNode(hasText("Snoozed", substring = true))
        composeRule.waitForIdle()
        assertTrue(hasText("Delivered"))
        assertTrue(hasText("Snoozed until") || hasText("Snoozed"))

        scrollTo("job_card_42")
        assertTrue(hasText("Inbox only"))
        composeRule.onNodeWithTag("job_acknowledge_42").assertDoesNotExist()
        composeRule.onNodeWithTag("job_snooze_42").assertDoesNotExist()
        assertTrue(hasText("Acknowledged"))

        scrollTo("job_card_43")
        assertTrue(hasText("Sent via Matrix"))
        composeRule.onNodeWithTag("job_acknowledge_43").assertExists()
        composeRule.onNodeWithTag("job_snooze_43").assertDoesNotExist()
        assertTrue(hasText("Snoozed until"))

        scrollTo("job_card_44")
        assertTrue(hasText("Cancelled"))

        scrollTo("schedule_card_7")
        assertTrue(hasText("Bin day"))
        assertTrue(hasText("every Tuesday at 07:00"))
        assertTrue(hasText("Via Phone"))
        compareText("schedule_state_7", "On")
        composeRule.onNodeWithTag("schedule_pause_7").assertExists()
        composeRule.onNodeWithTag("schedule_resume_7").assertDoesNotExist()

        scrollTo("schedule_card_8")
        compareText("schedule_state_8", "Off")
        composeRule.onNodeWithTag("schedule_resume_8").assertExists()
        composeRule.onNodeWithTag("schedule_pause_8").assertDoesNotExist()
        assertTrue(hasText("Area office"))

        scrollTo("schedule_card_9")
        compareText("schedule_state_9", "Calendar")
        assertTrue(hasText("Managed by its connected calendar."))
        composeRule.onNodeWithTag("schedule_pause_9").assertDoesNotExist()
        composeRule.onNodeWithTag("schedule_resume_9").assertDoesNotExist()

        scrollTo("schedule_card_10")
        compareText("schedule_state_10", "Paused")
        composeRule.onNodeWithTag("schedule_resume_10").assertExists()
        composeRule.onNodeWithTag("schedule_pause_10").assertDoesNotExist()
    }

    private fun compareText(
        tag: String,
        expected: String,
    ) {
        composeRule.onNodeWithTag(tag).assertExists()
        assertTrue(
            composeRule
                .onAllNodesWithText(expected, useUnmergedTree = true)
                .fetchSemanticsNodes()
                .isNotEmpty(),
        )
    }

    @Test
    fun jobActionsInvokeCallbacksAndScheduleActionsRequireConfirmation() {
        val acknowledged = mutableListOf<Long>()
        val snoozed = mutableListOf<Pair<Long, Int>>()
        val paused = mutableListOf<Long>()
        val resumed = mutableListOf<Long>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RemindersScreen(
                    state = loadedState(),
                    onRefresh = {},
                    onRetry = {},
                    onAcknowledge = { acknowledged += it },
                    onSnooze = { id, minutes -> snoozed += id to minutes },
                    onPauseSchedule = { paused += it },
                    onResumeSchedule = { resumed += it },
                    now = fixedNow,
                )
            }
        }

        scrollTo("job_acknowledge_41")
        composeRule.onNodeWithTag("job_acknowledge_41").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(41L), acknowledged)

        composeRule.onNodeWithTag("job_snooze_41").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(41L to 10), snoozed)

        scrollTo("schedule_pause_7")
        composeRule.onNodeWithTag("schedule_pause_7").performClick()
        composeRule.onNodeWithText("Pause this reminder?").assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertTrue(paused.isEmpty())
        composeRule.onNodeWithText("Pause this reminder?").assertDoesNotExist()

        composeRule.onNodeWithTag("schedule_pause_7").performClick()
        composeRule.onNodeWithText("Pause it").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(7L), paused)

        scrollTo("schedule_resume_8")
        composeRule.onNodeWithTag("schedule_resume_8").performClick()
        composeRule.onNodeWithText("Resume this reminder?").assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertTrue(resumed.isEmpty())

        composeRule.onNodeWithTag("schedule_resume_8").performClick()
        composeRule.onNodeWithText("Resume it").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(8L), resumed)
    }

    @Test
    fun swipingDeliveredReminderAcknowledgesOnceAndBusyOrNonAcknowledgeableRowsIgnoreSwipes() {
        val acknowledged = mutableListOf<Long>()
        var state by mutableStateOf(loadedState())
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RemindersScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = {},
                    onAcknowledge = { acknowledged += it },
                    onSnooze = { _, _ -> },
                    onPauseSchedule = {},
                    onResumeSchedule = {},
                    now = fixedNow,
                )
            }
        }

        scrollTo("job_swipe_41")
        composeRule.onNodeWithTag("job_swipe_41").performTouchInput { swipeLeft() }
        composeRule.waitForIdle()
        assertEquals(listOf(41L), acknowledged)

        scrollTo("job_card_42")
        composeRule.onNodeWithTag("job_card_42").performTouchInput { swipeLeft() }
        composeRule.waitForIdle()
        assertEquals(listOf(41L), acknowledged)
        composeRule.onNodeWithTag("job_swipe_42").assertDoesNotExist()

        state = loadedState().copy(busyJobId = 41L)
        composeRule.waitForIdle()
        scrollTo("job_swipe_41")
        composeRule.onNodeWithTag("job_swipe_41").performTouchInput { swipeLeft() }
        composeRule.waitForIdle()
        assertEquals(listOf(41L), acknowledged)
    }

    @Test
    fun inFlightJobDisablesEveryDeliveredJobAction() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RemindersScreen(
                    state = loadedState().copy(busyJobId = 41L),
                    onRefresh = {},
                    onRetry = {},
                    onAcknowledge = {},
                    onSnooze = { _, _ -> },
                    onPauseSchedule = {},
                    onResumeSchedule = {},
                    now = fixedNow,
                )
            }
        }

        scrollTo("job_card_41")
        composeRule.onNodeWithTag("job_acknowledge_41").assertIsNotEnabled()
        composeRule.onNodeWithTag("job_snooze_41").assertIsNotEnabled()

        scrollTo("job_card_43")
        composeRule.onNodeWithTag("job_acknowledge_43").assertIsNotEnabled()

        scrollTo("schedule_resume_8")
        composeRule.onNodeWithTag("schedule_resume_8").assertIsNotEnabled()
    }

    @Test
    fun showsLoadingEmptyErrorAndRetry() {
        var state by mutableStateOf(RemindersUiState(loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RemindersScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onAcknowledge = {},
                    onSnooze = { _, _ -> },
                    onPauseSchedule = {},
                    onResumeSchedule = {},
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithTag("reminders_loading").assertExists()

        state = RemindersUiState(loading = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("reminders_empty").assertExists()
        composeRule.onNodeWithText("No reminders yet").assertExists()

        state =
            RemindersUiState(
                loading = false,
                error = "Biflok could not be reached. Check the connection and try again.",
            )
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("reminders_error").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }

    @Test
    fun showsInlineErrorNoticeAndActionError() {
        var state by
            mutableStateOf(
                loadedState().copy(
                    error = "Refresh failed",
                    notice = "Marked as received.",
                    actionError = "Input should be less than or equal to 1440",
                ),
            )
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                RemindersScreen(
                    state = state,
                    onRefresh = {},
                    onRetry = { retries += 1 },
                    onAcknowledge = {},
                    onSnooze = { _, _ -> },
                    onPauseSchedule = {},
                    onResumeSchedule = {},
                    now = fixedNow,
                )
            }
        }

        composeRule.onNodeWithTag("reminders_inline_error").assertExists()
        composeRule.onNodeWithTag("reminders_notice").assertExists()
        composeRule.onNodeWithTag("reminders_action_error").assertExists()
        composeRule.onNodeWithText("Marked as received.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)

        state = state.copy(error = null, notice = null, actionError = null)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("reminders_inline_error").assertDoesNotExist()
        composeRule.onNodeWithTag("reminders_notice").assertDoesNotExist()
        composeRule.onNodeWithTag("reminders_action_error").assertDoesNotExist()
    }

    @Test
    fun canceledConfirmationsSendNoRequestAndConfirmedActionsSendExactRequests() {
        val harness = MeTestHarness()
        try {
            val repository = harness.repository()
            val calls = mutableListOf<String>()
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    RemindersScreen(
                        state = loadedState(),
                        onRefresh = {},
                        onRetry = {},
                        onAcknowledge = { id ->
                            calls += "ack:$id"
                            runBlocking { repository.acknowledgeJob(id) }
                        },
                        onSnooze = { id, minutes ->
                            calls += "snooze:$id:$minutes"
                            runBlocking { repository.snoozeJob(id, minutes) }
                        },
                        onPauseSchedule = { id ->
                            calls += "pause:$id"
                            runBlocking { repository.pauseSchedule(id) }
                        },
                        onResumeSchedule = { id ->
                            calls += "resume:$id"
                            runBlocking { repository.resumeSchedule(id) }
                        },
                        now = fixedNow,
                    )
                }
            }

            scrollTo("schedule_pause_7")
            composeRule.onNodeWithTag("schedule_pause_7").performClick()
            composeRule.onNodeWithText("Cancel").performClick()
            composeRule.waitForIdle()
            assertTrue(calls.isEmpty())
            assertEquals(0, harness.server.requestCount)

            harness.enqueueFixture("schedule_pause.json")
            composeRule.onNodeWithTag("schedule_pause_7").performClick()
            composeRule.onNodeWithText("Pause it").performClick()
            composeRule.waitForIdle()
            assertEquals(listOf("pause:7"), calls)
            val pauseRequest = harness.takeRequest()
            assertEquals("POST", pauseRequest.method)
            assertEquals("/admin/api/me/schedules/7/pause", pauseRequest.url.encodedPath)
            assertTrue(
                BiflokJson.parseToJsonElement(checkNotNull(pauseRequest.body).utf8()).jsonObject.isEmpty(),
            )

            scrollTo("schedule_resume_8")
            composeRule.onNodeWithTag("schedule_resume_8").performClick()
            composeRule.onNodeWithText("Cancel").performClick()
            composeRule.waitForIdle()
            assertEquals(1, calls.size)
            assertEquals(0, harness.server.requestCount - 1)

            harness.enqueueFixture("schedule_resume.json")
            composeRule.onNodeWithTag("schedule_resume_8").performClick()
            composeRule.onNodeWithText("Resume it").performClick()
            composeRule.waitForIdle()
            assertEquals(listOf("pause:7", "resume:8"), calls)
            val resumeRequest = harness.takeRequest()
            assertEquals("POST", resumeRequest.method)
            assertEquals("/admin/api/me/schedules/8/resume", resumeRequest.url.encodedPath)
            assertTrue(
                BiflokJson.parseToJsonElement(checkNotNull(resumeRequest.body).utf8()).jsonObject.isEmpty(),
            )

            scrollTo("job_acknowledge_41")
            harness.enqueueFixture("job_acknowledge.json")
            composeRule.onNodeWithTag("job_acknowledge_41").performClick()
            composeRule.waitForIdle()
            val ackRequest = harness.takeRequest()
            assertEquals("POST", ackRequest.method)
            assertEquals("/admin/api/me/jobs/41/acknowledge", ackRequest.url.encodedPath)
            assertTrue(BiflokJson.parseToJsonElement(checkNotNull(ackRequest.body).utf8()).jsonObject.isEmpty())

            harness.enqueueFixture("job_snooze.json")
            composeRule.onNodeWithTag("job_snooze_41").performClick()
            composeRule.waitForIdle()
            val snoozeRequest = harness.takeRequest()
            assertEquals("POST", snoozeRequest.method)
            assertEquals("/admin/api/me/jobs/41/snooze", snoozeRequest.url.encodedPath)
            val orderBody = BiflokJson.parseToJsonElement(checkNotNull(snoozeRequest.body).utf8()).jsonObject
            assertEquals(JsonPrimitive(10), orderBody["minutes"])
            assertEquals(listOf("pause:7", "resume:8", "ack:41", "snooze:41:10"), calls)
        } finally {
            harness.close()
        }
    }
}
