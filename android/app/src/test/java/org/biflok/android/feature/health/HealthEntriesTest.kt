package org.biflok.android.feature.health

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import kotlinx.coroutines.runBlocking
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.mailtriage.MailTriageMainDispatcherRule
import org.junit.After
import org.junit.Assert.assertEquals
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
class HealthEntriesTest {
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
    fun entriesValidateSubmitWithKeyAndKeepKeyOnError() =
        runBlocking {
            val vm = HealthEntriesViewModel(harness.repository())
            vm.onFormChange(HealthEntryForm(weightKg = "20"))
            vm.submit()
            assertTrue(
                vm.uiState.value.error!!
                    .contains("25"),
            )
            assertEquals(0, harness.server.requestCount)
            assertNull(entryFields(HealthEntryForm(kind = HealthEntryKind.Symptom, date = "bad", symptom = "x")).first)
            assertNull(
                entryFields(HealthEntryForm(kind = HealthEntryKind.Symptom, date = "2026-12-21", symptom = "x", severity = "9")).first,
            )
            assertNull(
                entryFields(
                    HealthEntryForm(kind = HealthEntryKind.Bp, date = "2026-12-21", time = "25:00", systolic = "120", diastolic = "80"),
                ).first,
            )
            assertNull(entryFields(HealthEntryForm(kind = HealthEntryKind.BodyComp, date = "2026-12-21", bodyFat = "abc")).first)
            val bp =
                entryFields(
                    HealthEntryForm(
                        kind = HealthEntryKind.Bp,
                        date = "2026-12-21",
                        time = "08:30",
                        systolic = "120",
                        diastolic = "80",
                        pulse = "65",
                    ),
                ).first!!
            assertTrue(bp.getValue("measured_at").startsWith("2026-12-21T08:30"))
            assertEquals("65", bp["pulse"])
            val comp =
                entryFields(
                    HealthEntryForm(kind = HealthEntryKind.BodyComp, date = "2026-12-21", bodyFat = "22.5", muscleMass = "55"),
                ).first!!
            assertEquals("22.5", comp["body_fat_pct"])
            assertEquals("55", comp["muscle_mass_kg"])
            val symptom =
                entryFields(
                    HealthEntryForm(
                        kind = HealthEntryKind.Symptom,
                        date = "2026-12-21",
                        symptom = " Headache ",
                        severity = "4",
                        notes = " Evenings ",
                    ),
                ).first!!
            assertEquals("Headache", symptom["symptom"])
            assertEquals("Evenings", symptom["notes"])

            val good = HealthEntryForm(date = "2026-12-21", weightKg = "67.4", source = "agent")
            vm.onFormChange(good)
            val key = vm.uiState.value.idempotencyKey
            harness.enqueue("entry_weight.json")
            vm.submit()
            harness.awaitUntil { vm.uiState.value.notice != null }
            val request = harness.takeRequest()
            assertEquals("/admin/api/health/entries/weight", request.url.encodedPath)
            assertEquals(key, request.headers["Idempotency-Key"])
            val form = checkNotNull(request.body).utf8()
            assertTrue(form.contains("date=2026-12-21") && form.contains("weight_kg=67.4") && form.contains("source=agent"))
            assertTrue(
                vm.uiState.value.notice!!
                    .contains("Saved"),
            )
            assertTrue(
                vm.uiState.value.form.weightKg
                    .isEmpty(),
            )
            assertTrue(vm.uiState.value.idempotencyKey != key)

            vm.onFormChange(good)
            val retryKey = vm.uiState.value.idempotencyKey
            harness.enqueue("conflict.json", code = 409)
            vm.submit()
            harness.awaitUntil { vm.uiState.value.error != null }
            assertEquals("Version conflict", vm.uiState.value.error)
            assertEquals("67.4", vm.uiState.value.form.weightKg)
            assertEquals(retryKey, vm.uiState.value.idempotencyKey)
            assertEquals("/admin/api/health/entries/weight", harness.takeRequest().url.encodedPath)
        }

    @Test
    fun entriesAndDataScreensForwardActions() {
        var form by mutableStateOf(HealthEntryForm())
        var submits = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                HealthEntriesScreen(
                    HealthEntriesUiState(form = form, error = "Weight must be between 25 and 300 kg."),
                    { form = it },
                    { submits++ },
                )
            }
        }
        composeRule.onNodeWithTag("health_entries_error").assertExists()
        composeRule.onNodeWithTag("health_entries_submit").performClick()
        composeRule.onNodeWithTag("health_entries_kind_bp").performClick()
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("health_entries_systolic").assertExists()
        assertEquals(HealthEntryKind.Bp, form.kind)
        assertEquals(1, submits)
    }
}
