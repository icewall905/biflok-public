package org.biflok.android.feature.mailtriage

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome

/** 03 §3.7 `original_gone`: a 404 on the reader means the mail left the mailbox. */
fun mailMessageErrorText(error: ApiError): String =
    when (error) {
        is ApiError.NotFound -> "That mail is no longer in the mailbox."
        else -> mailTriageErrorText(error)
    }

/** The message reader's state (04 §4.6): the detail, the seen action and the attachment download. */
data class MailMessageUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val message: MailMessageDetailDto? = null,
    val error: String? = null,
    val notFound: Boolean = false,
    /** Mark read/unread is in flight; one action at a time. */
    val seenRunning: Boolean = false,
    val seenError: String? = null,
    /** The attachment whose bytes are being fetched; null when none is. */
    val downloadingIndex: Int? = null,
    val downloadError: String? = null,
    /** The account's folders for Move, fetched when Move opens. */
    val folders: List<MailFolderDto> = emptyList(),
    val foldersLoading: Boolean = false,
    /** The open folder's kind as the mailbox knew it (inbox, archive, junk, trash…). */
    val folderKindHint: String? = null,
    /** The open folder's name, as the route gave it. */
    val folder: String = MailTriageApi.DEFAULT_FOLDER,
    /** A move or delete is under way; one at a time. */
    val filing: MailFileAction? = null,
    val filingError: String? = null,
    /** Waiting for "Delete for good?" (in Trash, or a mailbox with no Trash). */
    val confirmDeleteForever: Boolean = false,
) {
    /** The open folder's SPECIAL-USE kind (inbox, archive, junk, trash…), null for a plain folder. */
    val folderKind: String?
        get() =
            folders.firstOrNull { it.name == folder }?.special
                ?: folderKindHint
                ?: if (folder.equals("INBOX", ignoreCase = true)) "inbox" else null

    /** Folders a message can move to: never the open one, nor Sent or Drafts. */
    val moveTargets: List<MailFolderDto>
        get() = folders.filter { it.name != folder && it.special != "sent" && it.special != "drafts" }
}

/** A message the reader filed: the mailbox drops its row and shows [notice]. */
data class MailFiled(
    val uid: Long,
    val folder: String,
    val notice: String,
)

/** A fetched attachment, ready for the system download manager or share sheet (04 §4.6). */
class MailAttachmentDownload(
    val index: Int,
    val filename: String,
    val contentType: String?,
    val bytes: ByteArray,
)

/**
 * The message reader of 04 §4.6. Reading a message never marks it read (02 §2.3 PEEK) — the
 * detail load only ever GETs; the seen route is called solely by the explicit [setSeen] action.
 * Mail content is untrusted data (03 §3.6): it is displayed as plain text and never acted on.
 */
