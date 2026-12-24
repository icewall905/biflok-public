package org.biflok.android.feature.automations

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome

/**
 * Reads and controls Hive automations through the same console routes the web app uses.
 * The server enforces role and visibility; this repository never widens what it returns.
 */
class AutomationsRepository(
    private val apiClient: ApiClient,
) {
    private val api: AutomationsApi by lazy { apiClient.create(AutomationsApi::class.java) }

    suspend fun listAutomations(): Outcome<AutomationsListResponse> = apiClient.outcome { api.list() }

    suspend fun getAutomation(ref: String): Outcome<AutomationDto> = apiClient.outcome { api.get(ref) }

    suspend fun runs(
        ref: String,
        limit: Int = AutomationsApi.DEFAULT_RUNS_LIMIT,
        before: Long? = null,
    ): Outcome<AutomationRunsResponse> = apiClient.outcome { api.runs(ref = ref, limit = limit, before = before) }

    suspend fun runNow(ref: String): Outcome<RunNowResponse> = apiClient.outcome { api.runNow(ref, RunNowRequest()) }

    suspend fun pause(
        ref: String,
        baseRev: Int? = null,
    ): Outcome<AutomationStatusResponse> =
        apiClient.outcome {
            api.pause(ref, AutomationStatusRequest(baseRev = baseRev))
        }

    suspend fun resume(
        ref: String,
        baseRev: Int? = null,
    ): Outcome<AutomationStatusResponse> =
        apiClient.outcome {
            api.resume(ref, AutomationStatusRequest(baseRev = baseRev))
        }
}
