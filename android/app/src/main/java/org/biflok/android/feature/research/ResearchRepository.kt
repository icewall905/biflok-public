package org.biflok.android.feature.research

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome

interface ResearchDataSource {
    val isAdmin: Boolean

    val endpointFamily: ResearchEndpointFamily

    suspend fun listReports(before: Int? = null): Outcome<ResearchListResponseDto>

    suspend fun getReport(id: Int): Outcome<ResearchReportResponseDto>

    suspend fun startReport(
        question: String,
        depth: String,
    ): Outcome<ResearchStartResponseDto>

    suspend fun cancelReport(id: Int): Outcome<ResearchCancelResponseDto>

    suspend fun deleteReport(id: Int): Outcome<ResearchDeleteResponseDto>
}

/**
 * Talks to the deep research routes the console uses for the signed-in role. Both admin and
 * non-admin sessions use `/admin/api/hive/research*` (owner-only server checks apply to
 * non-admins); `/me/research*` is the unrelated legacy planner queue. See [ResearchEndpointFamily].
 */
class ResearchRepository(
    private val apiClient: ApiClient,
    override val isAdmin: Boolean,
) : ResearchDataSource {
    private val api: ResearchApi by lazy { apiClient.create(ResearchApi::class.java) }

    override val endpointFamily: ResearchEndpointFamily = researchEndpointFamily(isAdmin)

    override suspend fun listReports(before: Int?): Outcome<ResearchListResponseDto> = apiClient.outcome { api.list(before = before) }

    override suspend fun getReport(id: Int): Outcome<ResearchReportResponseDto> = apiClient.outcome { api.report(id) }

    override suspend fun startReport(
        question: String,
        depth: String,
    ): Outcome<ResearchStartResponseDto> =
        apiClient.outcome {
            api.start(ResearchStartRequest(question = question, depth = depth))
        }

    override suspend fun cancelReport(id: Int): Outcome<ResearchCancelResponseDto> =
        apiClient.outcome {
            api.cancel(id, ResearchCancelRequest())
        }

    override suspend fun deleteReport(id: Int): Outcome<ResearchDeleteResponseDto> = apiClient.outcome { api.delete(id) }
}
