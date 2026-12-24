package org.biflok.android.feature.messages

import kotlinx.serialization.json.JsonElement
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

interface MessagesApi {
    @GET("hive/board/messages")
    suspend fun conversations(
        @Query("before") before: Int? = null,
        @Query("unread_only") unreadOnly: Boolean? = null,
    ): ConversationListDto

    @GET("hive/board/messages/{id}")
    suspend fun conversation(
        @Path("id") id: Int,
    ): ConversationDetailDto

    @POST("hive/board/messages")
    suspend fun start(
        @Body body: MessageSendRequest,
    ): MessageSendResponse

    @POST("hive/board/messages/{id}")
    suspend fun send(
        @Path("id") id: Int,
        @Body body: MessageSendRequest,
    ): MessageSendResponse

    @DELETE("hive/board/messages/{id}/membership")
    suspend fun leave(
        @Path("id") id: Int,
    ): JsonElement

    @GET("hive/board/members")
    suspend fun members(): BoardMemberListDto
}
