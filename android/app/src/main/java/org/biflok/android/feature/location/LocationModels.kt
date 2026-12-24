package org.biflok.android.feature.location

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/** The server-side switches of `/admin/api/me/location/settings` (docs/location.md). */
@Serializable
data class LocationSettingsDto(
    val sharing: Boolean = false,
    @SerialName("share_assistant") val shareAssistant: Boolean = false,
    @SerialName("share_ha") val shareHa: Boolean = false,
    val viewers: List<String> = emptyList(),
)

@Serializable
data class LocationPointDto(
    val lat: Double,
    val lon: Double,
    @SerialName("accuracy_m") val accuracyM: Double? = null,
    @SerialName("altitude_m") val altitudeM: Double? = null,
    @SerialName("speed_mps") val speedMps: Double? = null,
    @SerialName("battery_pct") val batteryPct: Int? = null,
    @SerialName("recorded_at") val recordedAt: String? = null,
    @SerialName("received_at") val receivedAt: String? = null,
)

@Serializable
data class LocationPersonDto(
    val key: String,
    val name: String = key,
)

@Serializable
data class HomeZoneDto(
    val lat: Double,
    val lon: Double,
    @SerialName("radius_m") val radiusM: Double = 100.0,
)

/** `PUT /me/location/settings`: every field is required, so none has a default to drop. */
@Serializable
data class LocationSettingsRequest(
    val sharing: Boolean,
    @SerialName("share_assistant") val shareAssistant: Boolean,
    @SerialName("share_ha") val shareHa: Boolean,
    val viewers: List<String>,
)

fun LocationSettingsDto.toRequest(): LocationSettingsRequest =
    LocationSettingsRequest(sharing = sharing, shareAssistant = shareAssistant, shareHa = shareHa, viewers = viewers)

/** `GET /me/location` and the body `PUT /me/location/settings` returns. */
@Serializable
data class LocationStateDto(
    val settings: LocationSettingsDto = LocationSettingsDto(),
    val last: LocationPointDto? = null,
    val people: List<LocationPersonDto> = emptyList(),
    val home: HomeZoneDto? = null,
)

/** `POST /me/location`. Optional numbers are left out when the fix has none. */
@Serializable
data class LocationReportRequest(
    val lat: Double,
    val lon: Double,
    @SerialName("accuracy_m") val accuracyM: Double? = null,
    @SerialName("altitude_m") val altitudeM: Double? = null,
    @SerialName("speed_mps") val speedMps: Double? = null,
    @SerialName("battery_pct") val batteryPct: Int? = null,
    @SerialName("recorded_at") val recordedAt: String,
)

@Serializable
data class LocationReportResponse(
    val stored: Boolean = false,
)

/** One person on the Tracker page (`GET /me/find`). */
@Serializable
data class FoundPersonDto(
    val key: String,
    val name: String = key,
    val self: Boolean = false,
    val lat: Double,
    val lon: Double,
    @SerialName("accuracy_m") val accuracyM: Double? = null,
    @SerialName("battery_pct") val batteryPct: Int? = null,
    @SerialName("recorded_at") val recordedAt: String? = null,
    @SerialName("at_home") val atHome: Boolean? = null,
    @SerialName("distance_home_m") val distanceHomeM: Double? = null,
)

@Serializable
data class FindDto(
    val people: List<FoundPersonDto> = emptyList(),
    val home: HomeZoneDto? = null,
)
