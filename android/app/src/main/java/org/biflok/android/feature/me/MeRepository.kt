package org.biflok.android.feature.me

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import org.biflok.android.core.AppContainer
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import retrofit2.HttpException

interface MeDataSource {
    suspend fun listJobs(history: Boolean = false): Outcome<List<MeJobDto>>

    suspend fun acknowledgeJob(jobId: Long): Outcome<JobAcknowledgeDto>

    suspend fun snoozeJob(
        jobId: Long,
        minutes: Int = SnoozeRequest.DEFAULT_SNOOZE_MINUTES,
    ): Outcome<JobSnoozeDto>

    suspend fun listSchedules(): Outcome<List<MeScheduleDto>>

    suspend fun pauseSchedule(
        scheduleId: Long,
        until: String? = null,
    ): Outcome<MeScheduleDto>

    suspend fun resumeSchedule(scheduleId: Long): Outcome<MeScheduleDto>

    suspend fun listMemories(status: String? = null): Outcome<List<MemoryDto>>

    suspend fun createReminder(
        message: String,
        whenText: String,
        repeat: String? = null,
    ): Outcome<MeScheduleDto> = Outcome.Err(ApiError.Server(ApiError.FALLBACK_MESSAGE))

    suspend fun deleteSchedule(scheduleId: Long): Outcome<Unit> = Outcome.Err(ApiError.Server(ApiError.FALLBACK_MESSAGE))

    suspend fun parseWhen(text: String): Outcome<ParsedWhenDto> = Outcome.Err(ApiError.Server(ApiError.FALLBACK_MESSAGE))

    suspend fun addMemory(
        category: String,
        content: String,
    ): Outcome<MemoryDto> = Outcome.Err(ApiError.Server(ApiError.FALLBACK_MESSAGE))

    suspend fun changeMemory(
        action: MemoryAction,
        memoryId: Long,
        updatedAt: String,
    ): Outcome<MemoryChangeResponseDto>
}

/**
 * Reads and reviews the signed-in person's reminders, schedules and memories through the same
 * `/me` routes the console uses. The server enforces ownership; this repository never widens it.
 */
class MeRepository(
    private val clientFor: suspend () -> ApiClient,
) : MeDataSource {
    constructor(apiClient: ApiClient) : this({ apiClient })

    override suspend fun listJobs(history: Boolean): Outcome<List<MeJobDto>> =
        call { api ->
            api.jobs(history = if (history) true else null)
        }

    override suspend fun acknowledgeJob(jobId: Long): Outcome<JobAcknowledgeDto> =
        call { api ->
            api.acknowledgeJob(jobId, EmptyRequest())
        }

    override suspend fun snoozeJob(
        jobId: Long,
        minutes: Int,
    ): Outcome<JobSnoozeDto> = call { api -> api.snoozeJob(jobId, SnoozeRequest(minutes = minutes)) }

    override suspend fun listSchedules(): Outcome<List<MeScheduleDto>> = call { api -> api.schedules() }

    override suspend fun pauseSchedule(
        scheduleId: Long,
        until: String?,
    ): Outcome<MeScheduleDto> = call { api -> api.pauseSchedule(scheduleId, PauseRequest(until = until)) }

    override suspend fun resumeSchedule(scheduleId: Long): Outcome<MeScheduleDto> =
        call { api -> api.resumeSchedule(scheduleId, EmptyRequest()) }

    override suspend fun listMemories(status: String?): Outcome<List<MemoryDto>> =
        call { api -> api.memories(status = status?.takeIf { it.isNotBlank() }) }

    override suspend fun createReminder(
        message: String,
        whenText: String,
        repeat: String?,
    ): Outcome<MeScheduleDto> =
        call { api ->
            api.createSchedule(
                NewReminderRequest(
                    message = message.trim(),
                    whenText = whenText.trim(),
                    repeat = repeat?.trim()?.takeIf { it.isNotEmpty() },
                ),
            )
        }

    override suspend fun deleteSchedule(scheduleId: Long): Outcome<Unit> =
        call { api ->
            val response = api.deleteSchedule(scheduleId)
            if (!response.isSuccessful) throw HttpException(response)
        }

    override suspend fun parseWhen(text: String): Outcome<ParsedWhenDto> = call { api -> api.parseWhen(text.trim()) }

    override suspend fun addMemory(
        category: String,
        content: String,
    ): Outcome<MemoryDto> = call { api -> api.addMemory(NewMemoryRequest(category = category, content = content.trim())) }

    override suspend fun changeMemory(
        action: MemoryAction,
        memoryId: Long,
        updatedAt: String,
    ): Outcome<MemoryChangeResponseDto> =
        call { api ->
            api.changeMemory(
                action = action.path,
                body = MemoryChangeRequest(memoryId = memoryId, updatedAt = updatedAt),
            )
        }

    private suspend fun <T> call(block: suspend (MeApi) -> T): Outcome<T> {
        val client =
            try {
                clientFor()
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                return Outcome.Err(ApiError.Server(error.message ?: ApiError.FALLBACK_MESSAGE))
            }
        return client.outcome {
            block(client.create(MeApi::class.java))
        }
    }

    companion object {
        fun fromContainer(container: AppContainer): MeRepository =
            MeRepository {
                container.apiClientFor(container.appSettings.serverUrl.first())
            }
    }
}
