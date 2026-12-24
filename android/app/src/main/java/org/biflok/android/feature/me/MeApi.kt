package org.biflok.android.feature.me

import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

/** Signed-in person's own routes under `/admin/api/me` (server/biflok/me_api.py). */
interface MeApi {
    @GET("me/jobs")
    suspend fun jobs(
        @Query("history") history: Boolean? = null,
    ): List<MeJobDto>

    @POST("me/jobs/{id}/acknowledge")
    suspend fun acknowledgeJob(
        @Path("id") jobId: Long,
        @Body body: EmptyRequest,
    ): JobAcknowledgeDto

    @POST("me/jobs/{id}/snooze")
    suspend fun snoozeJob(
        @Path("id") jobId: Long,
        @Body body: SnoozeRequest,
    ): JobSnoozeDto

    @GET("me/schedules")
    suspend fun schedules(): List<MeScheduleDto>

    @POST("me/schedules/{id}/pause")
    suspend fun pauseSchedule(
        @Path("id") scheduleId: Long,
        @Body body: PauseRequest,
    ): MeScheduleDto

    @POST("me/schedules/{id}/resume")
    suspend fun resumeSchedule(
        @Path("id") scheduleId: Long,
        @Body body: EmptyRequest,
    ): MeScheduleDto

    @POST("me/schedules")
    suspend fun createSchedule(
        @Body body: NewReminderRequest,
    ): MeScheduleDto

    @DELETE("me/schedules/{id}")
    suspend fun deleteSchedule(
        @Path("id") scheduleId: Long,
    ): Response<Unit>

    @GET("me/parse-when")
    suspend fun parseWhen(
        @Query("text") text: String,
    ): ParsedWhenDto

    @POST("me/memories")
    suspend fun addMemory(
        @Body body: NewMemoryRequest,
    ): MemoryDto

    @GET("me/memories")
    suspend fun memories(
        @Query("status") status: String? = null,
    ): List<MemoryDto>

    @POST("me/memories/{action}")
    suspend fun changeMemory(
        @Path("action") action: String,
        @Body body: MemoryChangeRequest,
    ): MemoryChangeResponseDto
}
