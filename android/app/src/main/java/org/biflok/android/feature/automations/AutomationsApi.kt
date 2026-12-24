package org.biflok.android.feature.automations

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

/** Hive automation routes under `/admin/api/hive/automations` (server/biflok/hive/api.py). */
interface AutomationsApi {
    @GET("hive/automations")
    suspend fun list(): AutomationsListResponse

    @GET("hive/automations/{ref}")
    suspend fun get(
        @Path("ref") ref: String,
    ): AutomationDto

    @GET("hive/automations/{ref}/runs")
    suspend fun runs(
        @Path("ref") ref: String,
        @Query("limit") limit: Int = DEFAULT_RUNS_LIMIT,
        @Query("before") before: Long? = null,
    ): AutomationRunsResponse

    @POST("hive/automations/{ref}/run-now")
    suspend fun runNow(
        @Path("ref") ref: String,
        @Body body: RunNowRequest = RunNowRequest(),
    ): RunNowResponse

    @POST("hive/automations/{ref}/pause")
    suspend fun pause(
        @Path("ref") ref: String,
        @Body body: AutomationStatusRequest,
    ): AutomationStatusResponse

    @POST("hive/automations/{ref}/resume")
    suspend fun resume(
        @Path("ref") ref: String,
        @Body body: AutomationStatusRequest,
    ): AutomationStatusResponse

    companion object {
        const val DEFAULT_RUNS_LIMIT = 30
    }
}
