package org.biflok.android.feature.mailtriage

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

/** What the app says when the item or mailbox is not this person's (05 §5.1 hides both as 404). */
const val MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE = "This message is not available."

/** Kind of `POST …/correct` verdicts (03 §3.9). */
const val VERDICT_IMPORTANT = "important"
const val VERDICT_NOT_IMPORTANT = "not_important"

/** A re-run's answer that waits for Apply or Discard (03 §3.10); it is not applied yet. */
data class MailTriageRerunResult(
    val decision: DecisionDto,
    val before: DecisionSnapshot,
)

/** The item's fields a re-run can change, kept to show the diff (07 §7.3 detail history). */
data class DecisionSnapshot(
    val important: Boolean? = null,
    val category: String? = null,
    val reason: String? = null,
    val confidence: Double? = null,
) {
    companion object {
        fun of(item: ItemDetailDto): DecisionSnapshot =
            DecisionSnapshot(
                important = item.important,
                category = item.category,
                reason = item.reason,
                confidence = item.confidence,
            )

        fun of(decision: DecisionDto): DecisionSnapshot =
            DecisionSnapshot(
                important = decision.important,
                category = decision.category,
                reason = decision.reason,
                confidence = decision.confidence,
            )
    }
}

data class MailTriageItemUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val item: ItemDetailDto? = null,
    val error: String? = null,
    val notFound: Boolean = false,
    val forbidden: Boolean = false,
    /** Correct, Re-run, Apply, Retry now, Mark unread and a refresh are all in flight one at a time. */
    val actionRunning: Boolean = false,
    val actionError: String? = null,
    val notice: String? = null,
    val rerun: MailTriageRerunResult? = null,
    /** An action's answer was lost (offline); the item may have changed, so offer a reload. */
    val staleAfterAction: Boolean = false,
) {
    /** Retry now is offered only while the item waits for another attempt (05 §5.1). */
    val canRetry: Boolean
        get() {
            val state = item?.state.orEmpty()
            return state == "deferred" || state == "retry_wait"
        }

    /** Mark unread is offered only after Postmaster marked the message read (05 §5.1). */
    val canMarkUnread: Boolean get() = item?.action == "marked_read"

    /** Correct needs a decision the user can disagree with. */
    val canCorrect: Boolean
        get() {
            val item = item ?: return false
            return item.decision != "pending" && item.decision != "skipped" && item.state != "processing"
        }
}

