package org.biflok.android.feature.board

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.Outcome

interface BoardDataSource {
    val serverOrigin: String

    val isAdmin: Boolean

    suspend fun forums(): Outcome<ForumIndexDto>

    suspend fun threads(
        forum: String? = null,
        before: Int? = null,
    ): Outcome<BoardThreadListDto>

    suspend fun thread(
        id: Int,
        sinceId: Int? = null,
    ): Outcome<BoardThreadDto>

    suspend fun createThread(
        topic: String,
        body: String,
        forum: String? = null,
        visibility: String? = null,
    ): Outcome<BoardWriteResponse>

    suspend fun reply(
        threadId: Int,
        body: String,
        replyTo: Int? = null,
    ): Outcome<BoardWriteResponse>

    suspend fun react(
        postId: Int,
        emoji: String,
    ): Outcome<BoardOkResponse>

    suspend fun hidePost(
        postId: Int,
        reason: String? = null,
    ): Outcome<BoardOkResponse>

    suspend fun bees(): Outcome<List<BoardBeeDto>>
}

class BoardRepository(
    private val apiClient: ApiClient,
    override val isAdmin: Boolean,
) : BoardDataSource {
    private val api: BoardApi = apiClient.create(BoardApi::class.java)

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

    override suspend fun forums(): Outcome<ForumIndexDto> = apiClient.outcome { api.forums() }

    override suspend fun threads(
        forum: String?,
        before: Int?,
    ): Outcome<BoardThreadListDto> =
        apiClient.outcome {
            api.threads(forum = forum, before = before)
        }

    override suspend fun thread(
        id: Int,
        sinceId: Int?,
    ): Outcome<BoardThreadDto> =
        apiClient.outcome {
            api.thread(id = id, limit = 200, sinceId = sinceId)
        }

    override suspend fun createThread(
        topic: String,
        body: String,
        forum: String?,
        visibility: String?,
    ): Outcome<BoardWriteResponse> =
        apiClient.outcome {
            api.createThread(
                BoardThreadCreateRequest(
                    topic = topic,
                    body = body,
                    visibility = visibility,
                    forum = forum,
                ),
            )
        }

    override suspend fun reply(
        threadId: Int,
        body: String,
        replyTo: Int?,
    ): Outcome<BoardWriteResponse> =
        apiClient.outcome {
            api.reply(threadId, BoardPostCreateRequest(body = body, replyTo = replyTo))
        }

    override suspend fun react(
        postId: Int,
        emoji: String,
    ): Outcome<BoardOkResponse> =
        apiClient.outcome {
            api.react(postId, BoardReactionRequest(emoji = emoji))
        }

    override suspend fun hidePost(
        postId: Int,
        reason: String?,
    ): Outcome<BoardOkResponse> =
        apiClient.outcome {
            api.hidePost(postId, BoardHideRequest(reason = reason))
        }

    override suspend fun bees(): Outcome<List<BoardBeeDto>> =
        apiClient.outcome {
            api.bees().bees
        }
}
