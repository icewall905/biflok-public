package org.biflok.android.feature.mailtriage

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome

/** How the mailbox search field is routed (04 §4.6, cached mailbox search). */
enum class MailSearchMode {
    /** Empty search: browse the live folder without `q` (the original mailbox behaviour). */
    Browse,

    /** Non-empty text while typing: filter the local cache instantly (`/messages/cached`). */
    Cached,

    /** Enter / IME Search pressed: query the live mail server (`/messages` with `q`). */
    Server,
}

/**
 * The search mode for a search field [q] and the [submittedQuery] last sent to the live server:
 * blank is Browse; a submitted query equal to the trimmed text is Server; anything else is the
 * instant Cached filter.
 */
fun mailboxSearchMode(
    q: String,
    submittedQuery: String?,
): MailSearchMode {
    val trimmed = q.trim()
    return when {
        trimmed.isEmpty() -> MailSearchMode.Browse
        submittedQuery?.trim() == trimmed -> MailSearchMode.Server
        else -> MailSearchMode.Cached
    }
}

/** Pure [mailboxSearchMode] helper under the short name the screens and tests use. */
fun searchMode(
    q: String,
    submittedQuery: String?,
): MailSearchMode = mailboxSearchMode(q, submittedQuery)

/** The debounce before a typed search filters the cache, and the server's 200-char `q` cap. */
const val MAILBOX_SEARCH_DEBOUNCE_MS = 180L

const val MAILBOX_SEARCH_MAX_CHARS = 200

/**
 * The mailbox screen's state (04 §4.6): the account and folder pickers, the paged message list,
 * the unread filter and the search field. Browse reads on-device cache first when available and
 * then refreshes live; typed text filters the server's cache; a submitted search reads the live
 * mail server.
 */
data class MailboxUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val loadingMore: Boolean = false,
    val accounts: List<MailAccountDto> = emptyList(),
    val selectedAccountId: Long? = null,
    val folders: List<MailFolderDto> = emptyList(),
    val selectedFolder: String = MailTriageApi.DEFAULT_FOLDER,
    val messages: List<MailMessageSummaryDto> = emptyList(),
    /** The offset the next page starts at; null at the end of the list (02 §2.3 `next_offset`). */
    val nextOffset: Int? = null,
    val unreadOnly: Boolean = false,
    /** What the search field shows (capped at [MAILBOX_SEARCH_MAX_CHARS] characters). */
    val searchText: String = "",
    /** The trimmed query last submitted to the live mail server; cleared by any edit. */
    val submittedQuery: String? = null,
    val error: String? = null,
    val loadMoreError: String? = null,
    /** A message waiting for "Delete for good?" (in Trash, or a mailbox with no Trash). */
    val confirmDeleteForever: MailMessageSummaryDto? = null,
) {
    /** The trimmed text sent as `q` in Cached and Server modes. */
    val activeQuery: String get() = searchText.trim()

    val searchMode: MailSearchMode get() = mailboxSearchMode(searchText, submittedQuery)
}

/**
 * The mailbox list of 04 §4.6: accounts, then folders, then the message page of the current
 * query. A page for an older query never lands ([generation]); reading the list never marks
 * anything read — only the message screen's explicit action calls the seen route (02 §2.3).
 *
 * Search routing: typing updates [MailboxUiState.searchText] at once and, after
 * [MAILBOX_SEARCH_DEBOUNCE_MS], filters the cached route; pressing Search / Enter sets
 * [MailboxUiState.submittedQuery] and queries the live route; editing clears the marker and
 * clearing the field returns to folder browsing.
 *
 * Local cache: with a persistent [MailboxLocalCache], Browse reads the last selection and cached
 * page first, then refreshes the first page live in the background. Without a cached page it
 * tries the fast server cache once before falling back to the live route. Pull-to-refresh and
 * retry always read live.
 */
