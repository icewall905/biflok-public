package org.biflok.android.feature.health

import kotlinx.serialization.json.JsonObject
import okhttp3.MultipartBody
import okhttp3.RequestBody
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.FieldMap
import retrofit2.http.FormUrlEncoded
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.Multipart
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.Query

/** Console routes under `/admin/api/health` (`server/biflok/health/api.py`, 06 §6.2/§6.6). */
interface HealthApi {
    @GET("health/overview")
    suspend fun overview(): HealthOverviewDto

    @GET("health/profile")
    suspend fun profile(): JsonObject

    @PUT("health/profile")
    suspend fun updateProfile(
        @Body body: JsonObject,
    ): JsonObject

    @GET("health/routines")
    suspend fun routines(): List<HealthRoutineDto>

    @PUT("health/routines/{routine}")
    suspend fun updateRoutine(
        @Path("routine") routine: String,
        @Body body: HealthRoutineUpdateRequest,
    ): HealthRoutineDto

    @POST("health/routines/{routine}/run")
    suspend fun runRoutine(
        @Path("routine") routine: String,
        @Body body: JsonObject,
    ): JsonObject

    @GET("health/connections/test")
    suspend fun testConnections(): Map<String, JsonObject>

    @GET("health/activity")
    suspend fun activity(
        @Query("cursor") cursor: String? = null,
        @Query("limit") limit: Int = 20,
    ): HealthActivityDto

    @GET("health/memory")
    suspend fun memory(): JsonObject

    @DELETE("health/memory/{key}")
    suspend fun deleteMemory(
        @Path("key") key: String,
    ): JsonObject

    @GET("health/principles")
    suspend fun principles(): JsonObject

    @POST("health/principles")
    suspend fun createPrinciple(
        @Body body: JsonObject,
    ): JsonObject

    @PUT("health/principles/active")
    suspend fun putActivePrinciples(
        @Body body: List<JsonObject>,
    ): List<JsonObject>

    @PUT("health/principles/{id}")
    suspend fun updatePrinciple(
        @Path("id") id: String,
        @Body body: JsonObject,
    ): JsonObject

    @DELETE("health/principles/{id}")
    suspend fun deletePrinciple(
        @Path("id") id: String,
    ): JsonObject

    @POST("health/principles/{id}/duplicate")
    suspend fun duplicatePrinciple(
        @Path("id") id: String,
    ): JsonObject

    @POST("health/principles/draft-from-document")
    suspend fun draftPrinciple(
        @Body body: JsonObject,
    ): JsonObject

    @GET("health/facts")
    suspend fun facts(): List<HealthFactDto>

    @POST("health/facts")
    suspend fun createFact(
        @Body body: JsonObject,
    ): HealthFactDto

    @PUT("health/facts/{id}")
    suspend fun updateFact(
        @Path("id") id: Long,
        @Body body: JsonObject,
    ): HealthFactDto

    @DELETE("health/facts/{id}")
    suspend fun deleteFact(
        @Path("id") id: Long,
    ): JsonObject

    @POST("health/facts/{id}/confirm")
    suspend fun confirmFact(
        @Path("id") id: Long,
    ): HealthFactDto

    @GET("health/goals")
    suspend fun goals(): List<HealthGoalDto>

    @POST("health/goals")
    suspend fun createGoal(
        @Body body: JsonObject,
    ): HealthGoalDto

    @PUT("health/goals/{id}")
    suspend fun updateGoal(
        @Path("id") id: Long,
        @Body body: JsonObject,
    ): HealthGoalDto

    @DELETE("health/goals/{id}")
    suspend fun deleteGoal(
        @Path("id") id: Long,
    ): JsonObject

    @GET("health/documents")
    suspend fun documents(): List<JsonObject>

    @Multipart
    @POST("health/documents")
    suspend fun uploadDocument(
        @Part file: MultipartBody.Part,
        @Part("title") title: RequestBody,
        @Part("visibility") visibility: RequestBody,
    ): JsonObject

    @DELETE("health/documents/{id}")
    suspend fun deleteDocument(
        @Path("id") id: Long,
    ): JsonObject

    @FormUrlEncoded
    @POST("health/entries/{kind}")
    suspend fun submitEntry(
        @Path("kind") kind: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @FieldMap fields: Map<String, String>,
    ): JsonObject
}
