package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Send
import androidx.compose.material.icons.outlined.Archive
import androidx.compose.material.icons.outlined.AttachFile
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Drafts
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.Folder
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material.icons.outlined.Mail
import androidx.compose.material.icons.outlined.MarkEmailUnread
import androidx.compose.material.icons.outlined.Report
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.flow.Flow
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors

/** The Mail screen's top tabs (04 §4.6): Mailbox · Postmaster · Activity · Sent · Settings. */
enum class MailTab(
    val label: String,
) {
    Mailbox("Mailbox"),
    Postmaster("Postmaster"),
    Activity("Activity"),
    Sent("Sent"),
    Settings("Settings"),
}

private fun tabIcon(tab: MailTab): ImageVector =
    when (tab) {
        MailTab.Mailbox -> Icons.Outlined.Mail
        MailTab.Postmaster -> Icons.Outlined.AutoAwesome
        MailTab.Activity -> Icons.Outlined.History
        MailTab.Sent -> Icons.AutoMirrored.Outlined.Send
        MailTab.Settings -> Icons.Outlined.Settings
    }

/**
 * The tab row at the top of the Mail screens (04 §4.6): a scrollable segmented pill bar with
 * an icon per tab, honey-tinted for the active one. The overview, activity and settings
 * screens stay and are reached from these tabs, and Sent opens the Sent list.
 */
@Composable
fun MailTopTabs(
    selected: MailTab,
    onSelect: (MailTab) -> Unit,
    modifier: Modifier = Modifier,
) {
    val line = LocalBiflokColors.current.line
    Row(
        modifier =
            modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .testTag("mail_top_tabs"),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        MailTab.entries.forEach { tab ->
            val active = tab == selected
            Surface(
                onClick = { onSelect(tab) },
                modifier = Modifier.testTag("mail_tab_${tab.name.lowercase()}"),
                shape = CircleShape,
                color = if (active) MaterialTheme.colorScheme.primaryContainer else Color.Transparent,
                contentColor =
                    if (active) {
                        MaterialTheme.colorScheme.onPrimaryContainer
                    } else {
                        MaterialTheme.colorScheme.onSurfaceVariant
                    },
                border =
                    BorderStroke(
                        1.dp,
                        if (active) MaterialTheme.colorScheme.primary.copy(alpha = 0.35f) else line,
                    ),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Icon(
                        imageVector = tabIcon(tab),
                        contentDescription = null,
                        modifier = Modifier.size(16.dp),
                    )
                    Text(
                        text = tab.label,
                        style = MaterialTheme.typography.labelLarge,
                        maxLines = 1,
                    )
                }
            }
        }
    }
}

