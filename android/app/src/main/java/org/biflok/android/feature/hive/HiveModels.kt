package org.biflok.android.feature.hive

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

@Serializable
data class HiveCounts(
    val bees: Int = 0,
    val automations: Int = 0,
    @SerialName("runs_today")
    val runsToday: Int = 0,
    @SerialName("changes_today")
    val changesToday: Int = 0,
    @SerialName("needs_you")
    val needsYou: Int = 0,
)

@Serializable
data class HiveSocialToday(
    val used: Int = 0,
    val cap: Int = 0,
)

@Serializable
data class HiveBee(
    val id: String,
    val name: String = "",
    val role: String = "",
    val mascot: String? = null,
    val accent: String? = null,
    val description: String? = null,
    val avatar: String? = null,
    val kind: String? = null,
    val tagline: String? = null,
    val mood: String? = null,
    val state: String = "idle",
    val text: String = "",
    @SerialName("next_run_at")
    val nextRunAt: String? = null,
    @SerialName("updated_at")
    val updatedAt: String? = null,
    @SerialName("automation_id")
    val automationId: Long? = null,
    /** The automation it is running, or ran last. Null on an older server. */
    @SerialName("automation_title")
    val automationTitle: String? = null,
    /** The automation behind [nextRunAt]. */
    @SerialName("next_title")
    val nextTitle: String? = null,
    @SerialName("run_id")
    val runId: Long? = null,
    val automations: Int = 0,
    @SerialName("owner_person")
    val ownerPerson: String? = null,
    val enabled: Boolean? = null,
    val rev: Int? = null,
)

@Serializable
data class HiveActivityItem(
    val type: String = "",
    val id: Long? = null,
    @SerialName("automation_id")
    val automationId: Long? = null,
    val title: String? = null,
    @SerialName("bee_id")
    val beeId: String? = null,
    val outcome: String? = null,
    val summary: String? = null,
    val changed: Boolean? = null,
    val delivered: Boolean? = null,
    val kind: String? = null,
    val ref: String? = null,
    val rev: Int? = null,
    val op: String? = null,
    @SerialName("author_kind")
    val authorKind: String? = null,
    @SerialName("author_ref")
    val authorRef: String? = null,
    val via: String? = null,
    val reason: String? = null,
    val undoable: Boolean? = null,
    val at: String? = null,
)

@Serializable
data class HiveLiveResponse(
    val counts: HiveCounts = HiveCounts(),
    val attention: List<JsonElement> = emptyList(),
    val paused: Boolean = false,
    val autonomy: Boolean = false,
    @SerialName("social_today")
    val socialToday: HiveSocialToday = HiveSocialToday(),
    val bees: List<HiveBee> = emptyList(),
    val activity: List<HiveActivityItem> = emptyList(),
    val now: String? = null,
)

@Serializable
data class HiveBeeListResponse(
    val bees: List<HiveBee> = emptyList(),
    val rev: Int? = null,
)

data class HiveSnapshot(
    val bees: List<HiveBee>,
    val counts: HiveCounts = HiveCounts(),
    val paused: Boolean = false,
    val now: String? = null,
    val adminEndpoint: Boolean = false,
)

@Serializable
data class BeeBudget(
    @SerialName("max_seconds")
    val maxSeconds: Int? = null,
    @SerialName("max_output_tokens")
    val maxOutputTokens: Int? = null,
    @SerialName("max_tool_calls")
    val maxToolCalls: Int? = null,
)

@Serializable
data class Bee(
    val id: String,
    val name: String = "",
    val role: String = "",
    val kind: String? = null,
    val mascot: String? = null,
    val accent: String? = null,
    val description: String = "",
    val skills: List<String> = emptyList(),
    val prompt: String = "",
    @SerialName("model_role")
    val modelRole: String = "primary",
    @SerialName("tool_grants")
    val toolGrants: List<String> = emptyList(),
    val budget: BeeBudget? = null,
    @SerialName("colony_role")
    val colonyRole: String? = null,
    @SerialName("owner_person")
    val ownerPerson: String? = null,
    val enabled: Boolean = true,
    @SerialName("seeded_from")
    val seededFrom: String? = null,
    @SerialName("tool_pack")
    val toolPack: String? = null,
    val avatar: String? = null,
    val tagline: String? = null,
    val rev: Int = 1,
    @SerialName("created_at")
    val createdAt: String? = null,
    @SerialName("updated_at")
    val updatedAt: String? = null,
    @SerialName("effective_grants")
    val effectiveGrants: List<String>? = null,
) {
    val tools: List<String>
        get() = effectiveGrants ?: toolGrants
}

