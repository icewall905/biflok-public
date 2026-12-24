package org.biflok.android.feature.desktop

import android.graphics.Bitmap
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.biflok.android.core.net.Outcome
import org.biflok.android.core.net.displayMessage
import org.biflok.android.core.settings.AppSettings
import org.biflok.android.core.settings.DesktopToggles

data class DesktopListUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val items: List<SessionItem> = emptyList(),
    val error: String? = null,
    /** The signed-in person key from the socket's `welcome`, once known. */
    val me: String? = null,
)

/** Monitor-only for this phone: another person's PC (admins see those greyed). */
fun SessionItem.isOthers(me: String?): Boolean = if (me != null) person != me else !controllable && remoteAllowed

fun SessionItem.controlText(me: String?): String =
    when {
        isOthers(me) -> "Monitor only"
        controllable -> "Phone control: allowed"
        !remoteAllowed -> "Phone control: off on PC"
        else -> "Phone control: not supported by this Desktop Bee"
    }

/** Whether the PC is watching, or null while a turn runs and its mode does not say. */
private fun SessionItem.watchReport(): Boolean? =
    when (mode) {
        "watching" -> true
        "idle" -> false
        else -> null
    }

/**
 * Desktop list: `GET /desktop/live` for the first load and pull-to-refresh; while the screen is
 * open the phone socket's `sessions` messages keep it current.
 */
class DesktopListViewModel(
    private val load: suspend () -> Outcome<List<SessionItem>>,
    private val link: RemoteLink?,
) : ViewModel() {
    private val _uiState = MutableStateFlow(DesktopListUiState())
    val uiState: StateFlow<DesktopListUiState> = _uiState.asStateFlow()

    init {
        refresh(initial = true)
        link?.let { remote ->
            remote.acquire()
            viewModelScope.launch {
                remote.state.collect { state ->
                    _uiState.update { current ->
                        val live = if (state.sessionsKnown) state.sessions else null
                        current.copy(
                            me = state.person ?: current.me,
                            items = live ?: current.items,
                            loading = if (live != null) false else current.loading,
                            error = if (live != null) null else current.error,
                        )
                    }
                }
            }
        }
    }

    fun refresh(initial: Boolean = false) {
        _uiState.update { if (initial) it.copy(loading = true) else it.copy(refreshing = true) }
        viewModelScope.launch {
            when (val outcome = load()) {
                is Outcome.Ok ->
                    _uiState.update { it.copy(loading = false, refreshing = false, items = outcome.value, error = null) }
                is Outcome.Err ->
                    _uiState.update { it.copy(loading = false, refreshing = false, error = outcome.error.displayMessage) }
            }
        }
    }

    override fun onCleared() {
        link?.release()
    }

    companion object {
        fun factory(
            load: suspend () -> Outcome<List<SessionItem>>,
            link: RemoteLink?,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = DesktopListViewModel(load, link) as T
            }
    }
}

data class DesktopRemoteUiState(
    val remote: RemoteState = RemoteState(),
    val sessionId: String = "",
    val composer: String = "",
    val answer: String = "",
    /** "Let it drive" for the turns sent from here; off until the person turns it on for this PC. */
    val letItDrive: Boolean = false,
    /** Optimistic Watch toggle until the PC reports its mode. */
    val watchRequest: Boolean? = null,
    /** Whether the PC watches, as last reported between turns: during one, its mode says only asking or driving. */
    val watchReported: Boolean = false,
    val refreshEnabled: Boolean = true,
) {
    val session: SessionItem? get() = remote.session ?: remote.sessions.firstOrNull { it.id == sessionId }

    val watching: Boolean get() = watchRequest ?: watchReported

    val connected: Boolean get() = remote.connection == RemoteConnection.Connected

    /** Why this phone can only watch, or null when it may control the PC. */
    val readOnlyReason: String?
        get() {
            val item = session
            return when {
                remote.endedReason != null -> "Desktop Bee stopped on the PC."
                !remote.remoteEnabled -> "Phone control is turned off on the server."
                item == null -> null
                item.isOthers(remote.person) -> "Monitoring only — this is ${item.personName.ifBlank { item.person }}'s PC."
                !item.remoteAllowed -> "Turn on 'Allow control from my phone' on the PC."
                !item.controllable -> "This PC's Desktop Bee can't be controlled from a phone."
                else -> null
            }
        }

    val canControl: Boolean get() = session?.controllable == true && readOnlyReason == null

    val canSend: Boolean get() = canControl && connected && composer.isNotBlank() && !remote.turnRunning
}

/** Where the two switches are remembered, per PC name (a session id changes with every start). */
interface DesktopToggleStore {
    suspend fun load(pc: String): DesktopToggles

    suspend fun saveLetItDrive(
        pc: String,
        on: Boolean,
    )

    suspend fun saveWatch(
        pc: String,
        on: Boolean,
    )

    class InSettings(
        private val settings: AppSettings,
    ) : DesktopToggleStore {
        override suspend fun load(pc: String) = settings.desktopToggles(pc)

        override suspend fun saveLetItDrive(
            pc: String,
            on: Boolean,
        ) = settings.setDesktopLetItDrive(pc, on)

        override suspend fun saveWatch(
            pc: String,
            on: Boolean,
        ) = settings.setDesktopWatch(pc, on)
    }
}

