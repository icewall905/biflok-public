package org.biflok.android.feature.location

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import mockwebserver3.MockResponse
import org.biflok.android.feature.me.MeMainDispatcherRule
import org.biflok.android.feature.me.MeTestHarness
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.TimeUnit

class LocationSettingsViewModelTest {
    @get:Rule
    val mainDispatcherRule = MeMainDispatcherRule()

    private lateinit var harness: MeTestHarness
    private val service = FakeServiceControl()

    @Before
    fun setUp() {
        harness = MeTestHarness()
    }

    private val created = mutableListOf<LocationSettingsViewModel>()

    @After
    fun tearDown() {
        runBlocking { created.forEach { it.awaitIdle() } }
        harness.close()
    }

    private suspend fun loaded(
        fixture: String,
        preferences: FakeLocationPreferences,
    ): LocationSettingsViewModel {
        harness.enqueueLocation(fixture)
        val viewModel = LocationSettingsViewModel(harness.locationRepository(), preferences, service)
        created += viewModel
        waitUntil { !viewModel.uiState.value.loading }
        harness.takeRequest()
        return viewModel
    }

    private suspend fun idle(viewModel: LocationSettingsViewModel) = waitUntil { !viewModel.uiState.value.saving }

    @Test
    fun loadsServerStateAndLocalPreferences() =
        runBlocking {
            val viewModel = loaded("location_on.json", FakeLocationPreferences(sharing = true, interval = 5))

            val state = viewModel.uiState.value
            assertNull(state.error)
            assertTrue(state.sharing)
            assertEquals(5, state.intervalMinutes)
            assertEquals(listOf("ava"), state.settings.viewers)
            assertEquals(0, service.stops)
        }

    @Test
    fun turningOnSavesStartsTheServiceAndRemembersIt() =
        runBlocking {
            val preferences = FakeLocationPreferences()
            val viewModel = loaded("location_off.json", preferences)
            assertFalse(viewModel.uiState.value.sharing)

            harness.enqueueLocation("location_on.json")
            viewModel.onPermissionResult(granted = true)
            idle(viewModel)

            val body = bodyOf(harness.takeRequest())
            assertEquals(JsonPrimitive(true), body["sharing"])
            assertEquals(JsonArray(listOf(JsonPrimitive("ava"))), body["viewers"])
            assertTrue(preferences.locationSharing.value)
            assertEquals("hugo", preferences.locationSharingOwner.value)
            assertEquals(1, service.starts)
            assertTrue(viewModel.uiState.value.sharing)
        }

    @Test
    fun deniedPermissionShowsTheHintAndSavesNothing() =
        runBlocking {
            val viewModel = loaded("location_off.json", FakeLocationPreferences())

            viewModel.onPermissionResult(granted = false)

            assertTrue(viewModel.uiState.value.permissionDenied)
            assertEquals(0, service.starts)
            assertEquals(1, harness.server.requestCount)
        }

    @Test
    fun turningOffStopsTheServiceAndTellsTheServer() =
        runBlocking {
            val preferences = FakeLocationPreferences(sharing = true)
            val viewModel = loaded("location_on.json", preferences)

            harness.enqueueLocation("location_off.json")
            viewModel.setSharing(false)
            idle(viewModel)

            assertEquals(JsonPrimitive(false), bodyOf(harness.takeRequest())["sharing"])
            assertFalse(preferences.locationSharing.value)
            assertEquals(1, service.stops)
            assertFalse(viewModel.uiState.value.sharing)
        }

    @Test
    fun sharingOffOnTheServerTurnsThePhoneOff() =
        runBlocking {
            val preferences = FakeLocationPreferences(sharing = true)
            val viewModel = loaded("location_off.json", preferences)

            waitUntil { !preferences.locationSharing.value }
            assertEquals(1, service.stops)
            assertFalse(viewModel.uiState.value.sharing)
        }

