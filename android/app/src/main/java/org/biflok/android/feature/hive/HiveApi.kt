package org.biflok.android.feature.hive

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.PUT
import retrofit2.http.Path
import retrofit2.http.Query

/** Hive console routes under `/admin/api/hive` (see server/biflok/hive/{api,api_wave2}.py). */
interface HiveApi {
    @GET("hive/live")
    suspend fun live(): HiveLiveResponse

    @GET("hive/bees")
    suspend fun bees(): HiveBeeListResponse

    @GET("hive/bees/{id}")
    suspend fun bee(
        @Path("id") id: String,
    ): Bee

    @GET("hive/bees/{id}/runs")
    suspend fun beeRuns(
        @Path("id") id: String,
        @Query("limit") limit: Int = DEFAULT_RUNS_LIMIT,
        @Query("before") before: Long? = null,
    ): BeeRunsResponse

    @GET("hive/bees/{id}/life")
    suspend fun beeLife(
        @Path("id") id: String,
    ): BeeLife

    @GET("hive/bees/{id}/history")
    suspend fun beeHistory(
        @Path("id") id: String,
    ): BeeHistoryResponse

    @GET("hive/runs/{id}")
    suspend fun run(
        @Path("id") id: Long,
    ): RunDetail

    @PUT("hive/pause")
    suspend fun pause(
        @Body body: PauseRequest,
    ): PauseResponse

    @GET("hive/automations")
    suspend fun automations(
        @Query("bee") bee: String? = null,
    ): AutomationsResponse

    companion object {
        const val DEFAULT_RUNS_LIMIT = 30
    }
}