/**
 * The mailbox (04 §4.6): a large "Mail" title with Compose, the Apple Mail-style search bar
 * (instant cached filtering while typing; Enter / IME Search queries the live server), the
 * account picker only with more than one account (04 §4.2), a folder rail with role icons, the
 * unread filter, and a clean list of message rows with unread accent, attachment icon and
 * Postmaster decision pill. Pull-to-refresh and "Load more" via `next_offset` are retained.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MailboxScreen(
    state: MailboxUiState,
    onSelectAccount: (Long) -> Unit,
    onSelectFolder: (String) -> Unit,
    onUnreadOnlyChange: (Boolean) -> Unit,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onLoadMore: () -> Unit,
    onRetryLoadMore: () -> Unit,
    onOpenMessage: (accountId: Long, uid: Long, folder: String) -> Unit,
    modifier: Modifier = Modifier,
    onSelectTab: (MailTab) -> Unit = {},
    onNewMail: (accountId: Long) -> Unit = {},
    onSearchTextChange: (String) -> Unit = {},
    onSubmitSearch: () -> Unit = {},
    notices: Flow<String>? = null,
    onFile: (MailMessageSummaryDto, MailFileAction) -> Unit = { _, _ -> },
    onToggleRead: (MailMessageSummaryDto) -> Unit = {},
    onConfirmDeleteForever: () -> Unit = {},
    onCancelDeleteForever: () -> Unit = {},
) {
    val snackbar = remember { SnackbarHostState() }
    LaunchedEffect(notices) {
        notices?.collect { text ->
            snackbar.currentSnackbarData?.dismiss()
            snackbar.showSnackbar(text)
        }
    }
    val folderKind = state.folders.firstOrNull { it.name == state.selectedFolder }?.special
    val rowActions = RowActions(folderKind = folderKind, onFile = onFile, onToggleRead = onToggleRead)
    Box(modifier = modifier.fillMaxSize()) {
        PullToRefreshBox(
            isRefreshing = state.refreshing,
            onRefresh = onRefresh,
            modifier = Modifier.fillMaxSize().testTag("mailbox_screen"),
        ) {
            BoxWithConstraints(modifier = Modifier.fillMaxSize()) {
                val wide = maxWidth >= 720.dp
                if (wide) {
                    Row(modifier = Modifier.fillMaxSize()) {
                        MailboxSidebar(
                            state = state,
                            onSelectAccount = onSelectAccount,
                            onSelectFolder = onSelectFolder,
                            onUnreadOnlyChange = onUnreadOnlyChange,
                            modifier = Modifier.width(232.dp).fillMaxHeight(),
                        )
                        Box(
                            modifier =
                                Modifier
                                    .width(1.dp)
                                    .fillMaxHeight()
                                    .background(LocalBiflokColors.current.line),
                        )
                        MailboxList(
                            state = state,
                            onSelectAccount = onSelectAccount,
                            onSelectFolder = onSelectFolder,
                            onUnreadOnlyChange = onUnreadOnlyChange,
                            onRefresh = onRefresh,
                            onRetry = onRetry,
                            onLoadMore = onLoadMore,
                            onRetryLoadMore = onRetryLoadMore,
                            onOpenMessage = onOpenMessage,
                            onSelectTab = onSelectTab,
                            onNewMail = onNewMail,
                            onSearchTextChange = onSearchTextChange,
                            onSubmitSearch = onSubmitSearch,
                            includePickers = false,
                            rowActions = rowActions,
                            modifier = Modifier.weight(1f).fillMaxHeight(),
                        )
                    }
                } else {
                    MailboxList(
                        state = state,
                        onSelectAccount = onSelectAccount,
                        onSelectFolder = onSelectFolder,
                        onUnreadOnlyChange = onUnreadOnlyChange,
                        onRefresh = onRefresh,
                        onRetry = onRetry,
                        onLoadMore = onLoadMore,
                        onRetryLoadMore = onRetryLoadMore,
                        onOpenMessage = onOpenMessage,
                        onSelectTab = onSelectTab,
                        onNewMail = onNewMail,
                        onSearchTextChange = onSearchTextChange,
                        onSubmitSearch = onSubmitSearch,
                        includePickers = true,
                        rowActions = rowActions,
                        modifier = Modifier.fillMaxSize(),
                    )
                }
            }
        }
        SnackbarHost(
            hostState = snackbar,
            modifier = Modifier.align(Alignment.BottomCenter).padding(16.dp).testTag("mailbox_snackbar"),
        )
    }
    state.confirmDeleteForever?.let { message ->
        AlertDialog(
            onDismissRequest = onCancelDeleteForever,
            title = { Text("Delete for good?") },
            text = {
                Text("“${message.subject?.ifBlank { null } ?: "(No subject)"}” is removed from the mail server. This cannot be undone.")
            },
            confirmButton = {
                TextButton(onClick = onConfirmDeleteForever, modifier = Modifier.testTag("mailbox_delete_forever")) {
                    Text("Delete forever", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(onClick = onCancelDeleteForever) { Text("Cancel") } },
        )
    }
}

/** What a row's swipes and long-press do in the open folder. */
private data class RowActions(
    val folderKind: String?,
    val onFile: (MailMessageSummaryDto, MailFileAction) -> Unit,
    val onToggleRead: (MailMessageSummaryDto) -> Unit,
)

