package org.biflok.android.feature.location

import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import java.time.Instant

/** The reporting intervals the phone offers, in minutes (docs/location.md). */
object LocationIntervals {
    val CHOICES = listOf(1, 5, 15, 30, 60)
    const val DEFAULT_MINUTES = 15

    fun normalize(minutes: Int): Int = if (minutes in CHOICES) minutes else DEFAULT_MINUTES
}

/**
 * Decides whether a fix is due: the first one always, then at most one per interval. A fix that
 * arrives a little early (the platform batches) still counts, within [toleranceMillis].
 */
class UploadThrottle(
    intervalMillis: Long,
    private val toleranceMillis: Long = DEFAULT_TOLERANCE_MILLIS,
) {
    var intervalMillis: Long = intervalMillis
        private set

    private var lastSentAt: Long? = null

    fun isDue(nowMillis: Long): Boolean {
        val last = lastSentAt ?: return true
        val wait = (intervalMillis - toleranceMillis).coerceAtLeast(0L)
        return nowMillis - last >= wait || nowMillis < last
    }

    fun markSent(nowMillis: Long) {
        lastSentAt = nowMillis
    }

    fun setInterval(millis: Long) {
        intervalMillis = millis
    }

    /** The next fix is sent whatever the interval, as after start. */
    fun reset() {
        lastSentAt = null
    }

    companion object {
        const val DEFAULT_TOLERANCE_MILLIS = 20_000L

        fun minutes(minutes: Int): Long = minutes * 60_000L
    }
}

/** A platform fix, reduced to what the server stores. */
data class LocationFix(
    val lat: Double,
    val lon: Double,
    val timeMillis: Long,
    val accuracyM: Double? = null,
    val altitudeM: Double? = null,
    val speedMps: Double? = null,
)

sealed interface UploadResult {
    /** Too soon after the last upload. */
    data object Skipped : UploadResult

    data class Sent(
        val stored: Boolean,
    ) : UploadResult

    /** Offline or a server error: nothing changes, the next fix tries again. */
    data class Failed(
        val error: ApiError,
    ) : UploadResult

    /** 409: sharing is off on the server, so the phone stops. */
    data object SharingOff : UploadResult

    /** 401: signed out; the phone stops until the app is opened and signed in again. */
    data object SignedOut : UploadResult
}

/** Uploads fixes through [repository], one at a time and no more often than [throttle] allows. */
class LocationUploader(
    private val repository: LocationDataSource,
    private val throttle: UploadThrottle,
    private val battery: () -> Int? = { null },
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val mutex = Mutex()

    suspend fun onFix(fix: LocationFix): UploadResult =
        mutex.withLock {
            val now = clock()
            if (!throttle.isDue(now)) return@withLock UploadResult.Skipped
            when (val outcome = repository.report(fix.toRequest(battery(), now))) {
                is Outcome.Ok -> {
                    throttle.markSent(now)
                    UploadResult.Sent(outcome.value.stored)
                }
                is Outcome.Err ->
                    when (outcome.error) {
                        is ApiError.Conflict -> UploadResult.SharingOff
                        ApiError.Unauthorized -> UploadResult.SignedOut
                        else -> UploadResult.Failed(outcome.error)
                    }
            }
        }

    fun setIntervalMinutes(minutes: Int) {
        throttle.setInterval(UploadThrottle.minutes(minutes))
    }
}

/** A fix stamped ahead of the phone's clock is sent as "now": the server refuses future points. */
fun LocationFix.toRequest(
    batteryPct: Int?,
    nowMillis: Long = System.currentTimeMillis(),
): LocationReportRequest =
    LocationReportRequest(
        lat = lat,
        lon = lon,
        accuracyM = accuracyM?.takeIf { it >= 0 }?.coerceAtMost(MAX_ACCURACY_M),
        altitudeM = altitudeM,
        speedMps = speedMps?.takeIf { it >= 0 },
        batteryPct = batteryPct?.takeIf { it in 0..100 },
        recordedAt = Instant.ofEpochMilli(minOf(timeMillis, nowMillis)).toString(),
    )

private const val MAX_ACCURACY_M = 100_000.0
