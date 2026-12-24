package org.biflok.android.feature.messages

import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome

/** The unread count behind the top bar's messages button. A failed read keeps the last count. */
class UnreadMessagesViewModel(
    private val repository: MessagesDataSource,
    private val events: MessageEventSource? = null,
) : ViewModel() {
    private val _unread = MutableStateFlow(0)
    val unread: StateFlow<Int> = _unread.asStateFlow()
    private var loading: Job? = null

    fun refreshEvents(): Flow<MessageEvent> = events?.debouncedRefresh() ?: emptyFlow()

    /** The newest request wins, so a slow earlier answer cannot bring back a count already read. */
    fun refresh() {
        loading?.cancel()
        loading =
            viewModelScope.launch {
                val result = repository.unreadCount()
                if (result is Outcome.Ok) _unread.value = result.value
            }
    }

    companion object {
        fun factory(
            repository: MessagesDataSource,
            events: MessageEventSource? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = UnreadMessagesViewModel(repository, events) as T
            }
    }
}

/** [screen] identifies the open screen: the count is read again on each change, as reading marks messages read. */
@Composable
fun MessagesShortcutRoute(
    viewModel: UnreadMessagesViewModel,
    screen: Any?,
    onOpen: () -> Unit,
) {
    val unread by viewModel.unread.collectAsState()
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, screen, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) { viewModel.refresh() }
    }
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            viewModel.refreshEvents().collect { viewModel.refresh() }
        }
    }
    MessagesShortcut(unread = unread, onOpen = onOpen)
}

@Composable
fun MessagesShortcut(
    unread: Int,
    onOpen: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val label = if (unread > 0) "Messages, $unread unread" else "Messages"
    IconButton(
        onClick = onOpen,
        modifier = modifier.testTag("open_messages").semantics { contentDescription = label },
    ) {
        BadgedBox(
            badge = {
                if (unread > 0) {
                    Badge(
                        containerColor = MaterialTheme.colorScheme.primary,
                        contentColor = MaterialTheme.colorScheme.onPrimary,
                        modifier = Modifier.clearAndSetSemantics {},
                    ) { Text(if (unread > 99) "99+" else unread.toString()) }
                }
            },
        ) {
            Icon(Icons.Outlined.ChatBubbleOutline, contentDescription = null, modifier = Modifier.size(24.dp))
        }
    }
}
