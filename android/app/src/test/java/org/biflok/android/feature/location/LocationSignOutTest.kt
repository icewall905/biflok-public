package org.biflok.android.feature.location

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LocationSignOutTest {
    @Test
    fun signOutStopsTheServiceAndTurnsTheSwitchOff() =
        runBlocking {
            val preferences = FakeLocationPreferences(sharing = true)
            val service = FakeServiceControl()
            var stoppedBeforeSwitch = false
            val ordered =
                object : LocationServiceControl by service {
                    override fun stop() {
                        stoppedBeforeSwitch = preferences.locationSharing.value
                        service.stop()
                    }
                }

            LocationSignOut(preferences, ordered, this).run().join()

            assertEquals(1, service.stops)
            assertEquals(0, service.starts)
            assertFalse(preferences.locationSharing.value)
            assertEquals(null, preferences.locationSharingOwner.value)
            // The service stops synchronously, before anything else (the session) is cleared.
            assertEquals(true, stoppedBeforeSwitch)
        }

    @Test
    fun switchOnForAnotherAccountStartsNothingAndIsCleared() =
        runBlocking {
            val preferences = FakeLocationPreferences(sharing = true, account = "b", owner = "a")
            val service = FakeServiceControl()

            assertFalse(resumeLocationSharing(preferences, service))

            assertEquals(0, service.starts)
            assertFalse(preferences.locationSharing.value)
            assertEquals(null, preferences.locationSharingOwner.value)
        }

    @Test
    fun switchOnForTheSignedInAccountResumes() =
        runBlocking {
            val preferences = FakeLocationPreferences(sharing = true, account = "a", owner = "a")
            val service = FakeServiceControl()

            assertTrue(resumeLocationSharing(preferences, service))

            assertEquals(1, service.starts)
            assertTrue(preferences.locationSharing.value)
        }

    @Test
    fun switchWithoutAnOwnerIsCleared() =
        runBlocking {
            val preferences = FakeLocationPreferences(sharing = true, account = "a", owner = null)
            val service = FakeServiceControl()

            assertFalse(resumeLocationSharing(preferences, service))
            assertFalse(preferences.locationSharing.value)
        }
}

class DarkTilesTest {
    @Test
    fun waterStaysBlueAndParksGreenAndLandDark() {
        val (wr, wg, wb) = DarkTiles.apply(0xAAD3DF)
        assertTrue("water $wr,$wg,$wb", wb > wr && wg > wr)
        val (pr, pg, pb) = DarkTiles.apply(0xC8FACC)
        assertTrue("park $pr,$pg,$pb", pg > pr && pg > pb)
        val (lr, lg, lb) = DarkTiles.apply(0xF2EFE9)
        assertTrue("land $lr,$lg,$lb", lr < 40 && lg < 40 && lb < 40)
    }
}
