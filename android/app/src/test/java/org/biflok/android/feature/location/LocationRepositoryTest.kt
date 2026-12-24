package org.biflok.android.feature.location

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.feature.me.MeTestHarness
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class LocationRepositoryTest {
    private lateinit var harness: MeTestHarness
    private lateinit var repository: LocationRepository

    @Before
    fun setUp() {
        harness = MeTestHarness()
        repository = harness.locationRepository()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun loadParsesSettingsLastPeopleAndHome() =
        runBlocking {
            harness.enqueueLocation("location_on.json")

            val state = (repository.load() as Outcome.Ok).value

            assertTrue(state.settings.sharing)
            assertTrue(state.settings.shareAssistant)
            assertFalse(state.settings.shareHa)
            assertEquals(listOf("ava"), state.settings.viewers)
            assertEquals(81, state.last?.batteryPct)
            assertEquals(12.0, state.last?.accuracyM)
            assertNull(state.last?.altitudeM)
            assertEquals("2026-12-18T10:02:00Z", state.last?.recordedAt)
            assertEquals(listOf("Ava", "Bo"), state.people.map { it.name })
            assertEquals(100.0, state.home?.radiusM)
            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/me/location", request.url.encodedPath)
        }

    @Test
    fun saveSettingsSendsEveryFieldEvenWhenFalse() =
        runBlocking {
            harness.enqueueLocation("location_off.json")

            val outcome = repository.saveSettings(LocationSettingsDto(sharing = false, viewers = emptyList()))

            assertTrue(outcome is Outcome.Ok)
            val request = harness.takeRequest()
            assertEquals("PUT", request.method)
            assertEquals("/admin/api/me/location/settings", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive(false), body["sharing"])
            assertEquals(JsonPrimitive(false), body["share_assistant"])
            assertEquals(JsonPrimitive(false), body["share_ha"])
            assertEquals(JsonArray(emptyList()), body["viewers"])
        }

    @Test
    fun reportLeavesOutMissingNumbers() =
        runBlocking {
            harness.enqueueLocation("report_stored.json", code = 202)
            val fix = LocationFix(lat = 48.85, lon = 2.34, timeMillis = 1_766_052_120_000L, accuracyM = 8.5)

            val outcome = repository.report(fix.toRequest(batteryPct = 64, nowMillis = 1_766_052_130_000L))

            assertEquals(true, (outcome as Outcome.Ok).value.stored)
            val request = harness.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/admin/api/me/location", request.url.encodedPath)
            val body = bodyOf(request)
            assertEquals(JsonPrimitive(48.85), body["lat"])
            assertEquals(JsonPrimitive(8.5), body["accuracy_m"])
            assertEquals(JsonPrimitive(64), body["battery_pct"])
            assertEquals(JsonPrimitive("2025-12-18T10:02:00Z"), body["recorded_at"])
            assertFalse("altitude_m" in body)
            assertFalse("speed_mps" in body)
        }

    @Test
    fun reportWhileSharingIsOffIsAConflict() =
        runBlocking {
            harness.enqueueLocation("error_409.json", code = 409)

            val outcome = repository.report(LocationFix(1.0, 2.0, 0L).toRequest(null, 0L))

            val error = (outcome as Outcome.Err).error
            assertTrue(error is ApiError.Conflict)
            assertEquals("Location sharing is off.", (error as ApiError.Conflict).message)
        }

    @Test
    fun findParsesPeopleAndHome() =
        runBlocking {
            harness.enqueueLocation("find.json")

            val find = (repository.find() as Outcome.Ok).value

            assertEquals(listOf("hugo", "ava"), find.people.map { it.key })
            assertTrue(find.people.first().self)
            assertEquals(true, find.people.first().atHome)
            assertNull(find.people[1].batteryPct)
            assertEquals(4820.5, find.people[1].distanceHomeM)
            assertEquals(100.0, find.home?.radiusM)
            assertEquals("/admin/api/me/find", harness.takeRequest().url.encodedPath)
        }

    @Test
    fun turnSharingOffKeepsTheOtherSwitches() =
        runBlocking {
            harness.enqueueLocation("location_on.json")
            harness.enqueueLocation("location_off.json")

            val outcome = repository.turnSharingOff()

            assertTrue(outcome is Outcome.Ok)
            harness.takeRequest()
            val body = bodyOf(harness.takeRequest())
            assertEquals(JsonPrimitive(false), body["sharing"])
            assertEquals(JsonPrimitive(true), body["share_assistant"])
            assertEquals(JsonArray(listOf(JsonPrimitive("ava"))), body["viewers"])
        }
}
