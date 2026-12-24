package org.biflok.android.feature.research

import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

/** Deep research console routes under `/admin/api/hive` (see server/biflok/hive/api_wave2.py). */
interface ResearchApi {
    @GET("hive/research")
    suspend fun list(
        @Query("before") before: Int? = null,
    ): ResearchListResponseDto

    @GET("hive/research/{id}")
    suspend fun report(
        @Path("id") id: Int,
    ): ResearchReportResponseDto

    @POST("hive/research")
    suspend fun start(
        @Body body: ResearchStartRequest,
    ): ResearchStartResponseDto

    @POST("hive/research/{id}/cancel")
    suspend fun cancel(
        @Path("id") id: Int,
        @Body body: ResearchCancelRequest,
    ): ResearchCancelResponseDto

    @DELETE("hive/research/{id}")
    suspend fun delete(
        @Path("id") id: Int,
    ): ResearchDeleteResponseDto
}
