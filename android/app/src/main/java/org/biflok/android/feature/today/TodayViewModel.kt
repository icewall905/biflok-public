package org.biflok.android.feature.today

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage

sealed interface TodaySection<out T> {
    data object Loading : TodaySection<Nothing>

    data class Ready<T>(
        val value: T,
    ) : TodaySection<T>

    data class Failed(
        val message: String,
    ) : TodaySection<Nothing>
}

data class TodayUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val greetingName: String = "",
    val partOfDay: String = "",
    val assistantName: String? = null,
    val overview: TodaySection<MeOverviewDto> = TodaySection.Loading,
    val reminders: TodaySection<List<UpcomingReminder>> = TodaySection.Loading,
    val desktop: TodaySection<List<DesktopSessionDto>> = TodaySection.Loading,
    val hive: TodaySection<HiveSummary> = TodaySection.Loading,
    val feed: TodaySection<List<FeedItem>> = TodaySection.Loading,
    val fatalError: String? = null,
)

class TodayViewModel(
    private val repository: TodayDataSource,
) : ViewModel() {
    private val _uiState = MutableStateFlow(TodayUiState())
    val uiState: StateFlow<TodayUiState> = _uiState.asStateFlow()

    private var started = false
    private var inFlight = false
    private var role: String? = null

    fun ensureLoaded(role: String?) {
        if (started) return
        started = true
        load(role, initial = true)
    }

    fun refresh(role: String? = null) {
        if (role != null) this.role = role
        load(this.role, initial = false)
    }

    fun retry(role: String? = null) {
        refresh(role)
    }

    private fun load(
        role: String?,
        initial: Boolean,
    ) {
        if (inFlight) return
        inFlight = true
        _uiState.update { state ->
            if (initial) {
                state.copy(loading = true, refreshing = false)
            } else {
                state.copy(refreshing = true)
            }
        }
        viewModelScope.launch {
            try {
                val data = repository.load(role)
                apply(data)
            } finally {
                inFlight = false
            }
        }
    }

    private fun apply(data: TodayData) {
        val overviewSection = data.overview.toSection()
        val remindersSection = data.reminders.toSection()
        val desktopSection = data.desktop.toSection()
        val hiveSection = data.hive.toSection()
        val feedSection = data.feed.toSection()

        val allFailed =
            overviewSection is TodaySection.Failed &&
                remindersSection is TodaySection.Failed &&
                desktopSection is TodaySection.Failed &&
                hiveSection is TodaySection.Failed &&
                feedSection is TodaySection.Failed
        val fatalMessage =
            if (allFailed && overviewSection is TodaySection.Failed) {
                overviewSection.message
            } else {
                null
            }
        val overview =
            when (overviewSection) {
                is TodaySection.Ready -> overviewSection.value
                else -> null
            }
        _uiState.update { state ->
            state.copy(
                loading = false,
                refreshing = false,
                greetingName = overview?.greeting?.name.orEmpty(),
                partOfDay = overview?.greeting?.partOfDay.orEmpty(),
                assistantName = overview?.assistant?.name?.takeIf { it.isNotBlank() },
                overview = overviewSection,
                reminders = remindersSection,
                desktop = desktopSection,
                hive = hiveSection,
                feed = feedSection,
                fatalError = fatalMessage,
            )
        }
    }

    private fun <T> Outcome<T>.toSection(): TodaySection<T> =
        when (this) {
            is Outcome.Ok -> TodaySection.Ready(value)
            is Outcome.Err -> TodaySection.Failed(sectionMessage(error))
        }

    private fun sectionMessage(error: ApiError): String =
        when (error) {
            ApiError.NotFound -> "This is not available on your Biflok server yet."
            is ApiError.Forbidden -> error.message.ifBlank { error.displayMessage }
            else -> error.displayMessage
        }

    companion object {
        fun factory(repository: TodayDataSource): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = TodayViewModel(repository) as T
            }
    }
}
