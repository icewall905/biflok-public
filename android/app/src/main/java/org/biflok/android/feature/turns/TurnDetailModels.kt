package org.biflok.android.feature.turns

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import java.util.Locale
import kotlin.math.roundToInt

/** One timed step of a turn. */
@Serializable
data class TurnSpan(
    val stage: String,
    @SerialName("offset_ms") val offsetMs: Double = 0.0,
    @SerialName("duration_ms") val durationMs: Double = 0.0,
    val outcome: String = "",
)

/** What the server kept of a turn's text and workings; the last three are only ever shown or searched by name. */
@Serializable
data class TurnMessages(
    val input: String? = null,
    val output: String? = null,
    val progress: List<String> = emptyList(),
    val context: JsonElement? = null,
    val models: JsonElement? = null,
    val diagnostics: List<JsonObject> = emptyList(),
)

/** `GET /admin/api/traces/{id}`. */
@Serializable
data class TurnDetailDto(
    val id: Long,
    @SerialName("created_at") val createdAt: String,
    val source: String = "",
    val outcome: String = "",
    @SerialName("duration_ms") val durationMs: Double? = null,
    val spans: List<TurnSpan> = emptyList(),
    val silent: Boolean? = null,
    @SerialName("route_reason") val routeReason: String? = null,
    val voice: Boolean? = null,
    val label: String? = null,
    val messages: TurnMessages? = null,
    val followup: TurnFollowup? = null,
)

@Serializable
data class FollowupRequest(
    val comment: String? = null,
)

@Serializable
data class LabelRequest(
    val label: String,
)

@Serializable
data class LabelResponse(
    val label: String,
)

@Serializable
data class TurnExplanation(
    val explanation: String,
    val model: String = "",
)

/** The household's own word for whether a voice turn was meant for the assistant. */
enum class TurnLabel(
    val param: String,
    val words: String,
) {
    Addressed("addressed", "Was for Mycroft"),
    Overheard("overheard", "Overheard"),
    ;

    companion object {
        fun of(param: String?): TurnLabel? = entries.firstOrNull { it.param == param }
    }
}

private val STAGE_WORDS =
    mapOf(
        "turn" to "Total turn",
        "config" to "Load assistant",
        "assemble" to "Build prompt",
        "identity.resolve" to "Resolve speaker",
        "memory.recall" to "Recall memories",
        "model.primary" to "Primary model",
        "model.fallback" to "Fallback model",
        "first_token" to "First progress cue",
        "reply" to "Prepare reply",
        "first_reply_token" to "First answer token",
        "route.conversation" to "Conversation routing",
    )

private val STAGE_ROUND = Regex("""^(model\.(?:primary|fallback))\.(\d+)$""")

/** The same step names the console uses. */
fun stageLabel(stage: String): String {
    STAGE_WORDS[stage]?.let { return it }
    STAGE_ROUND.matchEntire(stage)?.let { return "${STAGE_WORDS[it.groupValues[1]]} (round ${it.groupValues[2]})" }
    if (stage.startsWith("tool.")) return "Tool ${stage.removePrefix("tool.")}"
    return words(stage)
}

private val FAILED = Regex("error|fail|timeout|denied|unavailable|uncertain|exceeded")

fun spanFailed(span: TurnSpan): Boolean = FAILED.containsMatchIn(span.outcome)

fun tookText(ms: Double): String =
    if (ms >= 1000) String.format(Locale.ROOT, "%.2f s", ms / 1000) else String.format(Locale.ROOT, "%.0f ms", ms)

private val REASON_WORDS =
    mapOf(
        "noise" to "Only noise",
        "reaction" to "Sounded like a reaction",
        "fragment" to "Sounded like half a sentence",
        "dialogue" to "Sounded like people talking to each other",
        "isolated_word" to "A single word on its own",
        "not_for_me" to "Someone said it wasn't for Mycroft",
        "not_household_language" to "Not in the household's language",
        "stale_followup" to "An answer to a question asked too long ago",
        "offtopic_followup" to "Did not answer the question Mycroft asked",
        "overlong_utterance" to "A long stretch of talk with no request in it",
        "classifier_ignore" to "Sounded like it wasn't for Mycroft",
        "classifier_ignore_low" to "Probably wasn't for Mycroft",
        "low_confidence_chat" to "Not sure it was for Mycroft, so stayed quiet",
        "classifier_unavailable" to "Could not tell whether it was for Mycroft",
        "media_unaddressed" to "The TV was on and nobody called Mycroft",
        "unaddressed" to "Nobody called Mycroft",
        "subtitle_match" to "Matched what the TV was saying",
        "muted" to "The room asked Mycroft to stay quiet",
        "keyword" to "Recognised a request",
        "semantic" to "Sounded like a request",
        "fallback" to "Answered by the general assistant",
        "deterministic" to "Handled without the model",
        "structured_router" to "Handled without the model",
    )

private val SIGNAL_WORDS =
    mapOf(
        "addressed" to "Called Mycroft by name",
        "request_opening" to "Opened like a request",
        "second_person" to "Spoke to “you”",
        "imperative_verb" to "Asked for something to be done",
        "has_question_mark" to "Ended in a question mark",
        "decisive" to "Named something Mycroft can do",
        "third_person_narrative" to "Told a story about someone else",
        "media_catchphrase" to "A TV catch-phrase",
        "media_active" to "Something was playing in the room",
    )

private val SPEAKER_WORDS =
    mapOf("recognized" to "Recognised", "probable" to "Probably recognised", "unknown" to "Not recognised")

private fun JsonObject.primitive(key: String): JsonPrimitive? = (this[key] as? JsonPrimitive)?.takeIf { it !is JsonNull }

private fun JsonObject.text(key: String): String? = primitive(key)?.contentOrNull?.takeIf { it.isNotBlank() }

/**
 * Why a turn was answered or kept quiet, as the console's "Noise gate" card words it: label to
 * value, empty when the turn kept no routing details.
 */
fun noiseGateFacts(turn: TurnDetailDto): List<Pair<String, String>> {
    val diagnostics = turn.messages?.diagnostics.orEmpty()

    fun stage(vararg names: String) = names.firstNotNullOfOrNull { name -> diagnostics.firstOrNull { it.text("stage") == name } }
    val verdict = stage("route.conversation", "route.gate")
    val signals = stage("route.signals", "route.gate", "route.mute")
    val reason = turn.routeReason ?: verdict?.text("reason")
    if (verdict == null && signals == null && reason == null) return emptyList()
    val heard = SIGNAL_WORDS.filterKeys { signals?.primitive(it)?.booleanOrNull == true }.values
    return listOfNotNull(
        "Decision" to (reason?.let { REASON_WORDS[it] ?: words(it) } ?: "No reason recorded"),
        verdict?.text("classifier_reason")?.let { "Routing model" to words(it) },
        verdict?.primitive("addressed_to_assistant")?.doubleOrNull?.let {
            "Meant for Mycroft" to "${(it * 100).roundToInt()}% sure"
        },
        verdict?.text("addressed_by")?.let { "Kept because" to words(it) },
        "Speaker" to (signals?.text("speaker_status")?.let { SPEAKER_WORDS[it] ?: words(it) } ?: "No voice match"),
        "Heard" to heard.joinToString(" · ").ifEmpty { "Nothing that marks a request" },
    )
}
