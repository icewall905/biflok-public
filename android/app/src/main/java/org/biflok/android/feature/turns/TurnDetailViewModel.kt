package org.biflok.android.feature.turns

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

data class TurnDetailUiState(
    val loading: Boolean = true,
    val turn: TurnDetailDto? = null,
    val error: String? = null,
    val comment: String = "",
    val saving: Boolean = false,
    /** What the last save did, such as "Comment saved."; cleared when the comment is edited. */
    val followupNote: String? = null,
    val followupError: String? = null,
    val labelling: Boolean = false,
    val labelError: String? = null,
    val explaining: Boolean = false,
    val explanation: TurnExplanation? = null,
    val explainError: String? = null,
    /** How many marks and labels were saved here, so the list behind knows to catch up. */
    val changes: Int = 0,
)

class TurnDetailViewModel(
    private val repository: TurnsRepository,
    private val turnId: Long,
) : ViewModel() {
    private val _uiState = MutableStateFlow(TurnDetailUiState())
    val uiState: StateFlow<TurnDetailUiState> = _uiState.asStateFlow()

    init {
        load()
    }

    fun load() {
        _uiState.update { it.copy(loading = true, error = null) }
        viewModelScope.launch {
            val outcome = repository.turn(turnId)
            _uiState.update {
                when (outcome) {
                    is Outcome.Ok ->
                        it.copy(
                            loading = false,
                            turn = outcome.value,
                            comment =
                                outcome.value.followup
                                    ?.comment
                                    .orEmpty(),
                        )
                    is Outcome.Err -> it.copy(loading = false, error = outcome.error.displayMessage)
                }
            }
        }
    }

    fun onCommentChange(text: String) {
        _uiState.update { it.copy(comment = text.take(COMMENT_MAX_LENGTH), followupNote = null) }
    }

    /** Marks the turn, or saves the comment of one already marked. */
    fun mark() {
        saveFollowup {
            when (val outcome = repository.mark(turnId, _uiState.value.comment)) {
                is Outcome.Ok -> {
                    val saved = outcome.value
                    followedUp(saved, if (saved.comment.isNullOrEmpty()) "Marked for follow-up." else "Comment saved.")
                }
                is Outcome.Err -> _uiState.update { it.copy(followupError = outcome.error.displayMessage) }
            }
        }
    }

    fun unmark() {
        saveFollowup {
            when (val outcome = repository.unmark(turnId)) {
                is Outcome.Ok -> followedUp(null, "Mark removed.")
                is Outcome.Err -> _uiState.update { it.copy(followupError = outcome.error.displayMessage) }
            }
        }
    }

    private fun saveFollowup(save: suspend () -> Unit) {
        if (_uiState.value.saving) return
        _uiState.update { it.copy(saving = true, followupNote = null, followupError = null) }
        viewModelScope.launch {
            save()
            _uiState.update { it.copy(saving = false) }
        }
    }

    private fun followedUp(
        followup: TurnFollowup?,
        note: String,
    ) {
        _uiState.update {
            it.copy(
                turn = it.turn?.copy(followup = followup),
                comment = followup?.comment.orEmpty(),
                followupNote = note,
                changes = it.changes + 1,
            )
        }
    }

    fun label(label: TurnLabel) {
        if (_uiState.value.labelling) return
        _uiState.update { it.copy(labelling = true, labelError = null) }
        viewModelScope.launch {
            val outcome = repository.label(turnId, label)
            _uiState.update {
                when (outcome) {
                    is Outcome.Ok ->
                        it.copy(
                            labelling = false,
                            turn = it.turn?.copy(label = outcome.value.label),
                            changes = it.changes + 1,
                        )
                    is Outcome.Err -> it.copy(labelling = false, labelError = outcome.error.displayMessage)
                }
            }
        }
    }

    fun explain() {
        if (_uiState.value.explaining) return
        _uiState.update { it.copy(explaining = true, explainError = null) }
        viewModelScope.launch {
            val outcome = repository.explain(turnId)
            _uiState.update {
                when (outcome) {
                    is Outcome.Ok -> it.copy(explaining = false, explanation = outcome.value)
                    is Outcome.Err -> it.copy(explaining = false, explainError = outcome.error.displayMessage)
                }
            }
        }
    }

    companion object {
        /** The server refuses a longer comment. */
        private const val COMMENT_MAX_LENGTH = 1000

        fun factory(
            repository: TurnsRepository,
            turnId: Long,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = TurnDetailViewModel(repository, turnId) as T
            }
    }
}
