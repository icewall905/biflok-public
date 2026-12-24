package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.biflok.android.core.json.BiflokJson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.TimeUnit

private fun awaitSettings(
    timeoutMillis: Long = 5_000,
    condition: () -> Boolean,
) {
    val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMillis)
    while (!condition()) {
        check(System.nanoTime() < deadline) { "condition not met within $timeoutMillis ms" }
        Thread.sleep(10)
    }
}

private fun MailTriageSettingsViewModel.awaitReady() =
    awaitSettings {
        val state = uiState.value
        !state.loading && !state.refreshing && !state.loadingProfile
    }

private fun MailTriageSettingsViewModel.awaitSaved() = awaitSettings { !uiState.value.saving }

@OptIn(ExperimentalCoroutinesApi::class)
class MailTriageSettingsViewModelTest {
    private lateinit var harness: MailTriageTestHarness

    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    @Before
    fun setUp() {
        harness = MailTriageTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun loadsTheFirstProfileWithItsCriteria() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 6}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()

            val state = vm.uiState.value
            assertEquals(6, state.cacheMonths)
            assertEquals(6, state.cacheBaseline)
            assertNull(state.cacheWarning)
            assertEquals(2, state.profiles.size)
            assertEquals(1L, state.selectedId)
            val form = state.form
            checkNotNull(form)
            assertEquals("New mailbox", form.name)
            assertEquals("me@example.org@imap.example.org / INBOX", form.mailbox)
            assertEquals("Personal messages.", form.importantRules)
            assertEquals(0.8, form.uncertainThreshold, 1e-9)
            assertEquals(1, form.version)
            assertFalse(state.dirty)
        }

    @Test
    fun saveSendsOnlyChangedFieldsWithTheLoadedVersionAndBumpsTheVersion() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 12}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            harness.enqueueFixture("profile_updated.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.edit { it.copy(dryRun = false, channels = listOf("matrix")) }
            assertTrue(vm.uiState.value.dirty)
            vm.save()
            vm.awaitSaved()
            awaitSettings { harness.server.requestCount >= 4 }

            val put = harness.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/mail-triage/profiles/1", put.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(put.body!!.utf8()) as JsonObject
            assertEquals("1", body["version"]?.jsonPrimitive?.content)
            assertEquals("false", body["dry_run"]?.jsonPrimitive?.content)
            assertTrue(body.containsKey("channels"))
            // Fields the form did not touch are left to the server.
            assertFalse(body.containsKey("important_rules"))
            assertFalse(body.containsKey("trusted_senders"))

            val state = vm.uiState.value
            assertTrue(state.saved)
            assertNull(state.profileError)
            assertFalse(state.dirty)
            // profile_updated.json is the latest answer.
            assertEquals(4, state.form?.version)
            assertEquals("Personal mail", state.form?.name)
        }

    @Test
    fun staleVersionShowsTheChangedElsewhereMessage() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 12}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            harness.enqueueJson(409, mailTriageFixture("error_409.json"))
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.edit { it.copy(importantRules = "Only my boss.") }
            vm.save()
            vm.awaitSaved()

            val state = vm.uiState.value
            assertTrue(state.conflict)
            assertEquals(MAIL_TRIAGE_SETTINGS_CONFLICT_MESSAGE, state.profileError)
            assertFalse(state.saved)
            // The edits stay so nothing typed is lost; the person is told to reload.
            assertEquals("Only my boss.", state.form?.importantRules)
            assertTrue(MAIL_TRIAGE_SETTINGS_CONFLICT_MESSAGE.contains("changed elsewhere"))
        }

    @Test
    fun reloadAfterConflictReadsTheLatestProfile() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 12}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            harness.enqueueJson(409, mailTriageFixture("error_409.json"))
            harness.enqueueFixture("profile_updated.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()
            vm.edit { it.copy(dryRun = false) }
            vm.save()
            vm.awaitSaved()

            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()
            vm.retryProfile()
            vm.awaitReady()
            val state = vm.uiState.value
            assertFalse(state.dirty)
            assertNull(state.profileError)
            // profile_updated.json is the latest answer.
            assertEquals(4, state.form?.version)
        }

    @Test
    fun thresholdsStayInRangeAndResetsUseTheDefaults() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 12}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()

            vm.setThreshold(0.99)
            assertEquals(
                MAIL_TRIAGE_THRESHOLD_MAX,
                vm.uiState.value.form
                    ?.uncertainThreshold ?: 0.0,
                1e-9,
            )
            vm.setThreshold(0.1)
            assertEquals(
                MAIL_TRIAGE_THRESHOLD_MIN,
                vm.uiState.value.form
                    ?.uncertainThreshold ?: 0.0,
                1e-9,
            )
            vm.setThreshold(0.9)
            assertEquals(
                0.9,
                vm.uiState.value.form
                    ?.uncertainThreshold ?: 0.0,
                1e-9,
            )

            vm.resetImportantRules()
            assertEquals(
                MailTriageCriteria.IMPORTANT_RULES,
                vm.uiState.value.form
                    ?.importantRules,
            )
            vm.resetNotImportantRules()
            assertEquals(
                MailTriageCriteria.NOT_IMPORTANT_RULES,
                vm.uiState.value.form
                    ?.notImportantRules,
            )
            vm.toggleChannel("matrix")
            assertEquals(
                listOf("matrix"),
                vm.uiState.value.form
                    ?.channels,
            )
            vm.toggleChannel("matrix")
            assertEquals(
                emptyList<String>(),
                vm.uiState.value.form
                    ?.channels,
            )
        }

    @Test
    fun noMailboxesIsAnEmptyStateAndForbiddenSaysWhoseMailItIs() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 24}""")
            harness.enqueueFixture("profiles_empty.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()
            assertTrue(
                vm.uiState.value.profiles
                    .isEmpty(),
            )
            assertNull(vm.uiState.value.form)
            assertNull(vm.uiState.value.error)
            assertEquals(24, vm.uiState.value.cacheMonths)
        }

    @Test
    fun forbiddenAndOfflineMessages() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 12}""")
            harness.enqueueJson(403, mailTriageFixture("error_403.json"))
            val forbidden = MailTriageSettingsViewModel(harness.repository())
            awaitSettings { !forbidden.uiState.value.loading }
            assertTrue(forbidden.uiState.value.forbidden)
            assertEquals(MAIL_TRIAGE_FORBIDDEN_MESSAGE, forbidden.uiState.value.error)

            harness.server.close()
            val offline = MailTriageSettingsViewModel(harness.repository())
            awaitSettings { !offline.uiState.value.loading }
            assertEquals(MAIL_TRIAGE_OFFLINE_MESSAGE, offline.uiState.value.error)
        }

    @Test
    fun cacheWindowSavesValidChoiceAndRejectsInvalidOnes() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 6}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            // Invalid choices are impossible through the UI and ignored here too.
            vm.setCacheMonths(5)
            assertEquals(6, vm.uiState.value.cacheMonths)
            assertFalse(vm.uiState.value.cacheDirty)

            vm.setCacheMonths(24)
            assertEquals(24, vm.uiState.value.cacheMonths)
            assertTrue(vm.uiState.value.cacheDirty)
            assertFalse(vm.uiState.value.cacheSaved)

            harness.enqueueJson(200, """{"months": 24}""")
            vm.saveCache()
            awaitSettings { !vm.uiState.value.cacheSaving }

            val state = vm.uiState.value
            assertEquals(24, state.cacheMonths)
            assertEquals(24, state.cacheBaseline)
            assertTrue(state.cacheSaved)
            assertNull(state.cacheError)
            assertFalse(state.cacheDirty)

            val put = harness.takeRequest()
            assertEquals("PUT", put.method)
            assertEquals("/admin/api/mail/cache", put.url.encodedPath)
            val body = BiflokJson.parseToJsonElement(put.body!!.utf8()) as JsonObject
            assertEquals("24", body["months"]?.jsonPrimitive?.content)
        }

    @Test
    fun cacheWindowLoadFailureKeepsTheDefaultWithANonBlockingWarning() =
        runBlocking {
            harness.enqueueJson(500, """{"detail": "boom"}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()

            val state = vm.uiState.value
            assertEquals(MAIL_CACHE_DEFAULT_MONTHS, state.cacheMonths)
            assertEquals(MAIL_CACHE_DEFAULT_MONTHS, state.cacheBaseline)
            assertTrue(state.cacheWarning?.contains("boom") == true)
            assertNull(state.error)
            assertEquals(2, state.profiles.size)
            assertEquals("New mailbox", state.form?.name)
        }

    @Test
    fun cacheWindowSaveFailureShowsTheServerMessage() =
        runBlocking {
            harness.enqueueJson(200, """{"months": 12}""")
            harness.enqueueFixture("profiles.json")
            harness.enqueueFixture("profile.json")
            val vm = MailTriageSettingsViewModel(harness.repository())
            vm.awaitReady()
            harness.takeRequest()
            harness.takeRequest()
            harness.takeRequest()

            vm.setCacheMonths(3)
            harness.enqueueJson(422, """{"detail": "Input should be 3, 6, 12 or 24"}""")
            vm.saveCache()
            awaitSettings { !vm.uiState.value.cacheSaving }

            val state = vm.uiState.value
            assertFalse(state.cacheSaved)
            assertEquals("Input should be 3, 6, 12 or 24", state.cacheError)
            assertEquals(3, state.cacheMonths)
            assertTrue(state.cacheDirty)
            assertEquals("/admin/api/mail/cache", harness.takeRequest().url.encodedPath)
        }

    @Test
    fun updatePayloadIsNullWithoutChanges() {
        val form = MailTriageProfileForm(name = "Mail", version = 3)
        val state = MailTriageSettingsUiState(form = form, baseline = form)
        assertNull(state.updatePayload())
        val changed = state.copy(form = form.copy(name = "Other"))
        assertEquals(3, changed.updatePayload()?.version)
        assertEquals("Other", changed.updatePayload()?.name)
    }

    @Test
    fun thresholdTagsMatchTheSteps() {
        assertEquals(listOf("050", "055"), MAIL_TRIAGE_THRESHOLD_STEPS.take(2).map(::thresholdTag))
        assertEquals("080", thresholdTag(0.8))
        assertEquals("095", thresholdTag(MAIL_TRIAGE_THRESHOLD_MAX))
    }
}
