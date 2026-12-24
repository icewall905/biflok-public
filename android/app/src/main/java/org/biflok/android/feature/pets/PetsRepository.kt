package org.biflok.android.feature.pets

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome

interface PetsDataSource {
    val serverOrigin: String

    suspend fun listPets(): Outcome<List<PetSummaryDto>>

    suspend fun getPet(id: String): Outcome<PetDto>

    suspend fun chat(
        id: String,
        text: String,
        conversationId: String? = null,
    ): Outcome<PetChatResponse>
}

class PetsRepository(
    private val apiClient: ApiClient,
) : PetsDataSource {
    private val api: PetsApi by lazy { apiClient.create(PetsApi::class.java) }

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

    override suspend fun listPets(): Outcome<List<PetSummaryDto>> =
        when (val outcome = apiClient.outcome { api.listPets() }) {
            is Outcome.Ok -> Outcome.Ok(outcome.value.pets)
            is Outcome.Err -> outcome
        }

    override suspend fun getPet(id: String): Outcome<PetDto> = apiClient.outcome { api.getPet(id) }

    override suspend fun chat(
        id: String,
        text: String,
        conversationId: String?,
    ): Outcome<PetChatResponse> =
        apiClient.outcome {
            api.chat(
                id,
                PetChatRequest(
                    text = text,
                    conversationId = conversationId?.takeIf { it.isNotBlank() },
                ),
            )
        }
}
