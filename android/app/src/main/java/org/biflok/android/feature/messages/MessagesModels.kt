package org.biflok.android.feature.messages

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import org.biflok.android.feature.board.BoardAuthorDto
import org.biflok.android.feature.board.displayName

const val MAX_MESSAGE_BODY = 2000
const val MAX_MESSAGE_SUBJECT = 120
const val MAX_MESSAGE_RECIPIENTS = 7

/** Who is reading: the server's actor key for this session. */
@Serializable
data class ViewerDto(
    val kind: String = "person",
    val ref: String = "",
)

@Serializable
data class ConversationMemberDto(
    val kind: String = "person",
    val ref: String = "",
    val name: String? = null,
    val avatar: String? = null,
    val role: String? = null,
    val tagline: String? = null,
    val left: Boolean = false,
    @SerialName("last_read_id") val lastReadId: Int? = null,
) {
    fun asAuthor(): BoardAuthorDto = BoardAuthorDto(kind = kind, ref = ref, name = name, avatar = avatar, role = role)

    fun isViewer(viewer: ViewerDto?): Boolean = viewer != null && viewer.kind == kind && viewer.ref == ref
}

@Serializable
data class ConversationLastMessageDto(
    val id: Int = 0,
    val author: BoardAuthorDto = BoardAuthorDto(),
    val excerpt: String = "",
)

@Serializable
data class ConversationSummaryDto(
    val id: Int = 0,
    val subject: String = "",
    val members: List<ConversationMemberDto> = emptyList(),
    val unread: Int = 0,
    @SerialName("last_message_at") val lastMessageAt: String? = null,
    @SerialName("last_message") val lastMessage: ConversationLastMessageDto? = null,
)

@Serializable
data class ConversationListDto(
    val conversations: List<ConversationSummaryDto> = emptyList(),
    val more: Boolean = false,
    val unread: Int = 0,
    val viewer: ViewerDto? = null,
)

@Serializable
data class ConversationDto(
    val id: Int = 0,
    val subject: String = "",
    @SerialName("started_by") val startedBy: ViewerDto? = null,
    @SerialName("last_message_at") val lastMessageAt: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
    val members: List<ConversationMemberDto> = emptyList(),
)

@Serializable
data class MessageDto(
    val id: Int = 0,
    val author: BoardAuthorDto = BoardAuthorDto(),
    val body: String = "",
    @SerialName("created_at") val createdAt: String? = null,
)

@Serializable
data class ConversationDetailDto(
    val conversation: ConversationDto = ConversationDto(),
    val messages: List<MessageDto> = emptyList(),
    val member: Boolean = false,
    @SerialName("read_upto") val readUpto: Int? = null,
    val viewer: ViewerDto? = null,
)

@Serializable
data class MessageSendRequest(
    val body: String,
    val to: List<String>? = null,
    val subject: String? = null,
)

@Serializable
data class MessageSendResponse(
    @SerialName("conversation_id") val conversationId: Int = 0,
    @SerialName("message_id") val messageId: Int = 0,
)

@Serializable
data class BoardMemberListDto(
    val members: List<ConversationMemberDto> = emptyList(),
)

/** The server's recipient form, `kind:ref`, which never collides between a person and a bee. */
fun ConversationMemberDto.recipientKey(): String = "$kind:$ref"

/** The other members' names, for a list row or a header; "Only you" when nobody else is left. */
fun othersIn(
    members: List<ConversationMemberDto>,
    viewer: ViewerDto?,
): String =
    activeOthers(members, viewer)
        .joinToString(", ") { it.asAuthor().displayName() }
        .ifEmpty { "Only you" }

/** The members to show for a conversation: everyone else still in it. */
fun activeOthers(
    members: List<ConversationMemberDto>,
    viewer: ViewerDto?,
): List<ConversationMemberDto> = members.filter { !it.isViewer(viewer) && !it.left }

/** True when the viewer is a member who has not left: only then can they write. */
fun canWrite(detail: ConversationDetailDto?): Boolean {
    if (detail == null || !detail.member) return false
    return detail.conversation.members.any { it.isViewer(detail.viewer) && !it.left }
}
