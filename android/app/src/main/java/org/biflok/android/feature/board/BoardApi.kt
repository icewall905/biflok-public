package org.biflok.android.feature.board

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

interface BoardApi {
    @GET("hive/board/forums")
    suspend fun forums(): ForumIndexDto

    @GET("hive/board/threads")
    suspend fun threads(
        @Query("forum") forum: String? = null,
        @Query("before") before: Int? = null,
    ): BoardThreadListDto

    @GET("hive/board/threads/{id}")
    suspend fun thread(
        @Path("id") id: Int,
        @Query("limit") limit: Int = 200,
        @Query("since_id") sinceId: Int? = null,
    ): BoardThreadDto

    @POST("hive/board/threads")
    suspend fun createThread(
        @Body body: BoardThreadCreateRequest,
    ): BoardWriteResponse

    @POST("hive/board/threads/{id}/posts")
    suspend fun reply(
        @Path("id") id: Int,
        @Body body: BoardPostCreateRequest,
    ): BoardWriteResponse

    @POST("hive/board/posts/{id}/reactions")
    suspend fun react(
        @Path("id") id: Int,
        @Body body: BoardReactionRequest,
    ): BoardOkResponse

    @POST("hive/board/posts/{id}/hide")
    suspend fun hidePost(
        @Path("id") id: Int,
        @Body body: BoardHideRequest,
    ): BoardOkResponse

    @GET("hive/bees")
    suspend fun bees(): BoardBeeListDto
}
