package org.biflok.android.feature.automations

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import kotlinx.coroutines.runBlocking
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
class AutomationDetailScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private fun detailFixture(name: String = "automation_detail.json"): AutomationDto =
        BiflokJson.decodeFromString(AutomationDto.serializer(), automationFixture(name))

    private fun runsFixture(): List<AutomationRunDto> {
        val response =
            BiflokJson.decodeFromString(
                AutomationRunsResponse.serializer(),
                automationFixture("automation_runs.json"),
            )
        return response.runs
    }

    private fun loadedState(
        automation: AutomationDto = detailFixture(),
        runs: List<AutomationRunDto> = runsFixture(),
    ): AutomationDetailUiState =
        AutomationDetailUiState(
            ref = "11",
            loading = false,
            automation = automation,
            runs = runs,
            runsPaged = true,
            runsMore = true,
        )

    @Test
    fun rendersSummaryRunsAndConsoleButton() {
        var openedRun: Long? = null
        var consoleClicks = 0
        val state = loadedState()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationDetailScreen(
                    state = state,
                    onRetry = {},
                    onRefresh = {},
                    onAction = {},
                    onRunClick = { openedRun = it },
                    onLoadMoreRuns = {},
                    onRetryRuns = {},
                    onEditInConsole = { consoleClicks += 1 },
                )
            }
        }

        composeRule.onNodeWithText("Release watch").assertExists()
        composeRule.onNodeWithText("Active").assertExists()
        composeRule.onNodeWithText("When: Every day at 09:00").assertExists()
        composeRule.onNodeWithText("Check releases and report changes.").assertExists()
        composeRule.onNodeWithText("Nothing new.").assertExists()
        composeRule.onNodeWithTag("automation_run_502").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(502L, openedRun)

        composeRule.onNodeWithTag("automation_edit_console").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, consoleClicks)
    }

    @Test
    fun runNowAndPauseRequireConfirmation() {
        val actions = mutableListOf<AutomationAction>()
        val state = loadedState()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationDetailScreen(
                    state = state,
                    onRetry = {},
                    onRefresh = {},
                    onAction = { actions += it },
                    onRunClick = {},
                    onLoadMoreRuns = {},
                    onRetryRuns = {},
                )
            }
        }

        composeRule.onNodeWithTag("automation_run_now").performClick()
        composeRule.onNodeWithText("Run this automation now?").assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertTrue(actions.isEmpty())
        composeRule.onNodeWithText("Run this automation now?").assertDoesNotExist()

        composeRule.onNodeWithTag("automation_run_now").performClick()
        composeRule.onNodeWithText("Start run").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(AutomationAction.RunNow), actions)

        composeRule.onNodeWithTag("automation_pause").performClick()
        composeRule.onNodeWithText("Pause this automation?").assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(AutomationAction.RunNow), actions)

        composeRule.onNodeWithTag("automation_pause").performClick()
        composeRule.onNodeWithText("Pause it").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(AutomationAction.RunNow, AutomationAction.Pause), actions)
    }

    @Test
    fun pausedAutomationDisablesRunNowAndConfirmsResume() {
        val actions = mutableListOf<AutomationAction>()
        val state = loadedState(automation = detailFixture("automation_detail_paused.json"))
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationDetailScreen(
                    state = state,
                    onRetry = {},
                    onRefresh = {},
                    onAction = { actions += it },
                    onRunClick = {},
                    onLoadMoreRuns = {},
                    onRetryRuns = {},
                )
            }
        }

        composeRule.onNodeWithTag("automation_run_now").assertIsNotEnabled()
        composeRule.onNodeWithText("Resume it first to run it now.").assertExists()
        composeRule.onNodeWithTag("automation_resume").performClick()
        composeRule.onNodeWithText("Resume this automation?").assertExists()
        composeRule.onNodeWithText("Cancel").performClick()
        composeRule.waitForIdle()
        assertTrue(actions.isEmpty())

        composeRule.onNodeWithTag("automation_resume").performClick()
        composeRule.onNodeWithText("Resume it").performClick()
        composeRule.waitForIdle()
        assertEquals(listOf(AutomationAction.Resume), actions)
    }

    @Test
    fun actionErrorsNoticesAndRunsRetryAreShown() {
        var runRetries = 0
        var runMore = 0
        var current by
            mutableStateOf(
                loadedState().copy(
                    actionError = "Someone changed this since the page loaded. Reload and try again.",
                    runsError = "Database unavailable",
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationDetailScreen(
                    state = current,
                    onRetry = {},
                    onRefresh = {},
                    onAction = {},
                    onRunClick = {},
                    onLoadMoreRuns = { runMore += 1 },
                    onRetryRuns = { runRetries += 1 },
                )
            }
        }

        composeRule.onNodeWithText("Someone changed this since the page loaded. Reload and try again.").assertExists()
        composeRule.onNodeWithText("Database unavailable").assertExists()
        composeRule.onNodeWithTag("automation_runs_retry").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, runRetries)

        current = loadedState().copy(notice = "Resumed.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("automation_notice").assertExists()
        composeRule.onNodeWithText("Resumed.").assertExists()
        composeRule.onNodeWithTag("automation_runs_more").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, runMore)
        current = current.copy(notice = null)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("automation_notice").assertDoesNotExist()
    }

    @Test
    fun canceledConfirmationSendsNoRequestAndConfirmedActionsSendExactRequest() {
        val harness = AutomationsTestHarness()
        try {
            val repository = harness.repository()
            var automation = detailFixture()
            var actionCalls = 0
            var state by mutableStateOf(loadedState(automation = automation))
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    AutomationDetailScreen(
                        state = state,
                        onRetry = {},
                        onRefresh = {},
                        onAction = { action ->
                            actionCalls += 1
                            runBlocking {
                                when (action) {
                                    AutomationAction.RunNow -> repository.runNow("11")
                                    AutomationAction.Pause -> repository.pause("11", automation.rev)
                                    AutomationAction.Resume -> repository.resume("11", automation.rev)
                                }
                            }
                        },
                        onRunClick = {},
                        onLoadMoreRuns = {},
                        onRetryRuns = {},
                    )
                }
            }

            composeRule.onNodeWithTag("automation_run_now").performClick()
            composeRule.onNodeWithText("Cancel").performClick()
            composeRule.waitForIdle()
            assertEquals(0, actionCalls)
            assertEquals(0, harness.server.requestCount)

            harness.enqueueFixture("run_now.json")
            composeRule.onNodeWithTag("automation_run_now").performClick()
            composeRule.onNodeWithText("Start run").performClick()
            composeRule.waitForIdle()
            assertEquals(1, actionCalls)
            val runRequest = harness.takeRequest()
            assertEquals("POST", runRequest.method)
            assertEquals("/admin/api/hive/automations/11/run-now", runRequest.url.encodedPath)
            assertTrue(
                (BiflokJson.parseToJsonElement(checkNotNull(runRequest.body).utf8()) as kotlinx.serialization.json.JsonObject)
                    .isEmpty(),
            )

            harness.enqueueFixture("pause.json")
            composeRule.onNodeWithTag("automation_pause").performClick()
            composeRule.onNodeWithText("Pause it").performClick()
            composeRule.waitForIdle()
            assertEquals(2, actionCalls)
            val pauseRequest = harness.takeRequest()
            assertEquals("POST", pauseRequest.method)
            assertEquals("/admin/api/hive/automations/11/pause", pauseRequest.url.encodedPath)
            val pauseBody =
                BiflokJson.parseToJsonElement(checkNotNull(pauseRequest.body).utf8())
                    as kotlinx.serialization.json.JsonObject
            assertEquals(kotlinx.serialization.json.JsonPrimitive(2), pauseBody["base_rev"])

            automation = detailFixture("automation_detail_paused.json")
            state = loadedState(automation = automation)
            composeRule.waitForIdle()
            harness.enqueueFixture("resume.json")
            composeRule.onNodeWithTag("automation_resume").performClick()
            composeRule.onNodeWithText("Resume it").performClick()
            composeRule.waitForIdle()
            assertEquals(3, actionCalls)
            val resumeRequest = harness.takeRequest()
            assertEquals("POST", resumeRequest.method)
            assertEquals("/admin/api/hive/automations/11/resume", resumeRequest.url.encodedPath)
            val resumeBody =
                BiflokJson.parseToJsonElement(checkNotNull(resumeRequest.body).utf8())
                    as kotlinx.serialization.json.JsonObject
            assertEquals(kotlinx.serialization.json.JsonPrimitive(3), resumeBody["base_rev"])
        } finally {
            harness.close()
        }
    }

    @Test
    fun loadingAndDetailErrorStatesRetry() {
        var state by mutableStateOf(AutomationDetailUiState(ref = "11", loading = true))
        var retries = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                AutomationDetailScreen(
                    state = state,
                    onRetry = { retries += 1 },
                    onRefresh = {},
                    onAction = {},
                    onRunClick = {},
                    onLoadMoreRuns = {},
                    onRetryRuns = {},
                )
            }
        }
        composeRule.onNodeWithTag("automation_detail_loading").assertExists()

        state = AutomationDetailUiState(ref = "11", loading = false, error = "Not found.")
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Not found.").assertExists()
        composeRule.onNodeWithText("Retry").performClick()
        composeRule.waitForIdle()
        assertEquals(1, retries)
    }
}
