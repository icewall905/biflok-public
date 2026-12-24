package org.biflok.android.feature.research

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import org.biflok.android.core.ui.StatePillTone
import java.net.URI
import java.net.URISyntaxException

const val DEFAULT_RESEARCH_DEPTH = "normal"

data class ResearchDepthOption(
    val id: String,
    val label: String,
    val hint: String,
)

/** Depth choices exactly as the console offers them (web/src/lib/hive-research.ts DEPTHS). */
val RESEARCH_DEPTHS: List<ResearchDepthOption> =
    listOf(
        ResearchDepthOption("quick", "Quick", "A few sources, a minute or two."),
        ResearchDepthOption("normal", "Normal", "A solid answer with a handful of good sources."),
        ResearchDepthOption("deep", "Deep", "Many sources, checked carefully. Takes longer."),
    )

val RUNNING_RESEARCH_STATUSES: Set<String> =
    setOf("queued", "planning", "gathering", "writing", "verifying")

private val researchSteps = listOf("planning", "gathering", "writing", "verifying")

fun normalizeResearchStatus(status: String): String = status.trim().lowercase()

fun isRunningResearchStatus(status: String): Boolean = normalizeResearchStatus(status) in RUNNING_RESEARCH_STATUSES

fun researchStatusText(status: String): String =
    when (normalizeResearchStatus(status)) {
        "queued" -> "Waiting to start"
        "planning" -> "Planning the questions"
        "gathering" -> "Reading sources"
        "writing" -> "Writing the report"
        "verifying" -> "Checking every citation"
        "done" -> "Done"
        "partial" -> "Partly done: it ran out of time or budget"
        "failed" -> "Failed"
        "cancelled" -> "Cancelled"
        else -> status
    }

/** Steps done so far, for the 0–4 progress indicator. */
fun researchStepIndex(status: String): Int {
    val normalized = normalizeResearchStatus(status)
    if (normalized == "done" || normalized == "partial") return researchSteps.size
    val at = researchSteps.indexOf(normalized)
    return if (at < 0) 0 else at
}

fun researchStatusTone(status: String): StatePillTone =
    when (normalizeResearchStatus(status)) {
        "done" -> StatePillTone.Info
        "partial" -> StatePillTone.Waiting
        "failed" -> StatePillTone.Failed
        "cancelled" -> StatePillTone.Idle
        "queued", "planning", "gathering", "writing", "verifying" -> StatePillTone.Working
        else -> StatePillTone.Neutral
    }

/** Only normal web URLs may be opened in a browser from server-provided source lists. */
fun isWebUrl(raw: String): Boolean {
    val trimmed = raw.trim()
    if (trimmed.isEmpty()) return false
    return try {
        val uri = URI(trimmed)
        val scheme = uri.scheme?.lowercase()
        (scheme == "http" || scheme == "https") &&
            !uri.host.isNullOrBlank() &&
            uri.rawUserInfo.isNullOrBlank()
    } catch (_: URISyntaxException) {
        false
    }
}

fun researchSourceHost(url: String): String {
    val host =
        runCatching { URI(url.trim()).host }
            .getOrNull()
            ?.takeIf { it.isNotBlank() }
            ?: return url
    return host.removePrefix("www.")
}

@Serializable
data class ResearchStatsDto(
    @SerialName("sources_found")
    val sourcesFound: Int? = null,
    @SerialName("sources_used")
    val sourcesUsed: Int? = null,
    val claims: Int? = null,
    @SerialName("claims_dropped")
    val claimsDropped: Int? = null,
    @SerialName("model_calls")
    val modelCalls: Int? = null,
    @SerialName("tool_calls")
    val toolCalls: Int? = null,
    val seconds: Double? = null,
)

@Serializable
data class ResearchSummaryDto(
    val id: Int = 0,
    val question: String = "",
    val depth: String = DEFAULT_RESEARCH_DEPTH,
    val status: String = "queued",
    @SerialName("created_at")
    val createdAt: String = "",
    @SerialName("finished_at")
    val finishedAt: String? = null,
    val stats: ResearchStatsDto? = null,
)

@Serializable
data class ResearchListResponseDto(
    val reports: List<ResearchSummaryDto> = emptyList(),
    val more: Boolean = false,
)

@Serializable
data class ResearchSourceDto(
    val n: Int = 0,
    val url: String = "",
    val title: String? = null,
    @SerialName("fetched_at")
    val fetchedAt: String? = null,
    val notes: JsonElement? = null,
)

@Serializable
data class ResearchReportDto(
    val id: Int = 0,
    val question: String = "",
    val depth: String = DEFAULT_RESEARCH_DEPTH,
    val status: String = "queued",
    @SerialName("created_at")
    val createdAt: String = "",
    @SerialName("finished_at")
    val finishedAt: String? = null,
    val stats: ResearchStatsDto? = null,
    val body: String? = null,
    val summary: String? = null,
    val error: String? = null,
)

@Serializable
data class ResearchReportResponseDto(
    val report: ResearchReportDto = ResearchReportDto(),
    val sources: List<ResearchSourceDto> = emptyList(),
)

@Serializable
data class ResearchStartRequest(
    val question: String,
    val depth: String,
)

@Serializable
data class ResearchStartResponseDto(
    @SerialName("report_id")
    val reportId: Int = 0,
    val status: String = "queued",
)

@Serializable
data class ResearchCancelRequest(
    val reason: String? = null,
)

@Serializable
data class ResearchCancelResponseDto(
    val status: String = "cancelled",
)

@Serializable
data class ResearchDeleteResponseDto(
    val ok: Boolean = false,
)

/**
 * The deep-research screens use the console's `/admin/api/hive/research*` endpoints for both
 * roles. Investigation of the live console code:
 *
 * - `web/src/pages/hive/research.tsx` always calls `web/src/lib/hive-research.ts`
 *   (`/hive/research*`: before paging, question + depth, cancel and DELETE), and the server
 *   routes in `server/biflok/hive/api_wave2.py` take `SessionUser` with owner-or-admin
 *   visibility (also exercised for a non-admin session in `server/tests/test_research_reports.py`).
 * - `web/src/lib/research.ts` and `server/biflok/me_api.py` `/me/research*` are the separate
 *   legacy planner research queue (`matrix_research`) with a different model (request_id, no
 *   depth, no delete). They are not the Research screen's endpoint family.
 *
 * The role is still carried into the repository so callers must make the intentional choice and
 * tests pin both admin and non-admin to the correct family.
 */
enum class ResearchEndpointFamily {
    HiveResearch,
}

fun researchEndpointFamily(isAdmin: Boolean): ResearchEndpointFamily = ResearchEndpointFamily.HiveResearch