@Composable
private fun MailboxList(
    state: MailboxUiState,
    onSelectAccount: (Long) -> Unit,
    onSelectFolder: (String) -> Unit,
    onUnreadOnlyChange: (Boolean) -> Unit,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onLoadMore: () -> Unit,
    onRetryLoadMore: () -> Unit,
    onOpenMessage: (accountId: Long, uid: Long, folder: String) -> Unit,
    onSelectTab: (MailTab) -> Unit,
    onNewMail: (accountId: Long) -> Unit,
    onSearchTextChange: (String) -> Unit,
    onSubmitSearch: () -> Unit,
    includePickers: Boolean,
    modifier: Modifier = Modifier,
    rowActions: RowActions? = null,
) {
    LazyColumn(
        modifier = modifier.testTag("mailbox"),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item(key = "tabs") {
            MailTopTabs(selected = MailTab.Mailbox, onSelect = onSelectTab)
        }
        item(key = "header") {
            MailboxHeader(
                state = state,
                onNewMail = onNewMail,
                onRetry = onRetry,
                onSearchTextChange = onSearchTextChange,
                onSubmitSearch = onSubmitSearch,
            )
        }
        if (includePickers) {
            item(key = "pickers") {
                Pickers(
                    state = state,
                    onSelectAccount = onSelectAccount,
                    onSelectFolder = onSelectFolder,
                    onUnreadOnlyChange = onUnreadOnlyChange,
                )
            }
        }
        when {
            state.loading -> {
                item(key = "loading") {
                    Column(modifier = Modifier.fillMaxWidth().testTag("mailbox_loading")) {
                        if (state.searchMode != MailSearchMode.Browse) {
                            Text(
                                text =
                                    when (state.searchMode) {
                                        MailSearchMode.Cached -> "Filtering cached mail…"
                                        MailSearchMode.Server -> "Searching the mail server…"
                                        MailSearchMode.Browse -> ""
                                    },
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier =
                                    Modifier
                                        .padding(horizontal = 4.dp, vertical = 4.dp)
                                        .testTag("mailbox_search_loading"),
                            )
                        }
                        LoadingList(rows = 5)
                    }
                }
            }
            state.error != null && state.messages.isEmpty() -> {
                item(key = "error") {
                    ErrorState(
                        message = state.error,
                        onRetry = onRetry,
                        modifier = Modifier.testTag("mailbox_error"),
                    )
                }
            }
            state.accounts.isEmpty() -> {
                item(key = "no_accounts") {
                    EmptyState(
                        title = "No mail account",
                        message = "Add an imap account in the console and its mail will show up here.",
                        modifier = Modifier.testTag("mailbox_no_accounts"),
                    )
                }
            }
            state.messages.isEmpty() -> {
                val mode = state.searchMode
                item(key = "empty") {
                    EmptyState(
                        title = if (mode == MailSearchMode.Cached) "No cached messages" else "No messages",
                        message =
                            when {
                                mode == MailSearchMode.Cached ->
                                    "No cached messages match — press Search to search the mail server."
                                mode == MailSearchMode.Server ->
                                    if (state.unreadOnly) {
                                        "No unread mail matches your search."
                                    } else {
                                        "No messages match your search."
                                    }
                                state.unreadOnly -> "No unread mail in this folder."
                                else -> "This folder is empty."
                            },
                        icon = if (mode == MailSearchMode.Cached) Icons.Outlined.Search else Icons.Outlined.Inbox,
                        actionLabel = "Refresh",
                        onAction = onRefresh,
                        modifier = Modifier.testTag("mailbox_empty"),
                    )
                }
            }
            else -> {
                items(state.messages, key = { "message_${it.uid}" }) { message ->
                    val row: @Composable () -> Unit = {
                        MessageRow(
                            message = message,
                            accountId = state.selectedAccountId,
                            selectedFolder = state.selectedFolder,
                            onOpenMessage = onOpenMessage,
                            onLongPress = rowActions?.let { actions -> { actions.onToggleRead(message) } },
                        )
                    }
                    if (rowActions == null) {
                        row()
                    } else {
                        SwipeableRow(
                            message = message,
                            actions = rowActions,
                            modifier = Modifier.animateItem(),
                            content = row,
                        )
                    }
                }
                if (state.nextOffset != null) {
                    item(key = "more") {
                        LoadMoreRow(
                            state = state,
                            onLoadMore = onLoadMore,
                            onRetryLoadMore = onRetryLoadMore,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun MailboxHeader(
    state: MailboxUiState,
    onNewMail: (accountId: Long) -> Unit,
    onRetry: () -> Unit,
    onSearchTextChange: (String) -> Unit,
    onSubmitSearch: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    text = "Mail",
                    style = MaterialTheme.typography.headlineLarge,
                )
                Text(
                    text = "Your mailboxes, read live from the server.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            state.selectedAccountId?.let { accountId ->
                FilledTonalButton(
                    onClick = { onNewMail(accountId) },
                    modifier = Modifier.testTag("mailbox_new_mail"),
                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
                ) {
                    Icon(
                        imageVector = Icons.Outlined.Edit,
                        contentDescription = null,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(modifier = Modifier.width(6.dp))
                    Text(text = "Compose")
                }
            }
        }
        OutlinedTextField(
            value = state.searchText,
            onValueChange = onSearchTextChange,
            modifier = Modifier.fillMaxWidth().testTag("mailbox_search"),
            singleLine = true,
            placeholder = { Text("Search mail") },
            leadingIcon = {
                Icon(
                    imageVector = Icons.Outlined.Search,
                    contentDescription = null,
                    modifier = Modifier.size(20.dp),
                )
            },
            trailingIcon = {
                if (state.searchText.isNotEmpty()) {
                    IconButton(
                        onClick = { onSearchTextChange("") },
                        modifier = Modifier.testTag("mailbox_search_clear"),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.Close,
                            contentDescription = "Clear search",
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
            },
            shape = MaterialTheme.shapes.large,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
            keyboardActions = KeyboardActions(onSearch = { onSubmitSearch() }),
        )
        when (state.searchMode) {
            MailSearchMode.Cached -> {
                Text(
                    text = "Cached results — press Enter to search the mail server",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.secondary,
                    modifier = Modifier.padding(horizontal = 4.dp).testTag("mailbox_search_mode"),
                )
            }
            MailSearchMode.Server -> {
                Text(
                    text = "Mail server results",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.padding(horizontal = 4.dp).testTag("mailbox_search_mode"),
                )
            }
            MailSearchMode.Browse -> Unit
        }
        // With no rows the error block below shows the message; this row is for a failed
        // refresh over rows that are still here.
        if (state.error != null && state.messages.isNotEmpty()) {
            Row(
                modifier = Modifier.fillMaxWidth().testTag("mailbox_inline_error"),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = state.error,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.weight(1f),
                )
                TextButton(onClick = onRetry) { Text("Retry") }
            }
        }
    }
}

@Composable
private fun MailboxSidebar(
    state: MailboxUiState,
    onSelectAccount: (Long) -> Unit,
    onSelectFolder: (String) -> Unit,
    onUnreadOnlyChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier.padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = "Mailboxes",
            style = MaterialTheme.typography.titleMedium,
        )
        if (state.accounts.size > 1) {
            Text(
                text = "Account",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                state.accounts.forEach { account ->
                    FilterChip(
                        selected = account.id == state.selectedAccountId,
                        onClick = { onSelectAccount(account.id) },
                        label = { Text(account.label.ifBlank { account.address }, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                        modifier = Modifier.testTag("mailbox_account_${account.id}"),
                    )
                }
            }
        } else if (state.accounts.size == 1) {
            val account = state.accounts.first()
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.Mail,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(16.dp),
                )
                Text(
                    text = "${account.label.ifBlank { account.address }} · ${account.address}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.testTag("mailbox_account_label"),
                )
            }
        }
        if (state.folders.isNotEmpty()) {
            Text(
                text = "Folders",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                state.folders.forEach { folder ->
                    val selected = folder.name == state.selectedFolder
                    Surface(
                        onClick = { onSelectFolder(folder.name) },
                        modifier = Modifier.fillMaxWidth().testTag("mailbox_folder_${folder.name}"),
                        shape = MaterialTheme.shapes.small,
                        color = if (selected) MaterialTheme.colorScheme.primaryContainer else Color.Transparent,
                        contentColor =
                            if (selected) {
                                MaterialTheme.colorScheme.onPrimaryContainer
                            } else {
                                MaterialTheme.colorScheme.onSurface
                            },
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Icon(
                                imageVector = folderIcon(folder),
                                contentDescription = null,
                                modifier = Modifier.size(18.dp),
                            )
                            Text(
                                text = folder.display.ifBlank { folder.name },
                                style = MaterialTheme.typography.bodyMedium,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }
            }
        }
        FilterChip(
            selected = state.unreadOnly,
            onClick = { onUnreadOnlyChange(!state.unreadOnly) },
            label = { Text("Unread only") },
            leadingIcon = {
                Icon(
                    imageVector = Icons.Outlined.MarkEmailUnread,
                    contentDescription = null,
                    modifier = Modifier.size(16.dp),
                )
            },
            modifier = Modifier.testTag("mailbox_unread_only"),
        )
    }
}

@Composable
private fun Pickers(
    state: MailboxUiState,
    onSelectAccount: (Long) -> Unit,
    onSelectFolder: (String) -> Unit,
    onUnreadOnlyChange: (Boolean) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // 04 §4.2: an account picker only when the person has more than one imap account.
        if (state.accounts.size > 1) {
            Row(
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = "Account",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                state.accounts.forEach { account ->
                    FilterChip(
                        selected = account.id == state.selectedAccountId,
                        onClick = { onSelectAccount(account.id) },
                        label = { Text(account.label.ifBlank { account.address }) },
                        modifier = Modifier.testTag("mailbox_account_${account.id}"),
                    )
                }
            }
        } else if (state.accounts.size == 1) {
            val account = state.accounts.first()
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.Mail,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(16.dp),
                )
                Text(
                    text = "${account.label.ifBlank { account.address }} · ${account.address}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.testTag("mailbox_account_label"),
                )
            }
        }
        if (state.folders.isNotEmpty()) {
            Row(
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                state.folders.forEach { folder ->
                    val selected = folder.name == state.selectedFolder
                    Surface(
                        onClick = { onSelectFolder(folder.name) },
                        modifier = Modifier.testTag("mailbox_folder_${folder.name}"),
                        shape = CircleShape,
                        color = if (selected) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surface,
                        contentColor =
                            if (selected) {
                                MaterialTheme.colorScheme.onPrimaryContainer
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant
                            },
                        border =
                            BorderStroke(
                                1.dp,
                                if (selected) {
                                    MaterialTheme.colorScheme.primary.copy(alpha = 0.35f)
                                } else {
                                    LocalBiflokColors.current.line
                                },
                            ),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Icon(
                                imageVector = folderIcon(folder),
                                contentDescription = null,
                                modifier = Modifier.size(16.dp),
                            )
                            Text(
                                text = folder.display.ifBlank { folder.name },
                                style = MaterialTheme.typography.labelLarge,
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
        }
        FilterChip(
            selected = state.unreadOnly,
            onClick = { onUnreadOnlyChange(!state.unreadOnly) },
            label = { Text("Unread only") },
            leadingIcon = {
                Icon(
                    imageVector = Icons.Outlined.MarkEmailUnread,
                    contentDescription = null,
                    modifier = Modifier.size(16.dp),
                )
            },
            modifier = Modifier.testTag("mailbox_unread_only"),
        )
    }
}

private fun folderIcon(folder: MailFolderDto): ImageVector =
    when (folder.special?.lowercase()) {
        "inbox" -> Icons.Outlined.Inbox
        "sent" -> Icons.AutoMirrored.Outlined.Send
        "drafts" -> Icons.Outlined.Drafts
        "trash" -> Icons.Outlined.Delete
        "junk" -> Icons.Outlined.Report
        "archive" -> Icons.Outlined.Archive
        else -> Icons.Outlined.Folder
    }

/**
 * A row that files on a swipe, like a phone mail app: swipe right to archive (back to Inbox inside
 * Archive), swipe left to delete. The row snaps back; the list drops it once the action starts.
 */
@Composable
private fun SwipeableRow(
    message: MailMessageSummaryDto,
    actions: RowActions,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    val swipeRight = if (actions.folderKind == "archive") MailFileAction.Inbox else MailFileAction.Archive
    val state = rememberSwipeToDismissBoxState()
    LaunchedEffect(state.currentValue) {
        when (state.currentValue) {
            SwipeToDismissBoxValue.StartToEnd -> actions.onFile(message, swipeRight)
            SwipeToDismissBoxValue.EndToStart -> actions.onFile(message, MailFileAction.Delete)
            SwipeToDismissBoxValue.Settled -> return@LaunchedEffect
        }
        state.reset()
    }
    SwipeToDismissBox(
        state = state,
        modifier = modifier.testTag("mailbox_swipe_${message.uid}"),
        backgroundContent = {
            val direction = state.dismissDirection
            val (color, icon, label) =
                when (direction) {
                    SwipeToDismissBoxValue.EndToStart ->
                        Triple(MaterialTheme.colorScheme.errorContainer, Icons.Outlined.Delete, "Delete")
                    else ->
                        Triple(
                            MaterialTheme.colorScheme.primaryContainer,
                            if (swipeRight == MailFileAction.Inbox) Icons.Outlined.Inbox else Icons.Outlined.Archive,
                            if (swipeRight == MailFileAction.Inbox) "Inbox" else "Archive",
                        )
                }
            Row(
                modifier =
                    Modifier
                        .fillMaxSize()
                        .clip(MaterialTheme.shapes.medium)
                        .background(color)
                        .padding(horizontal = 20.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement =
                    if (direction == SwipeToDismissBoxValue.EndToStart) Arrangement.End else Arrangement.Start,
            ) {
                Icon(icon, contentDescription = null)
                Spacer(modifier = Modifier.width(8.dp))
                Text(label, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            }
        },
    ) {
        content()
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun MessageRow(
    message: MailMessageSummaryDto,
    accountId: Long?,
    selectedFolder: String,
    onOpenMessage: (accountId: Long, uid: Long, folder: String) -> Unit,
    onLongPress: (() -> Unit)? = null,
) {
    val triage = message.triage
    val line = LocalBiflokColors.current.line
    val open = {
        if (accountId != null) {
            onOpenMessage(accountId, message.uid, message.folder.ifBlank { selectedFolder })
        }
    }
    Surface(
        modifier =
            Modifier
                .fillMaxWidth()
                .clip(MaterialTheme.shapes.medium)
                .combinedClickable(
                    enabled = accountId != null,
                    onClickLabel = "Open",
                    onLongClickLabel = if (message.unread) "Mark read" else "Mark unread",
                    onLongClick = onLongPress,
                    onClick = open,
                ).testTag("mailbox_message_${message.uid}"),
        shape = MaterialTheme.shapes.medium,
        color =
            if (message.unread) {
                MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.55f)
            } else {
                MaterialTheme.colorScheme.surface
            },
        border =
            BorderStroke(
                1.dp,
                if (message.unread) MaterialTheme.colorScheme.primary.copy(alpha = 0.25f) else line,
            ),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 12.dp),
            verticalAlignment = Alignment.Top,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            // Apple Mail's unread accent: a honey dot beside the sender.
            Box(
                modifier =
                    Modifier
                        .padding(top = 6.dp)
                        .size(10.dp)
                        .clip(CircleShape)
                        .background(
                            if (message.unread) MaterialTheme.colorScheme.primary else Color.Transparent,
                        ).then(
                            if (message.unread) {
                                Modifier.testTag("mailbox_message_unread_${message.uid}")
                            } else {
                                Modifier
                            },
                        ),
            )
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = senderLabel(message.fromName, message.fromAddr).ifBlank { "Unknown sender" },
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = if (message.unread) FontWeight.Bold else FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    if (message.date != null) {
                        RelativeTime(timestamp = message.date)
                    }
                }
                Text(
                    text = message.subject?.ifBlank { null } ?: "(No subject)",
                    style = MaterialTheme.typography.bodyMedium,
                    // The unread marker: unread subjects stand out in bold (04 §4.2).
                    fontWeight = if (message.unread) FontWeight.Bold else FontWeight.Normal,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.fillMaxWidth().testTag("mailbox_message_subject_${message.uid}"),
                )
                if (message.hasAttachments || triage != null) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (message.hasAttachments) {
                            Icon(
                                imageVector = Icons.Outlined.AttachFile,
                                contentDescription = "Attachment",
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier =
                                    Modifier
                                        .size(16.dp)
                                        .testTag("mailbox_message_attachment_${message.uid}"),
                            )
                        }
                        if (triage != null) {
                            val decision = decisionDisplay(triage.decision)
                            StatePill(
                                label = decision.label,
                                tone = decision.tone,
                                modifier = Modifier.testTag("mailbox_message_triage_${message.uid}"),
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun LoadMoreRow(
    state: MailboxUiState,
    onLoadMore: () -> Unit,
    onRetryLoadMore: () -> Unit,
) {
    Column(
        modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        if (state.loadingMore) {
            Text(
                text = "Loading more…",
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.testTag("mailbox_loading_more"),
            )
        } else {
            TextButton(
                onClick = onLoadMore,
                modifier = Modifier.testTag("mailbox_load_more"),
            ) {
                Text("Load more")
            }
        }
        if (state.loadMoreError != null) {
            Text(
                text = state.loadMoreError,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.testTag("mailbox_load_more_error"),
            )
            TextButton(
                onClick = onRetryLoadMore,
                modifier = Modifier.testTag("mailbox_load_more_retry"),
            ) {
                Text("Try again")
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun MailboxScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailboxScreen(
            state =
                MailboxUiState(
                    loading = false,
                    accounts =
                        listOf(
                            MailAccountDto(id = 4, label = "Personal", address = "me@example.org", canSend = true),
                            MailAccountDto(id = 7, label = "Work", address = "work@example.org"),
                        ),
                    selectedAccountId = 4,
                    folders =
                        listOf(
                            MailFolderDto(name = "INBOX", display = "Inbox", special = "inbox"),
                            MailFolderDto(name = "Archive", display = "Archive", special = "archive"),
                        ),
                    selectedFolder = "INBOX",
                    messages =
                        listOf(
                            MailMessageSummaryDto(
                                uid = 101,
                                folder = "INBOX",
                                date = "2026-12-19T11:57:30Z",
                                fromName = "Ada",
                                fromAddr = "ada@example.net",
                                subject = "Lunch on Friday?",
                                unread = true,
                                triage = MailMessageTriageDto(itemId = 9001, decision = "important", important = true),
                            ),
                        ),
                    nextOffset = 3,
                ),
            onSelectAccount = {},
            onSelectFolder = {},
            onUnreadOnlyChange = {},
            onRefresh = {},
            onRetry = {},
            onLoadMore = {},
            onRetryLoadMore = {},
            onOpenMessage = { _, _, _ -> },
        )
    }
}
