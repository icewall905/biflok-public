package org.biflok.android.feature.teams

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonPrimitive

const val MAX_TEAM_QUESTION = 2000
const val TEAM_POLL_INTERVAL_MILLIS = 2_000L

val LIVE_TEAM_RUN_STATUSES: Set<String> = setOf("queued", "running")

@Serializable
data class TeamMemberDto(
    @SerialName("bee_id")
    val beeId: String = "",
    val role: String = "member",
    val stance: String? = null,
    val name: String? = null,
    val avatar: String? = null,
) {
    val displayName: String
        get() = name?.trim()?.takeIf { it.isNotEmpty() } ?: beeId

    val displayRole: String
        get() = roleLabel(role)

    val displayStance: String?
        get() = stance?.trim()?.takeIf { it.isNotEmpty() }
}

@Serializable
data class TeamBudgetDto(
    @SerialName("model_calls")
    val modelCalls: Int? = null,
    val seconds: Int? = null,
)

@Serializable
data class TeamDto(
    val id: String = "",
    val name: String = "",
    val description: String = "",
    val protocol: String = "debate",
    val members: List<TeamMemberDto> = emptyList(),
    val rounds: Int = 2,
    val budget: TeamBudgetDto? = null,
    val rev: Int = 1,
    val seeded: Boolean = false,
) {
    val displayProtocol: String
        get() = protocolLabel(protocol)

    val displayName: String
        get() = name.trim().takeIf { it.isNotEmpty() } ?: id
}

@Serializable
data class TeamsResponse(
    val teams: List<TeamDto> = emptyList(),
)

@Serializable
data class TeamRevisionDto(
    val id: Long? = null,
    val kind: String? = null,
    val ref: String? = null,
    val rev: Int = 1,
    val op: String = "",
    @SerialName("author_kind")
    val authorKind: String = "",
    @SerialName("author_ref")
    val authorRef: String? = null,
    @SerialName("author_name")
    val authorName: String? = null,
    val via: String? = null,
    val reason: String? = null,
    @SerialName("turn_id")
    val turnId: Long? = null,
    @SerialName("reverted_from")
    val revertedFrom: Int? = null,
    @SerialName("created_at")
    val createdAt: String? = null,
    val body: JsonElement? = null,
) {
    val displayAuthor: String
        get() =
            authorName?.trim()?.takeIf { it.isNotEmpty() }
                ?: authorRef?.trim()?.takeIf { it.isNotEmpty() }
                ?: when (authorKind) {
                    "system" -> "System"
                    "bee" -> "Bee"
                    "run" -> "Run"
                    "token" -> "API token"
                    else -> "Someone"
                }

    val displayOp: String
        get() =
            when (op) {
                "create" -> "Created"
                "update" -> "Updated"
                "delete" -> "Deleted"
                "revert" -> "Reverted"
                "seed" -> "Seeded"
                "reset" -> "Reset"
                "pause" -> "Paused"
                "resume" -> "Resumed"
                else -> op.replaceFirstChar { it.uppercase() }
            }
}

@Serializable
data class TeamHistoryResponse(
    val revisions: List<TeamRevisionDto> = emptyList(),
)

@Serializable
data class TeamStartRequest(
    val question: String,
)

@Serializable
data class TeamStartResponse(
    @SerialName("team_run_id")
    val teamRunId: Long = 0,
    @SerialName("thread_id")
    val threadId: Long? = null,
)

@Serializable
data class TeamRunDto(
    val id: Long = 0,
    @SerialName("team_id")
    val teamId: String = "",
    @SerialName("team_rev")
    val teamRev: Int? = null,
    @SerialName("person_key")
    val personKey: String? = null,
    val question: String = "",
    val status: String = "queued",
    val round: Int = 0,
    @SerialName("thread_id")
    val threadId: Long? = null,
    val answer: String? = null,
    val dissent: String? = null,
    val stats: Map<String, JsonElement> = emptyMap(),
    @SerialName("created_at")
    val createdAt: String? = null,
    @SerialName("finished_at")
    val finishedAt: String? = null,
) {
    val isLive: Boolean
        get() = status in LIVE_TEAM_RUN_STATUSES

    val displayAnswer: String?
        get() = answer?.trim()?.takeIf { it.isNotEmpty() }

    val displayDissent: String?
        get() = dissent?.trim()?.takeIf { it.isNotEmpty() }

    val statSummary: String?
        get() {
            val parts =
                buildList {
                    stats["model_calls"]?.primitiveInt()?.let { add("$it model call${if (it == 1) "" else "s"}") }
                    stats["posts"]?.primitiveInt()?.let { add("$it post${if (it == 1) "" else "s"}") }
                }
            return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
        }
}

@Serializable
data class TeamRunResponse(
    val run: TeamRunDto = TeamRunDto(),
    @SerialName("thread_id")
    val threadId: Long? = null,
)

@Serializable
data class TeamCancelRequest(
    val reason: String? = null,
)

@Serializable
data class TeamCancelResponse(
    val status: String = "cancelled",
)

@Serializable
data class TeamPostAuthorDto(
    val kind: String = "",
    val ref: String = "",
    val name: String? = null,
    val avatar: String? = null,
    val role: String? = null,
)

@Serializable
data class TeamPostDto(
    val id: Long = 0,
    val author: TeamPostAuthorDto = TeamPostAuthorDto(),
    val body: String = "",
    @SerialName("reply_to")
    val replyTo: Long? = null,
    val mentions: List<String> = emptyList(),
    val reactions: Map<String, Int> = emptyMap(),
    @SerialName("created_at")
    val createdAt: String? = null,
    val hidden: Boolean = false,
)

@Serializable
data class TeamThreadDto(
    val thread: JsonElement? = null,
    val posts: List<TeamPostDto> = emptyList(),
    val forum: JsonElement? = null,
)

fun protocolLabel(protocol: String): String =
    when (protocol) {
        "debate" -> "Debate"
        "red_team" -> "Red team"
        "parallel_reconcile" -> "Independent answers"
        "review_board" -> "Review board"
        else -> protocol.replaceFirstChar { it.uppercase() }
    }

fun protocolDescription(protocol: String): String =
    when (protocol) {
        "debate" -> "Two sides argue and rebut each other; a judge decides and says why."
        "red_team" -> "An author drafts; critics attack it; the author revises each round."
        "parallel_reconcile" -> "Members answer without seeing each other; a reconciler merges and names disagreements."
        "review_board" -> "An author proposes; reviewers approve or raise concerns; the author revises."
        else -> ""
    }

fun roleLabel(role: String): String =
    when (role) {
        "side_a" -> "Side A"
        "side_b" -> "Side B"
        "judge" -> "Judge"
        "author" -> "Author"
        "critic" -> "Critic"
        "reviewer" -> "Reviewer"
        "reconciler" -> "Reconciler"
        "member" -> "Member"
        else -> role.replaceFirstChar { it.uppercase() }
    }

fun teamRunStatusLabel(
    run: TeamRunDto,
    team: TeamDto?,
): String =
    when (run.status) {
        "queued" -> "Waiting to start"
        "running" -> "Round ${run.round.coerceAtLeast(1)} of ${team?.rounds ?: "?"}"
        "done" -> "Done"
        "partial" -> "Stopped early: it ran out of time or budget"
        "failed" -> "Failed"
        "cancelled" -> "Cancelled"
        else -> run.status.replaceFirstChar { it.uppercase() }
    }

private fun JsonElement?.primitiveInt(): Int? = (this as? JsonPrimitive)?.content?.toIntOrNull()