class MailTriageItemViewModel(
    private val repository: MailTriageRepository,
    private val itemId: Long,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MailTriageItemUiState())
    val uiState: StateFlow<MailTriageItemUiState> = _uiState.asStateFlow()

    private var loadJob: Job? = null

    init {
        load()
    }

    fun refresh() {
        load(force = true)
    }

    fun retry() {
        load(force = true)
    }

    /** `POST …/correct` (03 §3.9): records the verdict and optionally marks the message unread. */
    fun correct(
        verdict: String,
        note: String?,
        markUnread: Boolean,
    ) {
        runAction(success = "Correction saved.") {
            repository.correct(
                itemId,
                verdict = verdict,
                note = note?.trim()?.ifBlank { null },
                markUnread = markUnread.takeIf { it },
            )
        }
    }

    /** `POST …/rerun` (03 §3.10): classifies again, then waits for Apply or Discard. */
    fun rerun() {
        if (_uiState.value.actionRunning) return
        val item = _uiState.value.item ?: return
        _uiState.update { it.copy(actionRunning = true, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val outcome = repository.rerun(itemId)) {
                is Outcome.Ok ->
                    _uiState.update {
                        it.copy(
                            actionRunning = false,
                            actionError = null,
                            rerun = MailTriageRerunResult(outcome.value, DecisionSnapshot.of(item)),
                        )
                    }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(actionRunning = false, actionError = mailTriageItemActionError(outcome.error))
                    }
            }
        }
    }

    fun discardRerun() {
        _uiState.update { it.copy(rerun = null, actionError = null) }
    }

    /** `POST …/decisions/{id}/apply`: copies the re-run onto the item and acts on it. */
    fun applyRerun() {
        val rerun = _uiState.value.rerun ?: return
        runAction(success = "Re-run applied.") {
            repository.applyDecision(itemId, rerun.decision.id).also { outcome ->
                if (outcome is Outcome.Ok) _uiState.update { it.copy(rerun = null) }
            }
        }
    }

    fun retryNow() {
        runAction(success = "Queued for another try.") { repository.retry(itemId) }
    }

    fun markUnread() {
        runAction(success = "Marked unread.") { repository.markUnread(itemId) }
    }

    private fun runAction(
        success: String,
        call: suspend () -> Outcome<ItemDetailDto>,
    ) {
        if (_uiState.value.actionRunning) return
        _uiState.update { it.copy(actionRunning = true, actionError = null, notice = null) }
        viewModelScope.launch {
            when (val outcome = call()) {
                is Outcome.Ok ->
                    _uiState.update {
                        it.copy(
                            actionRunning = false,
                            actionError = null,
                            notice = success,
                            loading = false,
                            refreshing = false,
                            staleAfterAction = false,
                            item = outcome.value,
                        )
                    }
                is Outcome.Err -> {
                    val message = mailTriageItemActionError(outcome.error)
                    _uiState.update {
                        if (outcome.error is ApiError.Offline) {
                            // A lost answer may still have been saved; read the item again.
                            it.copy(actionRunning = false, actionError = message, staleAfterAction = true)
                        } else {
                            it.copy(actionRunning = false, actionError = message)
                        }
                    }
                }
            }
        }
    }

    fun refreshAfterAction() {
        load(force = true)
    }

    private fun load(force: Boolean = false) {
        if (loadJob?.isActive == true && !force) return
        loadJob?.cancel()
        val current = _uiState.value
        if (current.item != null) {
            _uiState.update { it.copy(refreshing = true, error = null, staleAfterAction = false) }
        } else {
            _uiState.update { it.copy(loading = true, refreshing = false, error = null, notFound = false, forbidden = false) }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.item(itemId)) {
                    is Outcome.Ok ->
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                staleAfterAction = false,
                                item = outcome.value,
                                error = null,
                                notFound = false,
                                forbidden = false,
                            )
                        }
                    is Outcome.Err -> {
                        val error = outcome.error
                        val message = mailTriageItemErrorText(error)
                        _uiState.update {
                            when {
                                error is ApiError.NotFound ->
                                    it.copy(
                                        loading = false,
                                        refreshing = false,
                                        staleAfterAction = false,
                                        error = message,
                                        notFound = true,
                                        item = null,
                                    )
                                error is ApiError.Forbidden ->
                                    it.copy(
                                        loading = false,
                                        refreshing = false,
                                        staleAfterAction = false,
                                        error = message,
                                        forbidden = true,
                                        item = null,
                                    )
                                it.item == null ->
                                    it.copy(loading = false, refreshing = false, staleAfterAction = false, error = message)
                                else -> it.copy(loading = false, refreshing = false, staleAfterAction = false, error = message)
                            }
                        }
                    }
                }
            }
    }

    companion object {
        fun factory(
            repository: MailTriageRepository,
            itemId: Long,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = MailTriageItemViewModel(repository, itemId) as T
            }
    }
}

/** A load that failed: 403 says whose mail it is, a hidden item says it is not available. */
fun mailTriageItemErrorText(error: ApiError): String =
    when (error) {
        is ApiError.NotFound -> MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE
        else -> mailTriageErrorText(error)
    }

/** An action that failed; the server's own text wins for a 4xx (e.g. "only deferred items can retry"). */
fun mailTriageItemActionError(error: ApiError): String =
    when (error) {
        ApiError.Offline -> "You're offline. Reconnect to try again."
        is ApiError.NotFound -> MAIL_TRIAGE_ITEM_NOT_FOUND_MESSAGE
        is ApiError.Conflict, is ApiError.Validation, is ApiError.Forbidden -> error.displayMessage
        else -> error.displayMessage
    }

/** "Channels: matrix ok; ntfy failed" from the `notify_detail` object (05 §5.1). */
fun mailTriageNotifyDetailLines(detail: JsonObject): List<String> =
    detail.entries.mapNotNull { (channel, value) ->
        val ok = notifyOk(value) ?: return@mapNotNull null
        "$channel ${if (ok) "✓ delivered" else "✗ failed"}"
    }