class MailboxViewModel(
    private val repository: MailTriageRepository,
    private val cache: MailboxLocalCache = NoMailboxLocalCache,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MailboxUiState())
    val uiState: StateFlow<MailboxUiState> = _uiState.asStateFlow()

    /** One-line notices for the snackbar: "Archived", "Moved to Trash", or why it failed. */
    private val _notices = MutableSharedFlow<String>(extraBufferCapacity = 4)
    val notices: SharedFlow<String> = _notices.asSharedFlow()

    private var loadJob: Job? = null
    private var loadMoreJob: Job? = null
    private var searchJob: Job? = null

    /** Bumped on every picker/filter/search change, so an answer for an older query never lands. */
    private var generation = 0

    /** The account the loaded folders belong to; null when they must be fetched again. */
    private var foldersAccountId: Long? = null

    init {
        load()
    }

    fun refresh() {
        searchJob?.cancel()
        load(force = true, keepRows = true, cacheFirst = false)
    }

    fun retry() {
        searchJob?.cancel()
        load(force = true, keepRows = true, cacheFirst = false)
    }

    /**
     * Updates the search text at once (capped at [MAILBOX_SEARCH_MAX_CHARS]). Any edit clears
     * [MailboxUiState.submittedQuery] — a live Server result becomes a Cached filter again — and
     * schedules the debounced cached query; clearing the field returns to Browse.
     */
    fun setSearchText(raw: String) {
        val next = raw.take(MAILBOX_SEARCH_MAX_CHARS)
        val current = _uiState.value
        if (next == current.searchText) return
        val previousQuery = current.activeQuery
        val previousMode = current.searchMode
        val nextQuery = next.trim()
        val nextMode = mailboxSearchMode(next, submittedQuery = null)
        val queryChanged = nextQuery != previousQuery
        val modeChanged = nextMode != previousMode
        if (!queryChanged && !modeChanged) {
            // Only trailing/leading spaces changed and the mode stayed Browse: keep the list.
            _uiState.update { it.copy(searchText = next, submittedQuery = null) }
            return
        }
        generation += 1
        val askedGeneration = generation
        loadJob?.cancel()
        loadJob = null
        loadMoreJob?.cancel()
        loadMoreJob = null
        searchJob?.cancel()
        _uiState.update {
            it.copy(
                searchText = next,
                submittedQuery = null,
                messages = emptyList(),
                nextOffset = null,
                error = null,
                loadMoreError = null,
                loading = true,
                refreshing = false,
                loadingMore = false,
            )
        }
        searchJob =
            viewModelScope.launch {
                delay(MAILBOX_SEARCH_DEBOUNCE_MS)
                if (generation != askedGeneration) return@launch
                load(force = true, keepRows = false)
            }
    }

    /** Enter / IME Search: query the live mail server for the current text. */
    fun submitSearch() {
        val state = _uiState.value
        val query = state.activeQuery
        if (query.isEmpty()) return
        if (state.submittedQuery == query && state.searchMode == MailSearchMode.Server) return
        searchJob?.cancel()
        generation += 1
        loadJob?.cancel()
        loadJob = null
        loadMoreJob?.cancel()
        loadMoreJob = null
        _uiState.update {
            it.copy(
                submittedQuery = query,
                messages = emptyList(),
                nextOffset = null,
                error = null,
                loadMoreError = null,
                loading = true,
                refreshing = false,
                loadingMore = false,
            )
        }
        load(force = true, keepRows = false)
    }

    fun selectAccount(accountId: Long) {
        if (accountId == _uiState.value.selectedAccountId) return
        generation += 1
        searchJob?.cancel()
        foldersAccountId = null
        _uiState.update {
            it.copy(
                selectedAccountId = accountId,
                folders = emptyList(),
                selectedFolder = MailTriageApi.DEFAULT_FOLDER,
                messages = emptyList(),
                nextOffset = null,
                submittedQuery = null,
                error = null,
                loadMoreError = null,
            )
        }
        load(force = true, keepRows = false)
    }

    fun selectFolder(folder: String) {
        if (folder == _uiState.value.selectedFolder) return
        generation += 1
        searchJob?.cancel()
        _uiState.update {
            it.copy(
                selectedFolder = folder,
                messages = emptyList(),
                nextOffset = null,
                submittedQuery = null,
                error = null,
                loadMoreError = null,
            )
        }
        load(force = true, keepRows = false)
    }

    fun setUnreadOnly(unreadOnly: Boolean) {
        if (unreadOnly == _uiState.value.unreadOnly) return
        generation += 1
        searchJob?.cancel()
        _uiState.update {
            it.copy(
                unreadOnly = unreadOnly,
                messages = emptyList(),
                nextOffset = null,
                error = null,
                loadMoreError = null,
            )
        }
        load(force = true, keepRows = false)
    }

    /** The next page of the current query (and current Browse/Cached/Server mode). */
    fun loadMore() {
        val state = _uiState.value
        // Never page while a newer query is loading or the list is being refreshed.
        if (state.loading || state.refreshing || state.loadingMore) return
        val accountId = state.selectedAccountId ?: return
        val offset = state.nextOffset ?: return
        val askedGeneration = generation
        val askedFolder = state.selectedFolder
        val askedUnreadOnly = state.unreadOnly
        val askedMode = state.searchMode
        val askedQuery = state.activeQuery
        _uiState.update { it.copy(loadingMore = true, loadMoreError = null) }
        loadMoreJob?.cancel()
        loadMoreJob =
            viewModelScope.launch {
                val unread = askedUnreadOnly.takeIf { it }
                val result =
                    when (askedMode) {
                        MailSearchMode.Browse ->
                            repository.mailMessages(
                                accountId = accountId,
                                folder = askedFolder,
                                offset = offset,
                                unread = unread,
                            )
                        MailSearchMode.Cached ->
                            repository.mailCachedMessages(
                                accountId = accountId,
                                folder = askedFolder,
                                offset = offset,
                                query = askedQuery,
                                unread = unread,
                            )
                        MailSearchMode.Server ->
                            repository.mailMessages(
                                accountId = accountId,
                                folder = askedFolder,
                                offset = offset,
                                query = askedQuery,
                                unread = unread,
                            )
                    }
                when (result) {
                    is Outcome.Ok -> {
                        if (generation != askedGeneration) return@launch
                        val page = result.value
                        _uiState.update { current ->
                            if (generation != askedGeneration ||
                                !sameQuery(
                                    current,
                                    accountId,
                                    askedFolder,
                                    askedUnreadOnly,
                                    askedMode,
                                    askedQuery,
                                )
                            ) {
                                current
                            } else {
                                current.copy(
                                    // The server pages by offset; a repeated uid is never shown twice.
                                    messages = (current.messages + page.messages).distinctBy { it.uid },
                                    nextOffset = page.nextOffset,
                                    loadingMore = false,
                                    loadMoreError = null,
                                )
                            }
                        }
                        if (cache.persistent &&
                            askedMode == MailSearchMode.Browse &&
                            generation == askedGeneration &&
                            sameQuery(
                                _uiState.value,
                                accountId,
                                askedFolder,
                                askedUnreadOnly,
                                askedMode,
                                askedQuery,
                            )
                        ) {
                            appendPageToCache(
                                accountId = accountId,
                                folder = askedFolder,
                                unreadOnly = askedUnreadOnly,
                                messages = page.messages,
                                nextOffset = page.nextOffset,
                                askedGeneration = askedGeneration,
                            )
                        }
                    }
                    is Outcome.Err -> {
                        if (generation != askedGeneration) return@launch
                        _uiState.update {
                            it.copy(loadingMore = false, loadMoreError = mailTriageErrorText(result.error))
                        }
                    }
                }
            }
    }

    fun retryLoadMore() {
        _uiState.update { it.copy(loadMoreError = null) }
        loadMore()
    }

    private fun sameQuery(
        state: MailboxUiState,
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        mode: MailSearchMode,
        query: String,
    ): Boolean =
        state.selectedAccountId == accountId &&
            state.selectedFolder == folder &&
            state.unreadOnly == unreadOnly &&
            state.searchMode == mode &&
            state.activeQuery == query

    private fun load(
        force: Boolean = false,
        keepRows: Boolean = false,
        cacheFirst: Boolean = true,
    ) {
        if (loadJob?.isActive == true && !force) return
        loadJob?.cancel()
        // A page for the previous query must not append rows or overwrite the offset.
        loadMoreJob?.cancel()
        loadMoreJob = null
        val asked = _uiState.value
        val askedGeneration = generation
        val keepVisible =
            if (cache.persistent && keepRows) {
                asked.messages.isNotEmpty()
            } else {
                asked.messages.isNotEmpty() || asked.accounts.isNotEmpty()
            }
        _uiState.update {
            if (keepRows && keepVisible) {
                it.copy(loading = false, refreshing = true, loadingMore = false, error = null, loadMoreError = null)
            } else {
                it.copy(loading = true, refreshing = false, loadingMore = false, error = null, loadMoreError = null)
            }
        }
        loadJob =
            viewModelScope.launch {
                if (cache.persistent && cacheFirst && asked.searchMode == MailSearchMode.Browse) {
                    loadBrowseCacheFirst(asked, askedGeneration)
                } else {
                    loadNetwork(asked, askedGeneration)
                }
            }
    }

    /**
     * Cache-first Browse load: read the last selection and Browse page, publish them at once,
     * then refresh live. Without a cached page, try the fast server cache first and only fall
     * back to the live route (with the full-screen loader) when it is empty or fails.
     */
    private suspend fun loadBrowseCacheFirst(
        asked: MailboxUiState,
        askedGeneration: Int,
    ) {
        val restoringSelection = asked.selectedAccountId == null && asked.accounts.isEmpty()
        val cachedSelection = if (restoringSelection) readSelectionFromCache() else null
        val cachedAccounts = if (asked.accounts.isEmpty()) readAccountsFromCache() else null
        if (generation != askedGeneration) return

        var accounts = asked.accounts
        var usedCachedAccounts = false
        if (accounts.isEmpty() && !cachedAccounts.isNullOrEmpty()) {
            accounts = cachedAccounts
            usedCachedAccounts = true
        }
        val restoredSelection =
            if (restoringSelection &&
                cachedSelection != null &&
                usedCachedAccounts &&
                cachedAccounts?.any { it.id == cachedSelection.accountId } == true
            ) {
                cachedSelection
            } else {
                null
            }
        var accountId =
            asked.selectedAccountId
                ?: restoredSelection?.accountId?.takeIf { id -> accounts.any { it.id == id } }
                ?: accounts.firstOrNull()?.id
        val unreadOnly = restoredSelection?.unreadOnly ?: asked.unreadOnly

        val stateFoldersValid = accountId != null && asked.folders.isNotEmpty() && foldersAccountId == accountId
        var folders = if (stateFoldersValid) asked.folders else emptyList()
        var usesCachedFolders = false
        if (accountId != null && folders.isEmpty()) {
            val cachedFolders = readFoldersFromCache(accountId)?.inboxFirst()
            if (!cachedFolders.isNullOrEmpty()) {
                folders = cachedFolders
                usesCachedFolders = true
            }
        }
        val desiredFolder = restoredSelection?.folder ?: asked.selectedFolder
        var folder = resolveFolder(desiredFolder, folders)
        var cachedPage: CachedMailboxPage? = null
        if (accountId != null) {
            cachedPage = readPageFromCache(accountId, folder, unreadOnly)
        }
        if (generation != askedGeneration) return

        if (accountId != null && usesCachedFolders) {
            foldersAccountId = accountId
        }
        if (accounts.isNotEmpty() || folders.isNotEmpty() || cachedPage != null) {
            _uiState.update { current ->
                if (generation != askedGeneration) {
                    current
                } else {
                    current.copy(
                        accounts = accounts,
                        selectedAccountId = accountId ?: current.selectedAccountId,
                        folders = folders,
                        selectedFolder = folder,
                        unreadOnly = unreadOnly,
                        messages = cachedPage?.messages ?: emptyList(),
                        nextOffset = cachedPage?.nextOffset,
                        loading = if (cachedPage != null) false else current.loading,
                        refreshing = if (cachedPage != null) true else current.refreshing,
                        loadingMore = false,
                        error = null,
                        loadMoreError = null,
                    )
                }
            }
        }
        var savedSelection: CachedMailboxSelection? = null
        if (accountId != null) {
            savedSelection = persistSelection(accountId, folder, unreadOnly, askedGeneration, savedSelection)
        }

        // Accounts missing from both state and cache: fetch them and persist.
        if (accountId == null) {
            when (val outcome = repository.mailAccounts()) {
                is Outcome.Err -> {
                    if (generation == askedGeneration) {
                        _uiState.update {
                            it.copy(loading = false, refreshing = false, error = mailTriageErrorText(outcome.error))
                        }
                    }
                    return
                }
                is Outcome.Ok -> {
                    if (generation != askedGeneration) return
                    val fetched = outcome.value
                    saveAccountsToCache(fetched, askedGeneration)
                    accounts = fetched
                    accountId =
                        asked.selectedAccountId?.takeIf { selected -> fetched.any { it.id == selected } }
                            ?: fetched.firstOrNull()?.id
                    _uiState.update { it.copy(accounts = fetched, selectedAccountId = accountId) }
                }
            }
        }
        val resolvedAccountId = accountId
        if (resolvedAccountId == null) {
            if (generation == askedGeneration) {
                _uiState.update {
                    it.copy(
                        loading = false,
                        refreshing = false,
                        folders = emptyList(),
                        messages = emptyList(),
                        nextOffset = null,
                    )
                }
            }
            return
        }

        // Folders missing from both state and cache: fetch them and persist.
        if (foldersAccountId != resolvedAccountId) {
            when (val outcome = repository.mailFolders(resolvedAccountId)) {
                is Outcome.Err -> {
                    if (generation == askedGeneration) {
                        _uiState.update {
                            it.copy(loading = false, refreshing = false, error = mailTriageErrorText(outcome.error))
                        }
                    }
                    return
                }
                is Outcome.Ok -> {
                    if (generation != askedGeneration) return
                    foldersAccountId = resolvedAccountId
                    val fetched = outcome.value.inboxFirst()
                    saveFoldersToCache(resolvedAccountId, fetched, askedGeneration)
                    folders = fetched
                    val resolvedFolder =
                        desiredFolder.takeIf { selected -> folders.any { it.name == selected } }
                            ?: folders.firstOrNull { it.special == "inbox" }?.name
                            ?: folders.firstOrNull()?.name
                            ?: MailTriageApi.DEFAULT_FOLDER
                    val folderChanged = resolvedFolder != folder
                    folder = resolvedFolder
                    _uiState.update { current ->
                        if (generation != askedGeneration) {
                            current
                        } else if (folderChanged) {
                            current.copy(
                                folders = folders,
                                selectedFolder = folder,
                                messages = emptyList(),
                                nextOffset = null,
                                loading = true,
                                refreshing = false,
                                loadingMore = false,
                                error = null,
                                loadMoreError = null,
                            )
                        } else {
                            current.copy(folders = folders, selectedFolder = folder)
                        }
                    }
                    if (folderChanged) {
                        val page = readPageFromCache(resolvedAccountId, folder, unreadOnly)
                        if (generation != askedGeneration) return
                        cachedPage = page
                        if (page != null) {
                            _uiState.update { current ->
                                if (generation != askedGeneration) {
                                    current
                                } else {
                                    current.copy(
                                        messages = page.messages,
                                        nextOffset = page.nextOffset,
                                        loading = false,
                                        refreshing = true,
                                        error = null,
                                        loadMoreError = null,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
        savedSelection =
            persistSelection(resolvedAccountId, folder, unreadOnly, askedGeneration, savedSelection)

        val unread = unreadOnly.takeIf { it }
        if (cachedPage != null) {
            val result =
                repository.mailMessages(
                    accountId = resolvedAccountId,
                    folder = folder,
                    offset = 0,
                    unread = unread,
                )
            finishBrowseFirstPage(result, resolvedAccountId, folder, unreadOnly, askedGeneration)
            return
        }

        // No local page: try the fast server cache, and only fall through to live if empty or Err.
        val cachedOutcome =
            repository.mailCachedMessages(
                accountId = resolvedAccountId,
                folder = folder,
                offset = 0,
                query = null,
                unread = unread,
            )
        if (generation != askedGeneration) return
        val serverCached = (cachedOutcome as? Outcome.Ok)?.value?.takeIf { it.messages.isNotEmpty() }
        if (serverCached != null) {
            savePageToCache(
                accountId = resolvedAccountId,
                folder = folder,
                unreadOnly = unreadOnly,
                messages = serverCached.messages,
                nextOffset = serverCached.nextOffset,
                askedGeneration = askedGeneration,
            )
            _uiState.update { current ->
                if (generation != askedGeneration) {
                    current
                } else {
                    current.copy(
                        messages = serverCached.messages,
                        nextOffset = serverCached.nextOffset,
                        loading = false,
                        refreshing = true,
                        loadingMore = false,
                        error = null,
                        loadMoreError = null,
                    )
                }
            }
            val result =
                repository.mailMessages(
                    accountId = resolvedAccountId,
                    folder = folder,
                    offset = 0,
                    unread = unread,
                )
            finishBrowseFirstPage(result, resolvedAccountId, folder, unreadOnly, askedGeneration)
            return
        }
        _uiState.update { current ->
            if (generation != askedGeneration) {
                current
            } else {
                current.copy(
                    loading = true,
                    refreshing = false,
                    loadingMore = false,
                    error = null,
                    loadMoreError = null,
                )
            }
        }
        val result =
            repository.mailMessages(
                accountId = resolvedAccountId,
                folder = folder,
                offset = 0,
                unread = unread,
            )
        finishBrowseFirstPage(result, resolvedAccountId, folder, unreadOnly, askedGeneration)
    }

    private suspend fun finishBrowseFirstPage(
        result: Outcome<MailMessagesPageDto>,
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        askedGeneration: Int,
    ) {
        when (result) {
            is Outcome.Ok -> {
                if (generation != askedGeneration) return
                val page = result.value
                _uiState.update { current ->
                    if (generation != askedGeneration ||
                        !sameQuery(current, accountId, folder, unreadOnly, MailSearchMode.Browse, "")
                    ) {
                        current
                    } else {
                        current.copy(
                            loading = false,
                            refreshing = false,
                            error = null,
                            loadMoreError = null,
                            messages = page.messages,
                            nextOffset = page.nextOffset,
                        )
                    }
                }
                if (generation == askedGeneration &&
                    sameQuery(_uiState.value, accountId, folder, unreadOnly, MailSearchMode.Browse, "")
                ) {
                    savePageToCache(
                        accountId = accountId,
                        folder = folder,
                        unreadOnly = unreadOnly,
                        messages = page.messages,
                        nextOffset = page.nextOffset,
                        askedGeneration = askedGeneration,
                    )
                }
            }
            is Outcome.Err -> {
                if (generation != askedGeneration) return
                val message = mailTriageErrorText(result.error)
                // Keeps any cached/server-cached rows; the screen shows this inline over them and
                // full-screen only when no rows are loaded at all.
                _uiState.update { current -> current.copy(loading = false, refreshing = false, error = message) }
            }
        }
    }

    private suspend fun loadNetwork(
        asked: MailboxUiState,
        askedGeneration: Int,
    ) {
        // 1. The accounts, until they have loaded once.
        var accountId = asked.selectedAccountId
        if (accountId == null || asked.accounts.isEmpty()) {
            when (val outcome = repository.mailAccounts()) {
                is Outcome.Err -> {
                    if (generation == askedGeneration) {
                        _uiState.update {
                            it.copy(loading = false, refreshing = false, error = mailTriageErrorText(outcome.error))
                        }
                    }
                    return
                }
                is Outcome.Ok -> {
                    if (generation != askedGeneration) return
                    val accounts = outcome.value
                    saveAccountsToCache(accounts, askedGeneration)
                    accountId =
                        asked.selectedAccountId?.takeIf { selected -> accounts.any { it.id == selected } }
                            ?: accounts.firstOrNull()?.id
                    _uiState.update { it.copy(accounts = accounts, selectedAccountId = accountId) }
                }
            }
        }
        if (accountId == null) {
            // No imap account: there is nothing to list.
            _uiState.update {
                it.copy(
                    loading = false,
                    refreshing = false,
                    folders = emptyList(),
                    messages = emptyList(),
                    nextOffset = null,
                )
            }
            return
        }
        val resolvedAccountId = accountId
        // 2. The folders, when they are missing or belong to another account.
        var folder = asked.selectedFolder
        if (foldersAccountId != resolvedAccountId) {
            when (val outcome = repository.mailFolders(resolvedAccountId)) {
                is Outcome.Err -> {
                    if (generation == askedGeneration) {
                        _uiState.update {
                            it.copy(loading = false, refreshing = false, error = mailTriageErrorText(outcome.error))
                        }
                    }
                    return
                }
                is Outcome.Ok -> {
                    if (generation != askedGeneration) return
                    foldersAccountId = resolvedAccountId
                    val folders = outcome.value.inboxFirst()
                    saveFoldersToCache(resolvedAccountId, folders, askedGeneration)
                    folder =
                        asked.selectedFolder.takeIf { selected -> folders.any { it.name == selected } }
                            ?: folders.firstOrNull { it.special == "inbox" }?.name
                            ?: folders.firstOrNull()?.name
                            ?: MailTriageApi.DEFAULT_FOLDER
                    _uiState.update { it.copy(folders = folders, selectedFolder = folder) }
                }
            }
        }
        saveSelectionToCache(
            CachedMailboxSelection(resolvedAccountId, folder, asked.unreadOnly),
            askedGeneration,
        )
        // 3. The first message page of the current query and search mode.
        val askedUnreadOnly = asked.unreadOnly
        val askedMode = asked.searchMode
        val askedQuery = asked.activeQuery
        val unread = askedUnreadOnly.takeIf { it }
        val result =
            when (askedMode) {
                MailSearchMode.Browse ->
                    repository.mailMessages(
                        accountId = resolvedAccountId,
                        folder = folder,
                        offset = 0,
                        unread = unread,
                    )
                MailSearchMode.Cached ->
                    repository.mailCachedMessages(
                        accountId = resolvedAccountId,
                        folder = folder,
                        offset = 0,
                        query = askedQuery,
                        unread = unread,
                    )
                MailSearchMode.Server ->
                    repository.mailMessages(
                        accountId = resolvedAccountId,
                        folder = folder,
                        offset = 0,
                        query = askedQuery,
                        unread = unread,
                    )
            }
        when (result) {
            is Outcome.Ok -> {
                if (generation != askedGeneration) return
                val page = result.value
                _uiState.update { current ->
                    if (generation != askedGeneration ||
                        !sameQuery(
                            current,
                            resolvedAccountId,
                            folder,
                            askedUnreadOnly,
                            askedMode,
                            askedQuery,
                        )
                    ) {
                        current
                    } else {
                        current.copy(
                            loading = false,
                            refreshing = false,
                            error = null,
                            loadMoreError = null,
                            messages = page.messages,
                            nextOffset = page.nextOffset,
                        )
                    }
                }
                if (askedMode == MailSearchMode.Browse &&
                    generation == askedGeneration &&
                    sameQuery(
                        _uiState.value,
                        resolvedAccountId,
                        folder,
                        askedUnreadOnly,
                        askedMode,
                        askedQuery,
                    )
                ) {
                    savePageToCache(
                        accountId = resolvedAccountId,
                        folder = folder,
                        unreadOnly = askedUnreadOnly,
                        messages = page.messages,
                        nextOffset = page.nextOffset,
                        askedGeneration = askedGeneration,
                    )
                }
            }
            is Outcome.Err -> {
                if (generation != askedGeneration) return
                val message = mailTriageErrorText(result.error)
                // The screen shows this full-page when no rows are loaded and inline
                // over the rows a failed refresh kept.
                _uiState.update { current ->
                    current.copy(loading = false, refreshing = false, error = message)
                }
            }
        }
    }

    private suspend fun readAccountsFromCache(): List<MailAccountDto>? =
        if (!cache.persistent) {
            null
        } else {
            try {
                cache.loadAccounts()
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                null
            }
        }

    private suspend fun readFoldersFromCache(accountId: Long): List<MailFolderDto>? =
        if (!cache.persistent) {
            null
        } else {
            try {
                cache.loadFolders(accountId)
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                null
            }
        }

    private suspend fun readSelectionFromCache(): CachedMailboxSelection? =
        if (!cache.persistent) {
            null
        } else {
            try {
                cache.loadSelection()
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                null
            }
        }

    private suspend fun readPageFromCache(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
    ): CachedMailboxPage? =
        if (!cache.persistent) {
            null
        } else {
            try {
                cache.loadPage(accountId, folder, unreadOnly)
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                null
            }
        }

    private suspend fun saveAccountsToCache(
        accounts: List<MailAccountDto>,
        askedGeneration: Int,
    ) {
        if (!cache.persistent || generation != askedGeneration) return
        try {
            cache.saveAccounts(accounts)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            // Cache writes are best effort.
        }
    }

    private suspend fun saveFoldersToCache(
        accountId: Long,
        folders: List<MailFolderDto>,
        askedGeneration: Int,
    ) {
        if (!cache.persistent || generation != askedGeneration) return
        try {
            cache.saveFolders(accountId, folders)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            // Cache writes are best effort.
        }
    }

    private suspend fun saveSelectionToCache(
        selection: CachedMailboxSelection,
        askedGeneration: Int,
    ) {
        if (!cache.persistent || generation != askedGeneration) return
        try {
            cache.saveSelection(selection)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            // Cache writes are best effort.
        }
    }

    private suspend fun persistSelection(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        askedGeneration: Int,
        previous: CachedMailboxSelection?,
    ): CachedMailboxSelection? {
        val selection = CachedMailboxSelection(accountId, folder, unreadOnly)
        if (selection == previous) return previous
        saveSelectionToCache(selection, askedGeneration)
        return selection
    }

    private suspend fun savePageToCache(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
        askedGeneration: Int,
    ) {
        if (!cache.persistent || generation != askedGeneration) return
        try {
            cache.savePage(accountId, folder, unreadOnly, messages, nextOffset)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            // Cache writes are best effort.
        }
    }

    private suspend fun appendPageToCache(
        accountId: Long,
        folder: String,
        unreadOnly: Boolean,
        messages: List<MailMessageSummaryDto>,
        nextOffset: Int?,
        askedGeneration: Int,
    ) {
        if (!cache.persistent || generation != askedGeneration) return
        try {
            cache.appendPage(accountId, folder, unreadOnly, messages, nextOffset)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            // Cache writes are best effort.
        }
    }

    /** The open folder's SPECIAL-USE kind, so the row actions fit it (no Archive inside Archive). */
    val selectedFolderKind: String?
        get() = _uiState.value.let { state -> state.folders.firstOrNull { it.name == state.selectedFolder }?.special }

    /**
     * Archive, junk, inbox or delete one row from the list: the row leaves at once and comes
     * back where it was if the mail server refuses. Delete inside Trash asks first.
     */
    fun file(
        message: MailMessageSummaryDto,
        action: MailFileAction,
    ) {
        val state = _uiState.value
        val accountId = state.selectedAccountId ?: return
        if (action == MailFileAction.Delete && selectedFolderKind == "trash") {
            _uiState.update { it.copy(confirmDeleteForever = message) }
            return
        }
        val index = state.messages.indexOfFirst { it.uid == message.uid && it.folder == message.folder }
        forget(message.uid, message.folder)
        viewModelScope.launch {
            val folder = message.folder.ifBlank { state.selectedFolder }
            val outcome =
                when (action) {
                    MailFileAction.Delete -> repository.deleteMail(accountId, message.uid, folder, permanent = false)
                    MailFileAction.DeleteForever -> repository.deleteMail(accountId, message.uid, folder, permanent = true)
                    else -> repository.moveMail(accountId, message.uid, MoveMailRequest(folder = folder, to = action.wire))
                }
            when (outcome) {
                is Outcome.Ok -> {
                    _notices.tryEmit(mailFiledText(outcome.value, action))
                    persistVisiblePage()
                }
                is Outcome.Err -> {
                    restore(message, index)
                    if (outcome.error.needsPermanentDelete()) {
                        _uiState.update { it.copy(confirmDeleteForever = message) }
                    } else {
                        _notices.tryEmit(mailSendErrorText(outcome.error, aboutAMessage = true))
                    }
                }
            }
        }
    }

    fun confirmDeleteForever() {
        val message = _uiState.value.confirmDeleteForever ?: return
        _uiState.update { it.copy(confirmDeleteForever = null) }
        file(message, MailFileAction.DeleteForever)
    }

    fun cancelDeleteForever() {
        _uiState.update { it.copy(confirmDeleteForever = null) }
    }

    /** A message filed from the reader: drop its row (no server call; the reader already made it). */
    fun forgetFiled(
        uid: Long,
        folder: String,
        notice: String?,
    ) {
        forget(uid, folder)
        notice?.let { _notices.tryEmit(it) }
        viewModelScope.launch { persistVisiblePage() }
    }

    /** The row's read flag after the reader or a row action changed it. */
    fun setRowUnread(
        uid: Long,
        folder: String,
        unread: Boolean,
    ) {
        _uiState.update { current ->
            current.copy(
                messages = current.messages.map { if (it.uid == uid && it.folder == folder) it.copy(unread = unread) else it },
            )
        }
    }

    /** Mark one row read or unread at once; put it back if the server refuses. */
    fun toggleRead(message: MailMessageSummaryDto) {
        val accountId = _uiState.value.selectedAccountId ?: return
        val folder = message.folder.ifBlank { _uiState.value.selectedFolder }
        setRowUnread(message.uid, message.folder, !message.unread)
        viewModelScope.launch {
            when (val outcome = repository.setMailSeen(accountId, message.uid, folder, message.unread)) {
                is Outcome.Ok -> setRowUnread(message.uid, message.folder, outcome.value.unread)
                is Outcome.Err -> {
                    setRowUnread(message.uid, message.folder, message.unread)
                    _notices.tryEmit(mailTriageErrorText(outcome.error))
                }
            }
        }
    }

    private fun forget(
        uid: Long,
        folder: String,
    ) {
        _uiState.update { current ->
            current.copy(messages = current.messages.filterNot { it.uid == uid && (folder.isBlank() || it.folder == folder) })
        }
    }

    private fun restore(
        message: MailMessageSummaryDto,
        index: Int,
    ) {
        _uiState.update { current ->
            if (current.messages.any { it.uid == message.uid && it.folder == message.folder }) {
                current
            } else {
                val list = current.messages.toMutableList()
                list.add(index.coerceIn(0, list.size), message)
                current.copy(messages = list)
            }
        }
    }

    private suspend fun persistVisiblePage() {
        val state = _uiState.value
        val accountId = state.selectedAccountId ?: return
        if (state.searchMode != MailSearchMode.Browse) return
        savePageToCache(accountId, state.selectedFolder, state.unreadOnly, state.messages, state.nextOffset, generation)
    }

    companion object {
        fun factory(
            repository: MailTriageRepository,
            cache: MailboxLocalCache = NoMailboxLocalCache,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T = MailboxViewModel(repository, cache) as T
            }
    }
}

/** Inbox first (04 §4.2), then the server's order; the sort is stable, so nothing else moves. */
private fun List<MailFolderDto>.inboxFirst(): List<MailFolderDto> = sortedBy { if (it.special == "inbox") 0 else 1 }

/**
 * Resolves a folder against the folders known so far: when none are known yet, the wanted folder
 * stands; otherwise inbox first, then the first folder, then the default.
 */
private fun resolveFolder(
    desired: String,
    folders: List<MailFolderDto>,
): String =
    if (folders.isEmpty()) {
        desired.ifBlank { MailTriageApi.DEFAULT_FOLDER }
    } else {
        desired.takeIf { selected -> folders.any { it.name == selected } }
            ?: folders.firstOrNull { it.special == "inbox" }?.name
            ?: folders.firstOrNull()?.name
            ?: MailTriageApi.DEFAULT_FOLDER
    }

/** What a row or the reader can do with one message. [wire] is the move route's `to`. */
enum class MailFileAction(
    val wire: String?,
) {
    Archive("archive"),
    Junk("junk"),
    Inbox("inbox"),
    Delete(null),
    DeleteForever(null),
}

/** The snackbar line after a move or delete. */
fun mailFiledText(
    result: MoveMailResultDto,
    action: MailFileAction?,
): String =
    when {
        result.deleted || result.movedTo == null -> "Deleted for good"
        action == MailFileAction.Archive -> "Archived"
        action == MailFileAction.Junk -> "Marked as junk"
        action == MailFileAction.Inbox -> "Moved to Inbox"
        action == MailFileAction.Delete -> "Moved to Trash"
        else -> "Moved to ${result.movedTo}"
    }
