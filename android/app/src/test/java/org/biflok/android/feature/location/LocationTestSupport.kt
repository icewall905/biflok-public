package org.biflok.android.feature.location

import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.settings.LocationPreferences
import org.biflok.android.feature.me.MeTestHarness

fun locationFixture(name: String): String =
    checkNotNull(LocationRepositoryTest::class.java.classLoader?.getResource("fixtures/location/$name")) {
        "Missing location fixture: $name"
    }.readText()

fun MeTestHarness.enqueueLocation(
    fixture: String,
    code: Int = 200,
) = enqueueRaw(code, locationFixture(fixture))

fun MeTestHarness.locationRepository(): LocationRepository = LocationRepository(apiClient())

fun bodyOf(request: mockwebserver3.RecordedRequest): JsonObject =
    BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()).jsonObject

suspend fun waitUntil(
    timeoutMillis: Long = 5_000L,
    condition: () -> Boolean,
) {
    withTimeout(timeoutMillis) {
        while (!condition()) delay(10L)
    }
}

class FakeLocationPreferences(
    sharing: Boolean = false,
    interval: Int = 15,
    account: String = "hugo",
    owner: String? = if (sharing) account else null,
) : LocationPreferences {
    override val username = MutableStateFlow(account)
    override val locationSharing = MutableStateFlow(sharing)
    override val locationSharingOwner = MutableStateFlow(owner)
    override val locationIntervalMinutes = MutableStateFlow(interval)

    override suspend fun setLocationSharing(
        on: Boolean,
        owner: String?,
    ) {
        val account = owner?.trim()?.takeIf { it.isNotEmpty() }
        locationSharing.value = on && account != null
        locationSharingOwner.value = if (on) account else null
    }

    override suspend fun setLocationIntervalMinutes(minutes: Int) {
        locationIntervalMinutes.value = minutes
    }
}

class FakeServiceControl : LocationServiceControl {
    var starts = 0
    var stops = 0

    override fun start() {
        starts++
    }

    override fun stop() {
        stops++
    }
}
