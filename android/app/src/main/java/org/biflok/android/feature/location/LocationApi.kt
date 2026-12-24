package org.biflok.android.feature.location

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.PUT

/** The signed-in person's own location routes under `/admin/api/me` (docs/location.md). */
interface LocationApi {
    @GET("me/location")
    suspend fun location(): LocationStateDto

    @PUT("me/location/settings")
    suspend fun putSettings(
        @Body body: LocationSettingsRequest,
    ): LocationStateDto

    @POST("me/location")
    suspend fun report(
        @Body body: LocationReportRequest,
    ): LocationReportResponse

    @GET("me/find")
    suspend fun find(): FindDto
}