    @Test
    fun viewerToggleRoundTripsThroughTheServer() =
        runBlocking {
            val viewModel = loaded("location_on.json", FakeLocationPreferences(sharing = true))

            harness.enqueueLocation("location_on_viewers.json")
            viewModel.toggleViewer("bo")
            idle(viewModel)

            val body = bodyOf(harness.takeRequest())
            assertEquals(JsonArray(listOf(JsonPrimitive("ava"), JsonPrimitive("bo"))), body["viewers"])
            assertEquals(JsonPrimitive(true), body["sharing"])
            assertEquals(listOf("ava", "bo"), viewModel.uiState.value.settings.viewers)
        }

    @Test
    fun failedSaveShowsTheErrorAndKeepsTheOldSettings() =
        runBlocking {
            val viewModel = loaded("location_on.json", FakeLocationPreferences(sharing = true))

            harness.enqueueRaw(422, """{"detail": "Unknown person: zed"}""")
            viewModel.setShareHa(true)
            idle(viewModel)

            harness.takeRequest()
            assertEquals("Unknown person: zed", viewModel.uiState.value.actionError)
            assertFalse(viewModel.uiState.value.settings.shareHa)
        }

    @Test
    fun intervalIsStoredOnThePhone() =
        runBlocking {
            val preferences = FakeLocationPreferences()
            val viewModel = loaded("location_off.json", preferences)

            viewModel.setIntervalMinutes(60)

            waitUntil { preferences.locationIntervalMinutes.value == 60 }
            assertEquals(60, viewModel.uiState.value.intervalMinutes)
            assertEquals(1, harness.server.requestCount)
        }

    @Test
    fun turningOffWhileOnIsSavingNeverRestartsThePhone() =
        runBlocking {
            val preferences = FakeLocationPreferences()
            val viewModel = loaded("location_off.json", preferences)
            harness.server.enqueue(
                MockResponse
                    .Builder()
                    .code(200)
                    .addHeader("Content-Type", "application/json")
                    .body(locationFixture("location_on.json"))
                    .headersDelay(300, TimeUnit.MILLISECONDS)
                    .build(),
            )
            harness.enqueueLocation("location_off.json")

            viewModel.setSharing(true)
            viewModel.setSharing(false)
            waitUntil { harness.server.requestCount == 3 && !viewModel.uiState.value.saving }
            waitUntil { !viewModel.uiState.value.settings.sharing }

            assertEquals(JsonPrimitive(true), bodyOf(harness.takeRequest())["sharing"])
            assertEquals(JsonPrimitive(false), bodyOf(harness.takeRequest())["sharing"])
            assertEquals(0, service.starts)
            assertEquals(1, service.stops)
            assertFalse(preferences.locationSharing.value)
            assertFalse(viewModel.uiState.value.sharing)
        }

    @Test
    fun aSwitchLeftOnForAnotherAccountIsClearedOnOpen() =
        runBlocking {
            val preferences = FakeLocationPreferences(sharing = true, account = "bo", owner = "ava")
            val viewModel = loaded("location_on.json", preferences)

            assertFalse(preferences.locationSharing.value)
            assertNull(preferences.locationSharingOwner.value)
            assertFalse(viewModel.uiState.value.sharing)
            assertEquals(0, service.starts)
        }

    @Test
    fun serverThatKeepsRefusingStopsAfterThreeSaves() =
        runBlocking {
            val preferences = FakeLocationPreferences()
            val viewModel = loaded("location_off.json", preferences)
            repeat(3) { harness.enqueueLocation("location_off.json") }

            viewModel.setSharing(true)
            waitUntil { viewModel.uiState.value.actionError != null }

            assertEquals(4, harness.server.requestCount)
            assertEquals("Biflok did not take the change. Try again.", viewModel.uiState.value.actionError)
            assertEquals(0, service.starts)
            assertFalse(preferences.locationSharing.value)
        }
}
