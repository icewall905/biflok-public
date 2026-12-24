package org.biflok.android.feature.health

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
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
class HealthDataTest {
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
    fun dataLoadsCreatesEditsConflictsDeletesAndConfirms() =
        runBlocking {
            harness.enqueue("facts.json")
            harness.enqueue("goals.json")
            val vm = HealthDataViewModel(harness.repository())
            harness.awaitUntil { !vm.uiState.value.loading }
            assertEquals(3, vm.uiState.value.facts.size)
            assertEquals(2, vm.uiState.value.goals.size)
            assertEquals("/admin/api/health/facts", harness.takeRequest().url.encodedPath)
            assertEquals("/admin/api/health/goals", harness.takeRequest().url.encodedPath)

            vm.openCreate()
            vm.onDraftChange(HealthFactDraft(kind = "note", title = "Hydration", valueNum = "2", unit = "L", observedOn = "2026-12-21"))
            harness.enqueue("fact.json")
            vm.saveDraft()
            harness.awaitUntil { vm.uiState.value.draft == null && vm.uiState.value.notice == "Fact saved." }
            val create = harness.takeRequest()
            assertEquals("POST", create.method)
            assertTrue(
                checkNotNull(create.body).utf8().contains("\"kind\":\"note\"") &&
                    checkNotNull(create.body).utf8().contains("\"title\":\"Hydration\""),
            )
            assertEquals(4, vm.uiState.value.facts.size)

            vm.openEdit(
                vm.uiState.value.facts
                    .first(),
            )
            vm.onDraftChange(
                vm.uiState.value.draft!!
                    .copy(title = "Updated"),
            )
            harness.enqueue("fact_updated.json")
            vm.saveDraft()
            harness.awaitUntil {
                vm.uiState.value.draft == null &&
                    vm.uiState.value.facts
                        .first()
                        .title == "Pollen allergy (updated)"
            }
            val update = harness.takeRequest()
            assertEquals("PUT", update.method)
            assertEquals("/admin/api/health/facts/1", update.url.encodedPath)
            assertTrue(
                checkNotNull(update.body).utf8().contains("\"version\":2") &&
                    checkNotNull(update.body).utf8().contains("\"title\":\"Updated\""),
            )

            vm.openEdit(
                vm.uiState.value.facts
                    .first(),
            )
            vm.onDraftChange(
                vm.uiState.value.draft!!
                    .copy(title = "Kept edit"),
            )
            harness.enqueue("conflict.json", code = 409)
            harness.enqueue("facts_reloaded.json")
            vm.saveDraft()
            harness.awaitUntil {
                vm.uiState.value.draftError
                    ?.contains("Version conflict") == true
            }
            harness.takeRequest()
            assertEquals("/admin/api/health/facts", harness.takeRequest().url.encodedPath)
            assertEquals(
                "Kept edit",
                vm.uiState.value.draft
                    ?.title,
            )
            assertEquals(
                3,
                vm.uiState.value.draft
                    ?.version,
            )
            harness.enqueue("fact_updated.json")
            vm.saveDraft()
            harness.awaitUntil { vm.uiState.value.draft == null && vm.uiState.value.notice == "Fact saved." }
            assertTrue(checkNotNull(harness.takeRequest().body).utf8().contains("\"version\":3"))

            val fact2 =
                vm.uiState.value.facts
                    .first { it.id == 2L }
            harness.enqueue("", body = "{\"deleted\":2}")
            vm.deleteFact(fact2)
            harness.awaitUntil { vm.uiState.value.notice == "Fact deleted." }
            assertEquals("DELETE", harness.takeRequest().method)
            assertFalse(
                vm.uiState.value.facts
                    .any { it.id == 2L },
            )

            val fact3 =
                vm.uiState.value.facts
                    .first { it.id == 3L }
            harness.enqueue("fact_confirmed.json")
            vm.confirmFact(fact3)
            harness.awaitUntil { vm.uiState.value.notice == "Fact confirmed." }
            assertEquals("/admin/api/health/facts/3/confirm", harness.takeRequest().url.encodedPath)
            assertNotNull(
                vm.uiState.value.facts
                    .first { it.id == 3L }
                    .confirmedAt,
            )

            harness.enqueue("", code = 500, body = "{\"detail\":\"Database unavailable\"}")
            vm.refresh()
            harness.awaitUntil { !vm.uiState.value.loading && vm.uiState.value.error == "Database unavailable" }
            harness.takeRequest()
            harness.enqueue("", body = "[]")
            harness.enqueue("", body = "[]")
            vm.retry()
            harness.awaitUntil { !vm.uiState.value.loading && vm.uiState.value.error == null }
            assertTrue(
                vm.uiState.value.facts
                    .isEmpty() &&
                    vm.uiState.value.goals
                        .isEmpty(),
            )
        }

    @Test
    fun dataScreenForwardsActionsAndShowsEmptyAndErrorStates() {
        val fact = HealthFactDto(id = 1, kind = "allergy", title = "Pollen", source = "hale", confirmedAt = null)
        var added = 0
        var edited: Long? = null
        var confirmed: Long? = null
        var deleted: Long? = null
        var web = 0
        var state by
            mutableStateOf(
                HealthDataUiState(
                    loading = false,
                    facts = listOf(fact),
                    goals = listOf(HealthGoalDto(id = 10, title = "Reach 60", progressPct = 42.5)),
                ),
            )
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HealthDataScreen(
                    state = state,
                    onAdd = { added++ },
                    onEdit = { edited = it.id },
                    onConfirm = { confirmed = it.id },
                    onDelete = { deleted = it.id },
                    onOpenConsole = { web++ },
                )
            }
        }
        composeRule.onNodeWithText("Reach 60: 42.5%").assertExists()
        composeRule.onNodeWithTag("health_fact_add").performClick()
        composeRule.onNodeWithTag("health_fact_edit_1").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_fact_confirm_1").performScrollTo().performClick()
        composeRule.onNodeWithTag("health_fact_delete_1").performScrollTo().performClick()
        composeRule.onNodeWithText("Delete this fact?").assertExists()
        composeRule.onNode(hasText("Delete") and hasAnyAncestor(isDialog())).performClick()
        composeRule.onNodeWithTag("health_data_manage_web").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, added)
        assertEquals(1L, edited)
        assertEquals(1L, confirmed)
        assertEquals(1L, deleted)
        assertEquals(1, web)

        state = HealthDataUiState(loading = false)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("health_data_facts_empty").assertExists()
        composeRule.onNodeWithTag("health_data_goals_empty").assertExists()
        state = HealthDataUiState(loading = false, error = "Biflok is unavailable.")
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("health_data_error").assertExists()
    }
}
