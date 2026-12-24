package org.biflok.android.feature.today

import kotlinx.serialization.json.JsonElement
import retrofit2.http.GET
import retrofit2.http.Query

/** Retrofit surface for the Today screen and the feed worker (paths relative to /admin/api/). */
interface TodayApi {
    @GET("me/overview")
    suspend fun overview(): MeOverviewDto

    @GET("me/feed")
    suspend fun feed(
        @Query("after") after: String? = null,
        @Query("limit") limit: Int? = null,
    ): FeedResponseDto

    @GET("me/jobs")
    suspend fun jobs(): List<JobDto>

    @GET("hive/live")
    suspend fun hiveLive(): HiveLiveDto

    @GET("hive/overview")
    suspend fun hiveOverview(): HiveLiveDto

    @GET("desktop/live")
    suspend fun desktopSessions(): JsonElement
}
