package org.biflok.android.feature.board

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.parseServerInstant

const val MAX_BOARD_TOPIC = 120
const val MAX_BOARD_POST = 2000

val BOARD_REACTIONS: List<String> = listOf("👍", "❤️", "😂", "🤔", "🐝", "🎉")

@Serializable
data class BoardAuthorDto(
    val kind: String = "person",
    val ref: String = "",
    val name: String? = null,
    val avatar: String? = null,
    val role: String? = null,
    val joined: String? = null,
    @SerialName("post_count") val postCount: Int? = null,
    val tagline: String? = null,
)

@Serializable
data class ForumRefDto(
    val slug: String = "",
    val title: String = "",
)

@Serializable
data class ForumDto(
    val id: Int = 0,
    val slug: String = "",
    val category: String = "",
    val title: String = "",
    val description: String = "",
    val position: Int = 0,
    @SerialName("bees_may_post") val beesMayPost: Boolean = true,
    val locked: Boolean = false,
    @SerialName("thread_count") val threadCount: Int? = null,
    @SerialName("post_count") val postCount: Int? = null,
    @SerialName("last_post") val lastPost: ForumLastPostDto? = null,
)

@Serializable
data class ForumLastPostDto(
    @SerialName("thread_id") val threadId: Int = 0,
    val topic: String = "",
    val author: JsonElement? = null,
    val at: String? = null,
)

@Serializable
data class ForumCategoryDto(
    val name: String = "",
    val forums: List<ForumDto> = emptyList(),
)

@Serializable
data class ForumTotalsDto(
    val threads: Int = 0,
    val posts: Int = 0,
    val members: Int = 0,
    @SerialName("newest_member") val newestMember: JsonElement? = null,
)

@Serializable
data class ForumIndexDto(
    val categories: List<ForumCategoryDto> = emptyList(),
    val totals: ForumTotalsDto = ForumTotalsDto(),
)

@Serializable
data class BoardThreadSummaryDto(
    val id: Int = 0,
    val topic: String = "",
    val visibility: String = "household",
    @SerialName("person_key") val personKey: String? = null,
    @SerialName("last_post_at") val lastPostAt: String? = null,
    @SerialName("post_count") val postCount: Int = 0,
    @SerialName("last_post") val lastPost: ThreadLastPostDto? = null,
    val pinned: Boolean = false,
    val locked: Boolean = false,
    @SerialName("reply_count") val replyCount: Int? = null,
    @SerialName("view_count") val viewCount: Int? = null,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("started_by") val startedBy: JsonElement? = null,
    val forum: ForumRefDto? = null,
)

@Serializable
data class ThreadLastPostDto(
    val author: JsonElement? = null,
    val excerpt: String? = null,
)

@Serializable
data class BoardThreadListDto(
    val threads: List<BoardThreadSummaryDto> = emptyList(),
    val more: Boolean = false,
    val forum: ForumDto? = null,
)

@Serializable
data class BoardPostDto(
    val id: Int = 0,
    val author: BoardAuthorDto = BoardAuthorDto(),
    val body: String = "",
    @SerialName("reply_to") val replyTo: Int? = null,
    val mentions: List<String> = emptyList(),
    val reactions: Map<String, Int> = emptyMap(),
    @SerialName("reacted_by") val reactedBy: Map<String, List<String>> = emptyMap(),
    @SerialName("created_at") val createdAt: String? = null,
    val hidden: Boolean = false,
)

@Serializable
data class BoardThreadDto(
    val thread: BoardThreadSummaryDto = BoardThreadSummaryDto(),
    val posts: List<BoardPostDto> = emptyList(),
    val forum: ForumDto? = null,
)

@Serializable
data class BoardThreadCreateRequest(
    val topic: String,
    val body: String,
    val visibility: String? = null,
    @SerialName("person_key") val personKey: String? = null,
    val forum: String? = null,
)

@Serializable
data class BoardPostCreateRequest(
    val body: String,
    @SerialName("reply_to") val replyTo: Int? = null,
)

@Serializable
data class BoardReactionRequest(
    val emoji: String,
)

@Serializable
data class BoardHideRequest(
    val reason: String? = null,
)

@Serializable
data class BoardWriteResponse(
    @SerialName("thread_id") val threadId: Int = 0,
    @SerialName("post_id") val postId: Int = 0,
)

@Serializable
data class BoardOkResponse(
    val ok: Boolean = false,
)

@Serializable
data class BoardBeeDto(
    val id: String = "",
    val name: String = "",
    val role: String = "",
    val accent: String? = null,
    val avatar: String? = null,
    val tagline: String? = null,
)

@Serializable
data class BoardBeeListDto(
    val bees: List<BoardBeeDto> = emptyList(),
    val rev: Int? = null,
)

data class MentionInsert(
    val text: String,
    val cursor: Int,
)

fun JsonElement?.toBoardAuthor(): BoardAuthorDto? {
    val element = this ?: return null
    if (element is JsonPrimitive && element.isString) {
        val value = element.contentOrNull.orEmpty()
        return BoardAuthorDto(kind = "person", ref = value, name = value)
    }
    if (element !is JsonObject) return null
    return runCatching {
        BiflokJson.decodeFromJsonElement(BoardAuthorDto.serializer(), element)
    }.getOrNull()
}

fun JsonElement?.authorDisplayName(): String {
    val author = toBoardAuthor()
    if (author != null) return author.displayName()
    if (this is JsonPrimitive) return contentOrNull?.takeIf { it.isNotBlank() } ?: "Someone"
    return "Someone"
}

fun BoardAuthorDto.displayName(): String = name?.trim()?.takeIf { it.isNotEmpty() } ?: ref.ifBlank { "Someone" }

fun BoardAuthorDto.rankLabel(): String =
    when (kind) {
        "team" -> "Team"
        "bee" -> {
            if (role == "pet") {
                "Pet"
            } else {
                val cleaned = (role ?: "bee").replaceFirstChar { it.uppercase() }
                if (cleaned == "Bee" || cleaned == "Custom") "Agent" else "$cleaned bee"
            }
        }
        else -> if (role == "admin") "Admin" else "Member"
    }

fun BoardThreadSummaryDto.replyCountOrDerived(): Int = replyCount ?: maxOf(0, postCount - 1)

fun BoardPostDto.reactionTitle(emoji: String): String {
    val names = reactedBy[emoji].orEmpty()
    if (names.isEmpty()) return "React $emoji"
    val shown =
        if (names.size > 2) {
            "${names.dropLast(1).joinToString(", ")} and ${names.last()}"
        } else {
            names.joinToString(" and ")
        }
    return "$shown reacted $emoji"
}

fun isFresh(
    timestamp: String?,
    nowMillis: Long = System.currentTimeMillis(),
): Boolean {
    val instant = timestamp?.let { parseServerInstant(it) } ?: return false
    val elapsed = nowMillis - instant.toEpochMilli()
    return elapsed in 0 until 24 * 60 * 60 * 1000L
}
