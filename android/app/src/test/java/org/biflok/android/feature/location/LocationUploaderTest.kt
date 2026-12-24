package org.biflok.android.feature.location

import kotlinx.coroutines.runBlocking
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UploadThrottleTest {
    private val minute = 60_000L

    @Test
    fun firstFixIsAlwaysDue() {
        assertTrue(UploadThrottle(15 * minute).isDue(0L))
    }

    @Test
    fun atMostOncePerIntervalWithTolerance() {
        val throttle = UploadThrottle(15 * minute, toleranceMillis = 20_000L)
        throttle.markSent(1_000_000L)

        assertFalse(throttle.isDue(1_000_000L + 5 * minute))
        assertFalse(throttle.isDue(1_000_000L + 15 * minute - 30_000L))
        assertTrue(throttle.isDue(1_000_000L + 15 * minute - 10_000L))
        assertTrue(throttle.isDue(1_000_000L + 16 * minute))
    }

    @Test
    fun shorterIntervalAppliesToTheNextFix() {
        val throttle = UploadThrottle(60 * minute)
        throttle.markSent(0L)
        assertFalse(throttle.isDue(2 * minute))

        throttle.setInterval(UploadThrottle.minutes(1))

        assertTrue(throttle.isDue(2 * minute))
    }

    @Test
    fun clockGoingBackwardsDoesNotBlockForever() {
        val throttle = UploadThrottle(15 * minute)
        throttle.markSent(10 * minute)
        assertTrue(throttle.isDue(minute))
    }

    @Test
    fun resetMakesTheNextFixDue() {
        val throttle = UploadThrottle(15 * minute)
        throttle.markSent(0L)
        throttle.reset()
        assertTrue(throttle.isDue(1L))
    }

    @Test
    fun intervalsAreNormalized() {
        assertEquals(5, LocationIntervals.normalize(5))
        assertEquals(15, LocationIntervals.normalize(7))
    }
}

class LocationUploaderTest {
    private class FakeSource(
        var next: Outcome<LocationReportResponse> = Outcome.Ok(LocationReportResponse(stored = true)),
    ) : LocationDataSource {
        val reports = mutableListOf<LocationReportRequest>()

        override suspend fun load(): Outcome<LocationStateDto> = error("unused")

        override suspend fun saveSettings(settings: LocationSettingsDto): Outcome<LocationStateDto> = error("unused")

        override suspend fun report(report: LocationReportRequest): Outcome<LocationReportResponse> {
            reports += report
            return next
        }

        override suspend fun find(): Outcome<FindDto> = error("unused")
    }

    private var now = 1_000_000_000L
    private val fix = LocationFix(lat = 48.18, lon = 1.78, timeMillis = 999_990_000L, speedMps = 1.5)

    private fun uploader(source: FakeSource) =
        LocationUploader(
            repository = source,
            throttle = UploadThrottle(UploadThrottle.minutes(15)),
            battery = { 50 },
            clock = { now },
        )

    @Test
    fun sendsTheFirstFixThenWaitsForTheInterval() =
        runBlocking {
            val source = FakeSource()
            val uploader = uploader(source)

            assertEquals(UploadResult.Sent(stored = true), uploader.onFix(fix))
            now += 60_000L
            assertEquals(UploadResult.Skipped, uploader.onFix(fix))
            now += UploadThrottle.minutes(15)
            assertEquals(UploadResult.Sent(stored = true), uploader.onFix(fix))

            assertEquals(2, source.reports.size)
            assertEquals(50, source.reports.first().batteryPct)
            assertEquals(1.5, source.reports.first().speedMps)
        }

    @Test
    fun offlineFailureDoesNotCountSoTheNextFixTriesAgain() =
        runBlocking {
            val source = FakeSource(Outcome.Err(ApiError.Offline))
            val uploader = uploader(source)

            assertEquals(UploadResult.Failed(ApiError.Offline), uploader.onFix(fix))
            source.next = Outcome.Ok(LocationReportResponse(stored = false))
            now += 30_000L
            assertEquals(UploadResult.Sent(stored = false), uploader.onFix(fix))
        }

    @Test
    fun conflictMeansSharingIsOff() =
        runBlocking {
            val source = FakeSource(Outcome.Err(ApiError.Conflict("Location sharing is off.", null)))
            assertEquals(UploadResult.SharingOff, uploader(source).onFix(fix))
        }

    @Test
    fun unauthorizedMeansSignedOut() =
        runBlocking {
            val source = FakeSource(Outcome.Err(ApiError.Unauthorized))
            assertEquals(UploadResult.SignedOut, uploader(source).onFix(fix))
        }

    @Test
    fun fixFromTheFutureIsSentAsNow() {
        val request = LocationFix(1.0, 2.0, timeMillis = 2_000L, accuracyM = -1.0).toRequest(batteryPct = 120, nowMillis = 1_000L)
        assertEquals("1970-01-01T00:00:01Z", request.recordedAt)
        assertEquals(null, request.accuracyM)
        assertEquals(null, request.batteryPct)
    }
}
