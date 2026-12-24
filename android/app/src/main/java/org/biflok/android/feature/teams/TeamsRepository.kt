package org.biflok.android.feature.teams

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome

interface TeamsDataSource {
    val serverOrigin: String

    suspend fun teams(): Outcome<TeamsResponse>

    suspend fun team(id: String): Outcome<TeamDto>

    suspend fun history(id: String): Outcome<TeamHistoryResponse>

    suspend fun start(
        id: String,
        question: String,
    ): Outcome<TeamStartResponse>

    suspend fun run(id: Long): Outcome<TeamRunResponse>

    suspend fun cancel(id: Long): Outcome<TeamCancelResponse>

    suspend fun thread(id: Long): Outcome<TeamThreadDto>
}

class TeamsRepository(
    private val apiClient: ApiClient,
) : TeamsDataSource {
    private val api: TeamsApi = apiClient.create(TeamsApi::class.java)

    override val serverOrigin: String
        get() {
            val url = apiClient.apiBaseUrl
            val port =
                when {
                    url.port == 80 && url.scheme == "http" -> ""
                    url.port == 443 && url.scheme == "https" -> ""
                    else -> ":${url.port}"
                }
            return "${url.scheme}://${url.host}$port"
        }

    override suspend fun teams(): Outcome<TeamsResponse> = apiClient.outcome { api.teams() }

    override suspend fun team(id: String): Outcome<TeamDto> = apiClient.outcome { api.team(id) }

    override suspend fun history(id: String): Outcome<TeamHistoryResponse> = apiClient.outcome { api.history(id) }

    override suspend fun start(
        id: String,
        question: String,
    ): Outcome<TeamStartResponse> =
        apiClient.outcome {
            api.start(id, TeamStartRequest(question = question))
        }

    override suspend fun run(id: Long): Outcome<TeamRunResponse> = apiClient.outcome { api.run(id) }

    override suspend fun cancel(id: Long): Outcome<TeamCancelResponse> =
        apiClient.outcome {
            api.cancel(id, TeamCancelRequest())
        }

    override suspend fun thread(id: Long): Outcome<TeamThreadDto> = apiClient.outcome { api.thread(id) }
}
