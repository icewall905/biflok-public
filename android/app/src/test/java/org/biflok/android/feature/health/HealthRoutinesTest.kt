package org.biflok.android.feature.health

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import kotlinx.coroutines.runBlocking
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.mailtriage.MailTriageMainDispatcherRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class HealthRoutinesTest {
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
    fun routinesLoadSaveConflictRefreshAndRunDry() =
        runBlocking {
            harness.enqueue("routines.json")
            harness.enqueue("overview.json")
            val vm = HealthRoutinesViewModel(harness.repository())
            harness.awaitUntil {
                !vm.uiState.value.loading &&
                    vm.uiState.value.routines
                        .singleOrNull()
                        ?.nextDue != null
            }
            val row =
                vm.uiState.value.routines
                    .single()
            assertEquals("/admin/api/health/routines", harness.takeRequest().url.encodedPath)
            assertEquals("/admin/api/health/overview", harness.takeRequest().url.encodedPath)
            assertEquals("2026-12-22T06:00:00+00:00", row.nextDue)
            assertNotNull(routineUpdate(routineDraft(row).copy(atTime = "25:00"), 4).second)
            assertNotNull(routineUpdate(routineDraft(row).copy(weekday = "7"), 4).second)
            assertNotNull(routineUpdate(routineDraft(row).copy(delivery = "bad"), 4).second)
            assertNotNull(routineUpdate(routineDraft(row).copy(config = "[]"), 4).second)

            vm.setDryRun(true)
            harness.enqueue("run.json")
            vm.run("morning")
            harness.awaitUntil { vm.uiState.value.runResults["morning"] != null }
            val runRequest = harness.takeRequest()
            assertEquals("/admin/api/health/routines/morning/run", runRequest.url.encodedPath)
            assertTrue(checkNotNull(runRequest.body).utf8().contains("\"dry_run\":true"))
            val result =
                vm.uiState.value.runResults
                    .getValue("morning")
            assertTrue(result.contains("Status: dry_run") && result.contains("Morning check preview"))

            vm.onDraftChange(
                "morning",
                routineDraft(row).copy(enabled = false, atTime = "08:30", weekday = "6", delivery = "inbox", config = "{}"),
            )
            harness.enqueue("routine.json")
            vm.save("morning")
            harness.awaitUntil { vm.uiState.value.saving == null && vm.uiState.value.notice != null }
            val put = harness.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/health/routines/morning", put.url.encodedPath)
            val putBody = checkNotNull(put.body).utf8()
            assertTrue(putBody.contains("\"version\":4") && putBody.contains("\"enabled\":false"))
            assertTrue(
                putBody.contains(
                    "\"at_time\":\"08:30\"",
                ) &&
                    putBody.contains("\"weekday\":6") &&
                    putBody.contains("\"delivery\":\"inbox\""),
            )
            assertEquals(
                5,
                vm.uiState.value.routines
                    .single()
                    .version,
            )

            vm.onDraftChange(
                "morning",
                vm.uiState.value.drafts
                    .getValue("morning")
                    .copy(atTime = "09:15"),
            )
            harness.enqueue("conflict.json", code = 409)
            harness.enqueue("routines_reloaded.json")
            vm.save("morning")
            harness.awaitUntil {
                vm.uiState.value.actionError
                    ?.contains("Version conflict") == true &&
                    vm.uiState.value.routines
                        .single()
                        .version == 5
            }
            assertEquals("PUT", harness.takeRequest().method)
            assertEquals("/admin/api/health/routines", harness.takeRequest().url.encodedPath)
            assertEquals(
                "09:15",
                vm.uiState.value.drafts
                    .getValue("morning")
                    .atTime,
            )
            harness.enqueue("routine.json")
            vm.save("morning")
            harness.awaitUntil { vm.uiState.value.notice == "Morning saved." && vm.uiState.value.saving == null }
            assertTrue(checkNotNull(harness.takeRequest().body).utf8().contains("\"version\":5"))
        }

    @Test
    fun routinesAndOverviewScreensForwardActions() {
        val row =
            HealthRoutineDto(
                routine = "morning",
                enabled = true,
                atTime = "07:00",
                delivery = "notify",
                lastStatus = "ok",
                nextDue = "2026-12-22T06:00:00+00:00",
                version = 4,
            )
        var state by
            mutableStateOf(
                HealthRoutinesUiState(
                    loading = false,
                    routines = listOf(row),
                    drafts = mapOf("morning" to routineDraft(row)),
                    runResults = mapOf("morning" to "Status: dry_run\nMorning check preview"),
                ),
            )
        var dry: Boolean? = null
        var draft: HealthRoutineDraft? = null
        var saved: String? = null
        var ran: String? = null
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HealthRoutinesScreen(
                    state = state,
                    onSetDryRun = { dry = it },
                    onDraftChange = { _, value -> draft = value },
                    onSave = { saved = it },
                    onRun = { ran = it },
                )
            }
        }
        composeRule.onNodeWithText("Morning · Ok").assertExists()
        composeRule.onNodeWithTag("health_routines_dry_run").performClick()
        composeRule.onNodeWithTag("health_routine_enabled_morning").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_routine_save_morning").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_routine_run_morning").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_routine_result_morning").performScrollTo().assertExists()
        composeRule.waitForIdle()
        assertEquals(true, dry)
        assertFalse(draft?.enabled ?: true)
        assertEquals("morning", saved)
        assertEquals("morning", ran)
        state = HealthRoutinesUiState(loading = false, error = "Biflok is unavailable.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("health_routines_error").assertExists()
        state = HealthRoutinesUiState(loading = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("health_routines_empty").assertExists()
    }

    @Test
    fun overviewScreenForwardsEntriesDataAndRoutines() {
        var opened = ""
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HealthOverviewScreen(
                    HealthOverviewUiState(loading = false, overview = HealthOverviewDto()),
                    onOpenEntries = { opened = "entries" },
                    onOpenData = { opened = "data" },
                    onOpenRoutines = { opened = "routines" },
                )
            }
        }
        composeRule.onNodeWithTag("health_open_entries").performClick()
        composeRule.waitForIdle()
        assertEquals("entries", opened)
        composeRule.onNodeWithTag("health_open_data").performClick()
        composeRule.waitForIdle()
        assertEquals("data", opened)
        composeRule.onNodeWithTag("health_open_routines").performClick()
        composeRule.waitForIdle()
        assertEquals("routines", opened)
    }
}