class MailMessageViewModel(
    private val repository: MailTriageRepository,
    private val accountId: Long,
    private val uid: Long,
    private val folder: String,
    folderKind: String? = null,
) : ViewModel() {
    private val _uiState = MutableStateFlow(MailMessageUiState(folder = folder, folderKindHint = folderKind))
    val uiState: StateFlow<MailMessageUiState> = _uiState.asStateFlow()

    /** Fetched attachments; the route collects these to fire the system download/share intent. */
    private val _downloads = MutableSharedFlow<MailAttachmentDownload>(extraBufferCapacity = 1)
    val downloads: SharedFlow<MailAttachmentDownload> = _downloads.asSharedFlow()

    /** Emitted once a move or delete landed; the route goes back to the list. */
    private val _filed = MutableSharedFlow<MailFiled>(extraBufferCapacity = 1)
    val filed: SharedFlow<MailFiled> = _filed.asSharedFlow()

    private var loadJob: Job? = null

    init {
        load()
    }

    /** The folders Move offers; fetched once, when Move first opens. */
    fun loadMoveTargets() {
        val state = _uiState.value
        if (state.folders.isNotEmpty() || state.foldersLoading) return
        _uiState.update { it.copy(foldersLoading = true) }
        viewModelScope.launch {
            val outcome = repository.mailFolders(accountId)
            _uiState.update {
                when (outcome) {
                    is Outcome.Ok -> it.copy(foldersLoading = false, folders = outcome.value)
                    is Outcome.Err -> it.copy(foldersLoading = false, filingError = mailTriageErrorText(outcome.error))
                }
            }
        }
    }

    /** Archive, junk, back to Inbox, or delete (to Trash; inside Trash it asks first). */
    fun file(action: MailFileAction) {
        val state = _uiState.value
        if (state.filing != null) return
        if (action == MailFileAction.Delete && state.folderKind == "trash") {
            _uiState.update { it.copy(confirmDeleteForever = true) }
            return
        }
        run(action, null)
    }

    /** Move to a named folder (its server name). */
    fun moveTo(target: String) {
        if (_uiState.value.filing != null) return
        run(null, target)
    }

    fun confirmDeleteForever() {
        _uiState.update { it.copy(confirmDeleteForever = false) }
        run(MailFileAction.DeleteForever, null)
    }

    fun cancelDeleteForever() {
        _uiState.update { it.copy(confirmDeleteForever = false) }
    }

    private fun run(
        action: MailFileAction?,
        target: String?,
    ) {
        _uiState.update { it.copy(filing = action ?: MailFileAction.Archive, filingError = null) }
        viewModelScope.launch {
            val outcome =
                when {
                    target != null -> repository.moveMail(accountId, uid, MoveMailRequest(folder = folder, toFolder = target))
                    action == MailFileAction.Delete -> repository.deleteMail(accountId, uid, folder, permanent = false)
                    action == MailFileAction.DeleteForever -> repository.deleteMail(accountId, uid, folder, permanent = true)
                    else -> repository.moveMail(accountId, uid, MoveMailRequest(folder = folder, to = action?.wire))
                }
            when (outcome) {
                is Outcome.Ok -> {
                    _uiState.update { it.copy(filing = null) }
                    _filed.emit(MailFiled(uid, folder, mailFiledText(outcome.value, action)))
                }
                is Outcome.Err ->
                    _uiState.update {
                        if (outcome.error.needsPermanentDelete()) {
                            it.copy(filing = null, confirmDeleteForever = true)
                        } else {
                            it.copy(filing = null, filingError = mailSendErrorText(outcome.error, aboutAMessage = true))
                        }
                    }
            }
        }
    }

    fun refresh() {
        load(force = true)
    }

    fun retry() {
        load(force = true)
    }

    /**
     * `POST …/seen` (02 §2.3): the only call that changes the read flag. [seen] true marks the
     * message read, false marks it unread; the answer's `unread` updates the shown state.
     */
    fun setSeen(seen: Boolean) {
        if (_uiState.value.message == null || _uiState.value.seenRunning) return
        _uiState.update { it.copy(seenRunning = true, seenError = null) }
        viewModelScope.launch {
            when (val outcome = repository.setMailSeen(accountId, uid, folder, seen)) {
                is Outcome.Ok ->
                    _uiState.update { current ->
                        current.copy(
                            seenRunning = false,
                            seenError = null,
                            message = current.message?.copy(unread = outcome.value.unread),
                        )
                    }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(seenRunning = false, seenError = mailTriageErrorText(outcome.error))
                    }
            }
        }
    }

    /** Fetches one attachment's bytes and emits them for the download manager / share sheet. */
    fun downloadAttachment(index: Int) {
        val message = _uiState.value.message ?: return
        if (_uiState.value.downloadingIndex != null) return
        val attachment = message.attachments.firstOrNull { it.index == index } ?: return
        _uiState.update { it.copy(downloadingIndex = index, downloadError = null) }
        viewModelScope.launch {
            when (val outcome = repository.mailAttachment(accountId, uid, index, folder)) {
                is Outcome.Ok -> {
                    _downloads.emit(
                        MailAttachmentDownload(
                            index = index,
                            filename = attachment.filename?.ifBlank { null } ?: "attachment-$index",
                            contentType = attachment.contentType,
                            bytes = outcome.value,
                        ),
                    )
                    _uiState.update { it.copy(downloadingIndex = null, downloadError = null) }
                }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(downloadingIndex = null, downloadError = mailTriageErrorText(outcome.error))
                    }
            }
        }
    }

    private fun load(force: Boolean = false) {
        if (loadJob?.isActive == true && !force) return
        loadJob?.cancel()
        val current = _uiState.value
        if (current.message != null) {
            _uiState.update { it.copy(refreshing = true, error = null, notFound = false) }
        } else {
            _uiState.update { it.copy(loading = true, refreshing = false, error = null, notFound = false) }
        }
        loadJob =
            viewModelScope.launch {
                when (val outcome = repository.mailMessage(accountId, uid, folder)) {
                    is Outcome.Ok ->
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                message = outcome.value,
                                error = null,
                                notFound = false,
                            )
                        }
                    is Outcome.Err -> {
                        val error = outcome.error
                        _uiState.update {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                error = mailMessageErrorText(error),
                                notFound = error is ApiError.NotFound,
                                message = null,
                            )
                        }
                    }
                }
            }
    }

    companion object {
        fun factory(
            repository: MailTriageRepository,
            accountId: Long,
            uid: Long,
            folder: String,
            folderKind: String? = null,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    MailMessageViewModel(
                        repository,
                        accountId,
                        uid,
                        folder,
                        folderKind,
                    ) as T
            }
    }
}