private fun notifyOk(value: JsonElement): Boolean? =
    when (value) {
        is JsonPrimitive ->
            when (value.contentOrNull?.lowercase()) {
                "ok", "true", "delivered", "sent", "queued", "success" -> true
                "failed", "error", "false", "undelivered" -> false
                else -> null
            }
        is JsonObject -> {
            val marked = value["ok"]?.let(::notifyOk)
            val status = (value["status"] as? JsonPrimitive)?.contentOrNull?.lowercase()
            marked ?: when (status) {
                "ok", "delivered", "sent", "queued", "success" -> true
                "failed", "error", "undelivered" -> false
                else -> null
            }
        }
        else -> null
    }

/** The human line for a decision history entry. */
fun decisionHistoryLabel(decision: DecisionDto): String =
    when (decision.kind) {
        "rerun" -> "Re-run"
        else -> "Initial decision"
    } + if (decision.applied) " (applied)" else " (not applied)"

/** "Important", "Not important" or "Uncertain" for a verdict in the history and the re-run diff. */
fun verdictLabel(important: Boolean?): String =
    when (important) {
        true -> "Important"
        false -> "Not important"
        null -> "No decision"
    }

/** "confidence 74%" of the history rows. */
fun historyConfidence(confidence: Double?): String = "confidence ${confidencePct(confidence)}"

/** 07 §7.3 history diff: what the item said before the re-run and what the re-run says. */
fun rerunDiffLines(
    before: DecisionSnapshot,
    after: DecisionDto,
): List<String> {
    val candidate = DecisionSnapshot.of(after)
    val lines = mutableListOf<String>()
    if (before.important != candidate.important) {
        lines += "Verdict: ${verdictLabel(before.important)} → ${verdictLabel(candidate.important)}"
    }
    if (before.category != candidate.category) {
        lines += "Category: ${categoryLabel(before.category)} → ${categoryLabel(candidate.category)}"
    }
    if (before.confidence != candidate.confidence) {
        lines += "Confidence: ${confidencePct(before.confidence)} → ${confidencePct(candidate.confidence)}"
    }
    if (before.reason != candidate.reason && !candidate.reason.isNullOrBlank()) {
        lines += "Reason: ${candidate.reason}"
    }
    if (lines.isEmpty()) lines += "The re-run agrees with the current decision."
    return lines
}

/** The event `kind` of 03 §3.8 as words. */
fun eventKindLabel(kind: String?): String =
    when (kind.orEmpty().lowercase()) {
        "queued" -> "Queued"
        "claimed" -> "Processing started"
        "extracted" -> "Read"
        "rule_matched" -> "Rule matched"
        "model_called" -> "Model asked"
        "model_invalid" -> "Model answer rejected"
        "classified" -> "Classified"
        "upgraded" -> "Kept important (uncertain)"
        "marked_read" -> "Marked read"
        "notified" -> "Alert sent"
        "notify_failed" -> "Alert failed"
        "retry_scheduled" -> "Will try again"
        "deferred" -> "Needs manual review"
        "skipped" -> "Skipped"
        "corrected" -> "You corrected it"
        "rerun_requested" -> "Re-run asked"
        "marked_unread" -> "Marked unread"
        else -> kind?.takeIf { it.isNotBlank() } ?: "Event"
    }

/** A short, non-secret line for an event's `detail`; keys the item page already shows are skipped. */
fun eventDetailLine(detail: JsonObject): String {
    val parts = mutableListOf<String>()
    for ((key, value) in detail) {
        if (key == "channels") {
            val channels =
                (value as? kotlinx.serialization.json.JsonArray)
                    ?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }
                    ?.filter { it.isNotBlank() }
                    .orEmpty()
            if (channels.isNotEmpty()) parts += channels.joinToString(", ")
            continue
        }
        val text =
            when (value) {
                is JsonNull -> ""
                is JsonPrimitive -> value.contentOrNull.orEmpty()
                else -> ""
            }
        if (text.isBlank()) continue
        parts += if (key == "error" || key == "reason") text else "$key: $text"
    }
    return parts.joinToString(" · ")
}
