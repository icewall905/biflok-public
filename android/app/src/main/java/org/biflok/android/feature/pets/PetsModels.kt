package org.biflok.android.feature.pets

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

const val MAX_PET_CHAT_CHARS = 4_000
const val EMPTY_PET_REPLY_MESSAGE = "The pet didn't say anything."

private val SPECIES_LABELS =
    mapOf(
        "bumblebee" to "Bumblebee",
        "honeybee" to "Honeybee",
        "carpenter_bee" to "Carpenter bee",
        "mason_bee" to "Mason bee",
        "queen" to "Queen",
    )

fun speciesLabel(species: String): String {
    val raw = species.trim()
    val spaced = raw.replace('_', ' ')
    val titled = spaced.replaceFirstChar { it.uppercase() }
    return SPECIES_LABELS[raw.lowercase()] ?: titled.ifBlank { "Pet" }
}

fun labelWord(raw: String): String = raw.trim().replace('_', ' ').replaceFirstChar { it.uppercase() }

@Serializable
data class PetOpinionDto(
    val topic: String = "",
    val view: String = "",
)

@Serializable
data class PetRelationshipDto(
    val who: String = "",
    val feeling: String = "",
)

@Serializable
data class PetSelfDto(
    val summary: String = "",
    val traits: List<String> = emptyList(),
    val likes: List<String> = emptyList(),
    val dislikes: List<String> = emptyList(),
    val quirks: List<String> = emptyList(),
    val voice: String = "",
    val backstory: String = "",
    val goals: List<String> = emptyList(),
    val opinions: List<PetOpinionDto> = emptyList(),
    val relationships: List<PetRelationshipDto> = emptyList(),
)

@Serializable
data class PetCadenceDto(
    val per: String = "day",
    val turns: Int = 1,
)

@Serializable
data class PetQuietHoursDto(
    @SerialName("from")
    val from: String = "",
    @SerialName("to")
    val to: String = "",
    val timezone: String? = null,
)

@Serializable
data class PetLastActivityDto(
    val kind: String = "",
    val text: String = "",
    val at: String? = null,
)

@Serializable
data class PetSummaryDto(
    val id: String = "",
    val name: String = "",
    val species: String = "",
    val avatar: String? = null,
    val mood: String? = null,
    val enabled: Boolean = false,
    @SerialName("last_activity")
    val lastActivity: PetLastActivityDto? = null,
)

@Serializable
data class PetListDto(
    val pets: List<PetSummaryDto> = emptyList(),
)

@Serializable
data class PetJournalEntryDto(
    val kind: String = "",
    val text: String = "",
    @SerialName("created_at")
    val createdAt: String = "",
    @SerialName("run_id")
    val runId: Long? = null,
    val importance: Int? = null,
)

@Serializable
data class PetThreadDto(
    val text: String = "",
    val since: String? = null,
)

@Serializable
data class PetDto(
    val id: String = "",
    val name: String = "",
    val species: String = "",
    val avatar: String? = null,
    val mood: String? = null,
    val enabled: Boolean = false,
    val rev: Int = 1,
    @SerialName("owner_person")
    val ownerPerson: String = "",
    val seed: PetSelfDto = PetSelfDto(),
    val self: PetSelfDto = PetSelfDto(),
    @SerialName("self_rev")
    val selfRev: Int = 1,
    val frozen: Boolean = false,
    val cadence: PetCadenceDto = PetCadenceDto(),
    @SerialName("quiet_hours")
    val quietHours: PetQuietHoursDto? = null,
    val journal: List<PetJournalEntryDto> = emptyList(),
    val story: String = "",
    val threads: List<PetThreadDto> = emptyList(),
    @SerialName("last_activity")
    val lastActivity: PetLastActivityDto? = null,
)

/** Body of `POST /admin/api/hive/pets/{id}/chat`; mirrors `api_wave2.PetChatBody`. */
@Serializable
data class PetChatRequest(
    val text: String,
    @SerialName("conversation_id")
    val conversationId: String? = null,
)

/** Response of the pet chat route; mirrors `runner.pet_chat_turn`. */
@Serializable
data class PetChatResponse(
    val reply: String = "",
    @SerialName("conversation_id")
    val conversationId: String = "",
)

data class PetChatMessage(
    val id: Long,
    val fromUser: Boolean,
    val text: String,
)

fun PetDto.descriptionText(): String {
    val current = self.summary.trim()
    if (current.isNotEmpty()) return current
    return seed.summary.trim()
}

fun PetDto.moodText(): String? = mood?.trim()?.takeIf { it.isNotEmpty() }

fun PetSummaryDto.moodText(): String? = mood?.trim()?.takeIf { it.isNotEmpty() }
