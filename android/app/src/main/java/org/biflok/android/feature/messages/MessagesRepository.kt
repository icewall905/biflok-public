package org.biflok.android.feature.messages

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome

interface MessagesDataSource {
    val serverOrigin: String

    suspend fun conversations(before: Int? = null): Outcome<ConversationListDto>

    suspend fun unreadCount(): Outcome<Int>

    suspend fun conversation(id: Int): Outcome<ConversationDetailDto>

    suspend fun start(
        to: List<String>,
        subject: String?,
        body: String,
    ): Outcome<MessageSendResponse>

    suspend fun send(
        conversationId: Int,
        body: String,
    ): Outcome<MessageSendResponse>

    suspend fun leave(conversationId: Int): Outcome<Unit>

    suspend fun members(): Outcome<List<ConversationMemberDto>>
}

class MessagesRepository(
    private val apiClient: ApiClient,
) : MessagesDataSource {
    private val api: MessagesApi = apiClient.create(MessagesApi::class.java)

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

    override suspend fun conversations(before: Int?): Outcome<ConversationListDto> =
        apiClient.outcome { api.conversations(before = before) }

    override suspend fun unreadCount(): Outcome<Int> = apiClient.outcome { api.conversations(unreadOnly = true).unread }

    override suspend fun conversation(id: Int): Outcome<ConversationDetailDto> = apiClient.outcome { api.conversation(id) }

    override suspend fun start(
        to: List<String>,
        subject: String?,
        body: String,
    ): Outcome<MessageSendResponse> =
        apiClient.outcome {
            api.start(MessageSendRequest(body = body, to = to, subject = subject?.takeIf { it.isNotBlank() }))
        }

    override suspend fun send(
        conversationId: Int,
        body: String,
    ): Outcome<MessageSendResponse> = apiClient.outcome { api.send(conversationId, MessageSendRequest(body = body)) }

    override suspend fun leave(conversationId: Int): Outcome<Unit> =
        apiClient.outcome {
            api.leave(conversationId)
            Unit
        }

    override suspend fun members(): Outcome<List<ConversationMemberDto>> = apiClient.outcome { api.members().members }
}