/** One Desktop remote screen (05 §5.4). Holds the shared socket while open. */
class DesktopRemoteViewModel(
    private val link: RemoteLink,
    private val sessionId: String,
    private val toggles: DesktopToggleStore,
    private val onPhoneTurnStarted: (sessionId: String) -> Unit = {},
    private val decodeDispatcher: CoroutineDispatcher = Dispatchers.Default,
    private val decodeFrame: (String) -> Bitmap? = FrameDecoder::decode,
    private val snapshotCooldownMillis: Long = SNAPSHOT_MIN_INTERVAL_MILLIS,
    private val liveIntervalMillis: Long = LIVE_FRAME_INTERVAL_MILLIS,
) : ViewModel() {
    private var liveJob: Job? = null

    /** The PC the switches are remembered for; null until it is known and its switches are restored. */
    private var pc: String? = null

    private val local = MutableStateFlow(DesktopRemoteUiState(sessionId = sessionId))
    val uiState: StateFlow<DesktopRemoteUiState> = local.asStateFlow()

    private val _frame = MutableStateFlow<Bitmap?>(null)

    /** Latest decoded frame; memory only, dropped when the screen goes away. */
    val frame: StateFlow<Bitmap?> = _frame.asStateFlow()

    init {
        link.acquire()
        link.attach(sessionId)
        viewModelScope.launch {
            var reported: Boolean? = null
            link.state.collect { remote ->
                local.update { it.copy(remote = remote) }
                val session = remote.session?.takeIf { it.id == sessionId } ?: return@collect
                val watching = session.watchReport()
                if (watching != null && watching != reported) {
                    reported = watching
                    local.update { it.copy(watchReported = watching, watchRequest = null) }
                    // Also when it was switched on the PC itself, so the phone never undoes that later.
                    pc?.let { toggles.saveWatch(it, watching) }
                }
                if (pc == null && session.controllable && remote.connection == RemoteConnection.Connected) {
                    restoreToggles(session)
                }
            }
        }
        viewModelScope.launch {
            link.state
                .map { it.frame }
                .distinctUntilChanged()
                .collectLatest { frame ->
                    val dataUrl = frame?.dataUrl
                    _frame.value =
                        if (dataUrl == null || frame.private) {
                            null
                        } else {
                            withContext(decodeDispatcher) { decodeFrame(dataUrl) }
                        }
                }
        }
    }

    /** Puts both switches back as this PC's were left; a PC that stopped watching is asked to again. */
    private suspend fun restoreToggles(session: SessionItem) {
        val name = pcTitle(session)
        val saved = toggles.load(name)
        pc = name
        if (saved.letItDrive) local.update { it.copy(letItDrive = true) }
        when (session.watchReport()) {
            true -> if (!saved.watch) toggles.saveWatch(name, true)
            false -> if (saved.watch) setWatching(true)
            null -> local.update { it.copy(watchReported = saved.watch) }
        }
    }

    fun onComposerChange(text: String) {
        local.update { it.copy(composer = text.take(REMOTE_TURN_TEXT_MAX_LENGTH)) }
    }

    fun onAnswerChange(text: String) {
        local.update { it.copy(answer = text.take(REMOTE_TURN_TEXT_MAX_LENGTH)) }
    }

    fun setLetItDrive(on: Boolean) {
        local.update { it.copy(letItDrive = on) }
        val name = pc ?: return
        viewModelScope.launch { toggles.saveLetItDrive(name, on) }
    }

    fun setWatching(on: Boolean) {
        if (!link.watch(on)) return
        local.update { it.copy(watchRequest = on) }
        val name = pc ?: return
        viewModelScope.launch { toggles.saveWatch(name, on) }
    }

    /** Send while idle; STOP (cancel, no confirmation) while a turn runs. */
    fun sendOrStop() {
        val state = local.value
        val turn = state.remote.turn
        if (turn != null) {
            link.cancel(turn.id)
            return
        }
        if (!state.canSend) return
        val id = link.sendTurn(state.composer, allowActions = state.letItDrive) ?: return
        local.update { it.copy(composer = "") }
        if (id.isNotEmpty()) onPhoneTurnStarted(sessionId)
    }

    fun stop() {
        link.state.value.turn
            ?.id
            ?.let(link::cancel)
    }

    fun confirm(ok: Boolean) {
        val confirm = local.value.remote.confirm ?: return
        link.confirm(confirm.id, ok)
    }

    fun sendAnswer() {
        val ask = local.value.remote.ask ?: return
        val text = local.value.answer.trim()
        if (text.isEmpty()) return
        if (link.answer(ask.id, text)) local.update { it.copy(answer = "") }
    }

    fun refreshFrame() {
        if (!local.value.refreshEnabled || !local.value.canControl) return
        link.snapshot() ?: return
        local.update { it.copy(refreshEnabled = false) }
        viewModelScope.launch {
            delay(snapshotCooldownMillis)
            local.update { it.copy(refreshEnabled = true) }
        }
    }

    /**
     * Keeps the PC screen fresh while it is on show: one snapshot a second, never two in flight.
     * The screen turns this on when it resumes and off when it pauses, so nothing is fetched in
     * the background.
     */
    fun setLiveView(on: Boolean) {
        liveJob?.cancel()
        liveJob = null
        if (!on) return
        liveJob =
            viewModelScope.launch {
                while (isActive) {
                    val current = local.value
                    if (current.canControl && current.connected && current.remote.pendingSnapshotId == null) {
                        link.snapshot()
                    }
                    delay(liveIntervalMillis)
                }
            }
    }

    fun reconnect() {
        link.connect()
        link.attach(sessionId)
    }

    override fun onCleared() {
        _frame.value = null
        // A phone turn keeps the attachment so RemoteTurnService can follow it to the end.
        if (!link.state.value.phoneTurnRunning) link.detach()
        link.clearFrame()
        link.release()
    }

    companion object {
        fun factory(
            link: RemoteLink,
            sessionId: String,
            toggles: DesktopToggleStore,
            onPhoneTurnStarted: (String) -> Unit,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    DesktopRemoteViewModel(link, sessionId, toggles, onPhoneTurnStarted) as T
            }
    }
}