@Serializable
data class BeeRun(
    val id: Long,
    @SerialName("automation_id")
    val automationId: Long = 0,
    @SerialName("automation_title")
    val automationTitle: String = "",
    @SerialName("bee_id")
    val beeId: String = "",
    @SerialName("trigger_kind")
    val triggerKind: String = "",
    @SerialName("started_at")
    val startedAt: String = "",
    @SerialName("finished_at")
    val finishedAt: String? = null,
    @SerialName("duration_ms")
    val durationMs: Double? = null,
    val outcome: String = "",
    val changed: Boolean = false,
    val summary: String? = null,
    val delivered: Boolean = false,
    val error: String? = null,
)

@Serializable
data class BeeRunsResponse(
    val runs: List<BeeRun> = emptyList(),
    val more: Boolean = false,
)

@Serializable
data class BeeThread(
    val text: String = "",
    val since: String? = null,
)

@Serializable
data class BeeJournalEntry(
    val kind: String = "",
    val text: String = "",
    @SerialName("created_at")
    val createdAt: String = "",
    @SerialName("run_id")
    val runId: Long? = null,
    val importance: Int? = null,
)

@Serializable
data class BeeLife(
    val mood: String? = null,
    val interests: List<String> = emptyList(),
    val story: String = "",
    @SerialName("story_updated_at")
    val storyUpdatedAt: String? = null,
    val threads: List<BeeThread> = emptyList(),
    val journal: List<BeeJournalEntry> = emptyList(),
)

@Serializable
data class RevisionDiff(
    @SerialName("changed_fields")
    val changedFields: List<String> = emptyList(),
    val text: String = "",
    @SerialName("previous_rev")
    val previousRev: Int? = null,
)

@Serializable
data class Revision(
    val id: Long? = null,
    val rev: Int = 0,
    val op: String = "",
    @SerialName("author_kind")
    val authorKind: String = "",
    @SerialName("author_ref")
    val authorRef: String? = null,
    val via: String? = null,
    val reason: String? = null,
    @SerialName("created_at")
    val createdAt: String = "",
    val body: JsonElement? = null,
    val diff: RevisionDiff? = null,
)

@Serializable
data class BeeHistoryResponse(
    val id: String = "",
    val revisions: List<Revision> = emptyList(),
)

@Serializable
data class RunStep(
    val id: Long? = null,
    @SerialName("run_id")
    val runId: Long? = null,
    val seq: Int = 0,
    val kind: String = "",
    val name: String? = null,
    @SerialName("started_at")
    val startedAt: String? = null,
    val ms: Double? = null,
    val ok: Boolean? = null,
    val detail: JsonElement? = null,
)

@Serializable
data class RunDetail(
    val id: Long,
    @SerialName("automation_id")
    val automationId: Long = 0,
    @SerialName("automation_title")
    val automationTitle: String? = null,
    @SerialName("bee_id")
    val beeId: String = "",
    @SerialName("bee_rev")
    val beeRev: Int? = null,
    @SerialName("automation_rev")
    val automationRev: Int? = null,
    @SerialName("trigger_kind")
    val triggerKind: String = "",
    @SerialName("started_at")
    val startedAt: String = "",
    @SerialName("finished_at")
    val finishedAt: String? = null,
    @SerialName("duration_ms")
    val durationMs: Double? = null,
    val outcome: String = "",
    val changed: Boolean = false,
    val summary: String? = null,
    val delivered: Boolean = false,
    @SerialName("tokens_in")
    val tokensIn: Int? = null,
    @SerialName("tokens_out")
    val tokensOut: Int? = null,
    @SerialName("tool_calls")
    val toolCalls: Int? = null,
    val error: String? = null,
    val steps: List<RunStep> = emptyList(),
)

@Serializable
data class AutomationTrigger(
    val type: String? = null,
    val rrule: String? = null,
    val timezone: String? = null,
    @SerialName("secret_ref")
    val secretRef: String? = null,
)

@Serializable
data class AutomationSummary(
    val id: Long = 0,
    val slug: String? = null,
    @SerialName("person_key")
    val personKey: String? = null,
    val title: String = "",
    val kind: String? = null,
    @SerialName("bee_id")
    val beeId: String = "",
    val instruction: String? = null,
    val tools: List<String> = emptyList(),
    val trigger: AutomationTrigger? = null,
    val condition: String? = null,
    @SerialName("match_hint")
    val matchHint: String? = null,
    val delivery: JsonElement? = null,
    val status: String = "",
    @SerialName("last_run_at")
    val lastRunAt: String? = null,
    @SerialName("last_result")
    val lastResult: String? = null,
    @SerialName("consecutive_failures")
    val consecutiveFailures: Int? = null,
    val rev: Int? = null,
    @SerialName("updated_at")
    val updatedAt: String? = null,
    @SerialName("next_run_at")
    val nextRunAt: String? = null,
    @SerialName("last_outcome")
    val lastOutcome: String? = null,
)

@Serializable
data class AutomationsResponse(
    val automations: List<AutomationSummary> = emptyList(),
    val rev: Int? = null,
)

@Serializable
data class PauseRequest(
    val paused: Boolean,
)

@Serializable
data class PauseResponse(
    val paused: Boolean = false,
)
