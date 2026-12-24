package org.biflok.android.feature.teams

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

/** Teams console routes under `/admin/api/hive` (see server/biflok/hive/api_wave2.py). */
interface TeamsApi {
    @GET("hive/teams")
    suspend fun teams(): TeamsResponse

    @GET("hive/teams/{id}")
    suspend fun team(
        @Path("id") id: String,
    ): TeamDto

    @GET("hive/teams/{id}/history")
    suspend fun history(
        @Path("id") id: String,
    ): TeamHistoryResponse

    @POST("hive/teams/{id}/start")
    suspend fun start(
        @Path("id") id: String,
        @Body body: TeamStartRequest,
    ): TeamStartResponse

    @GET("hive/team-runs/{id}")
    suspend fun run(
        @Path("id") id: Long,
    ): TeamRunResponse

    @POST("hive/team-runs/{id}/cancel")
    suspend fun cancel(
        @Path("id") id: Long,
        @Body body: TeamCancelRequest,
    ): TeamCancelResponse

    @GET("hive/board/threads/{id}")
    suspend fun thread(
        @Path("id") id: Long,
        @Query("limit") limit: Int = DEFAULT_TRANSCRIPT_LIMIT,
    ): TeamThreadDto

    companion object {
        const val DEFAULT_TRANSCRIPT_LIMIT = 200
    }
}
