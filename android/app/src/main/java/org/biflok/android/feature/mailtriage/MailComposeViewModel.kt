package org.biflok.android.feature.mailtriage

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.biflok.android.core.net.Outcome

/** The four kinds of 02 §2.3 `SendRequest`, with the compose screen's title for each. */
enum class MailComposeKind(
    val wire: String,
    val title: String,
) {
    Reply("reply", "Reply"),
    ReplyAll("reply_all", "Reply all"),
    Forward("forward", "Forward"),
    New("new", "New mail"),
    ;

    /** A reply's recipients come only from the server (D4); the form never takes them. */
    val isReply: Boolean get() = this == Reply || this == ReplyAll

    /** Forward and reply name an original message (02 §2.3 `uid` + `folder`). */
    val needsOriginal: Boolean get() = this != New

    companion object {
        fun fromWire(value: String): MailComposeKind = entries.firstOrNull { it.wire == value } ?: New
    }
}

/** The 02 §2.3 / 03 §3.1 limits the form checks before it sends; the server checks them again. */
object MailComposeLimits {
    const val MAX_ADDRESSES = 20
    const val MAX_TEXT_CHARS = 20_000
    const val MAX_SUBJECT_CHARS = 300
    const val MAX_INSTRUCTION_CHARS = 1_000
}

private val PLAIN_ADDRESS = Regex("""^[^\s@<>,;"()\[\]]+@[^\s@<>,;"()\[\]]+$""")

/** A comma-separated address field split into plain addresses, plus the parts that are not one. */
data class ParsedAddresses(
    val addresses: List<String>,
    val invalid: List<String>,
)

/**
 * Splits what the person typed in a To/Cc/Bcc box (04 §4.3: comma-separated) into plain
 * addresses. Each part must be one plain address (03 §3.2); `Name <addr>` forms and anything
 * with spaces are reported as invalid rather than guessed at.
 */
fun parseAddressList(raw: String): ParsedAddresses {
    val parts =
        raw
            .split(',', ';', '\n')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
    val (valid, invalid) = parts.partition { PLAIN_ADDRESS.matches(it) }
    return ParsedAddresses(addresses = valid.distinctBy { it.lowercase() }, invalid = invalid)
}

/** The compose form (04 §4.3 / §4.6) for reply, reply all, forward and new mail. */
data class MailComposeUiState(
    val kind: MailComposeKind,
    /** The reply preview is loading (reply and reply all only). */
    val loadingPreview: Boolean = false,
    val previewError: String? = null,
    /**
     * The server refused the preview with 422 `no_reply_address` (03 §3.2): the original has
     * nobody to reply to, so the form shows [noReplyAddress] and cannot send.
     */
    val replyRefused: Boolean = false,
    /** The server-chosen recipients of a reply (D4), shown read-only. */
    val replyTo: List<String> = emptyList(),
    val replyCc: List<String> = emptyList(),
    /** The quoted original, shown read-only below the text. */
    val quoted: String? = null,
    /** Typed recipients, forward and new only. */
    val to: String = "",
    val cc: String = "",
    val bcc: String = "",
    val subject: String = "",
    val text: String = "",
    val sending: Boolean = false,
    val error: String? = null,
    /** The answer of a send; once set the form is done and cannot send again. */
    val sent: SentMailDto? = null,
    /** Optional guidance for Postmaster's draft ("say yes, but not before 10"). */
    val guidance: String = "",
    /** Postmaster is writing a draft; the text box waits. */
    val drafting: Boolean = false,
    val draftError: String? = null,
    /** The text came from Postmaster: Send asks for a confirmation first. */
    val generated: Boolean = false,
    /** The "Send this reply?" confirmation is open. */
    val confirming: Boolean = false,
) {
    /** A reply can ask Postmaster for a draft once its recipients are known. */
    val canGenerate: Boolean
        get() = kind.isReply && !drafting && !sending && sent == null && !loadingPreview && previewError == null && !noReplyAddress

    /**
     * A reply with no address to reply to cannot be sent (03 §3.2 `no_reply_address`): either the
     * server refused the preview with 422 [replyRefused], or it answered 200 with an empty `to`.
     */
    val noReplyAddress: Boolean
        get() =
            kind.isReply &&
                !loadingPreview &&
                previewError == null &&
                (replyRefused || replyTo.isEmpty())

    val canSend: Boolean
        get() = !sending && !drafting && sent == null && !loadingPreview && previewError == null && !noReplyAddress
}

/**
 * The compose form of 04 §4.3 on Android (04 §4.6). Reply and reply all show the recipients of
 * `GET …/reply-preview` read-only and send **no** to/cc/bcc — the server computes them (D4,
 * 03 §3.2). Forward and new take the recipients the person typed. Nothing is sent except by
 * [send], which only the Send button calls. Errors show the 03 §3.7 messages.
 */
class MailComposeViewModel(
    private val repository: MailTriageRepository,
    private val accountId: Long,
    kind: MailComposeKind,
    private val uid: Long?,
    private val folder: String?,
    /** Opened from "Generate reply": Postmaster writes the first draft once the reply is ready. */
    private val generateOnOpen: Boolean = false,
) : ViewModel() {
    private val _uiState =
        MutableStateFlow(MailComposeUiState(kind = kind, loadingPreview = kind.isReply))
    val uiState: StateFlow<MailComposeUiState> = _uiState.asStateFlow()

    /** The person typed in the text box; the signature no longer prefills it. */
    private var textEdited = false

    /** The first draft of a "Generate reply" is written once. */
    private var autoGenerated = false

    init {
        if (kind.isReply) loadPreview()
        loadSignature()
    }

    fun retryPreview() {
        if (_uiState.value.kind.isReply) loadPreview()
    }

    fun setTo(value: String) = edit { it.copy(to = value) }

    fun setCc(value: String) = edit { it.copy(cc = value) }

    fun setBcc(value: String) = edit { it.copy(bcc = value) }

    fun setSubject(value: String) = edit { it.copy(subject = value.replace("\r", "").replace("\n", " ")) }

    fun setText(value: String) {
        textEdited = true
        edit { it.copy(text = value) }
    }

    private fun edit(change: (MailComposeUiState) -> MailComposeUiState) {
        if (_uiState.value.sent != null) return
        _uiState.update { change(it).copy(error = null) }
    }

    fun setGuidance(value: String) {
        if (value.length <= MailComposeLimits.MAX_INSTRUCTION_CHARS) _uiState.update { it.copy(guidance = value, draftError = null) }
    }

    /**
     * Postmaster writes a reply into the text box (`POST …/draft-reply`); nothing is sent. The
     * draft carries the signature, so it replaces the text; the person reads and edits it.
     */
    fun generate() {
        val state = _uiState.value
        val messageUid = uid
        val messageFolder = folder
        if (!state.canGenerate || messageUid == null || messageFolder.isNullOrBlank()) return
        _uiState.update { it.copy(drafting = true, draftError = null, error = null) }
        viewModelScope.launch {
            val request =
                AskPostmasterRequest(
                    folder = messageFolder,
                    instruction = state.guidance.trim(),
                    replyAll = state.kind == MailComposeKind.ReplyAll,
                )
            when (val outcome = repository.draftReply(accountId, messageUid, request)) {
                is Outcome.Ok -> {
                    textEdited = true
                    _uiState.update { it.copy(drafting = false, text = outcome.value.text, generated = true) }
                }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(drafting = false, draftError = mailSendErrorText(outcome.error, aboutAMessage = true))
                    }
            }
        }
    }

    /** The Send tap: a Postmaster-written text asks first; the person's own text sends at once. */
    fun requestSend() {
        val state = _uiState.value
        if (!state.canSend) return
        if (state.generated) {
            when (val built = buildRequest(state)) {
                is BuiltRequest.Invalid -> _uiState.update { it.copy(error = built.message) }
                is BuiltRequest.Ready -> _uiState.update { it.copy(confirming = true) }
            }
            return
        }
        send()
    }

    /** "Send now" in the confirmation. */
    fun confirmSend() {
        _uiState.update { it.copy(confirming = false) }
        send()
    }

    fun cancelConfirm() {
        _uiState.update { it.copy(confirming = false) }
    }

    /** Sends the form (`POST /mail/accounts/{id}/send`). Only the explicit Send tap calls this. */
    fun send() {
        val state = _uiState.value
        if (!state.canSend) return
        val request =
            when (val built = buildRequest(state)) {
                is BuiltRequest.Invalid -> {
                    _uiState.update { it.copy(error = built.message) }
                    return
                }
                is BuiltRequest.Ready -> built.request
            }
        _uiState.update { it.copy(sending = true, error = null) }
        viewModelScope.launch {
            when (val outcome = repository.sendMail(accountId, request)) {
                is Outcome.Ok -> {
                    val sent = outcome.value
                    val failure = sentMailFailureText(sent)
                    _uiState.update {
                        if (failure == null) {
                            it.copy(sending = false, sent = sent, error = null)
                        } else {
                            it.copy(sending = false, error = failure)
                        }
                    }
                }
                is Outcome.Err ->
                    _uiState.update {
                        it.copy(
                            sending = false,
                            error = mailSendErrorText(outcome.error, aboutAMessage = it.kind.needsOriginal),
                        )
                    }
            }
        }
    }

    private sealed interface BuiltRequest {
        data class Ready(
            val request: SendMailRequest,
        ) : BuiltRequest

        data class Invalid(
            val message: String,
        ) : BuiltRequest
    }

    private fun buildRequest(state: MailComposeUiState): BuiltRequest {
        val kind = state.kind
        val subject = state.subject.trim()
        val text = state.text
        if (kind.needsOriginal && (uid == null || folder.isNullOrBlank())) {
            return BuiltRequest.Invalid("This mail cannot be answered from here. Open it from the mailbox.")
        }
        if (subject.length > MailComposeLimits.MAX_SUBJECT_CHARS) {
            return BuiltRequest.Invalid("The subject is too long (at most ${MailComposeLimits.MAX_SUBJECT_CHARS} characters).")
        }
        if (text.length > MailComposeLimits.MAX_TEXT_CHARS) {
            return BuiltRequest.Invalid("The text is too long (at most ${MailComposeLimits.MAX_TEXT_CHARS} characters).")
        }
        if (kind != MailComposeKind.Forward && text.isBlank()) {
            return BuiltRequest.Invalid("Write the message first.")
        }
        if (kind.isReply) {
            // D4: the server chooses a reply's recipients; the request never carries to/cc/bcc.
            return BuiltRequest.Ready(
                SendMailRequest(
                    kind = kind.wire,
                    text = text,
                    folder = folder,
                    uid = uid,
                    subject = subject.ifBlank { null },
                ),
            )
        }
        val to = parseAddressList(state.to)
        val cc = parseAddressList(state.cc)
        val bcc = parseAddressList(state.bcc)
        val invalid = to.invalid + cc.invalid + bcc.invalid
        if (invalid.isNotEmpty()) {
            return BuiltRequest.Invalid("Not a plain address: ${invalid.joinToString(", ")}")
        }
        if (to.addresses.isEmpty()) return BuiltRequest.Invalid("Add at least one address under To.")
        val total = to.addresses.size + cc.addresses.size + bcc.addresses.size
        if (total > MailComposeLimits.MAX_ADDRESSES) {
            return BuiltRequest.Invalid("At most ${MailComposeLimits.MAX_ADDRESSES} addresses in To, Cc and Bcc together.")
        }
        if (kind == MailComposeKind.New && subject.isEmpty()) return BuiltRequest.Invalid("Add a subject.")
        return BuiltRequest.Ready(
            SendMailRequest(
                kind = kind.wire,
                text = text,
                folder = if (kind == MailComposeKind.Forward) folder else null,
                uid = if (kind == MailComposeKind.Forward) uid else null,
                to = to.addresses,
                cc = cc.addresses.ifEmpty { null },
                bcc = bcc.addresses.ifEmpty { null },
                subject = subject.ifBlank { null },
            ),
        )
    }

    private fun loadPreview() {
        val messageUid = uid
        val messageFolder = folder
        if (messageUid == null || messageFolder.isNullOrBlank()) {
            _uiState.update {
                it.copy(loadingPreview = false, previewError = "This mail cannot be answered from here. Open it from the mailbox.")
            }
            return
        }
        _uiState.update { it.copy(loadingPreview = true, previewError = null) }
        viewModelScope.launch {
            val all = _uiState.value.kind == MailComposeKind.ReplyAll
            when (val outcome = repository.mailReplyPreview(accountId, messageUid, messageFolder, all)) {
                is Outcome.Ok -> {
                    val preview = outcome.value
                    _uiState.update {
                        it.copy(
                            loadingPreview = false,
                            previewError = null,
                            replyRefused = false,
                            replyTo = preview.to,
                            replyCc = if (all) preview.cc else emptyList(),
                            quoted = preview.quoted,
                            subject = it.subject.ifEmpty { preview.subject.orEmpty() },
                        )
                    }
                    if (generateOnOpen && !autoGenerated) {
                        autoGenerated = true
                        generate()
                    }
                }
                is Outcome.Err ->
                    _uiState.update {
                        if (outcome.error.isNoReplyAddress()) {
                            it.copy(
                                loadingPreview = false,
                                previewError = null,
                                replyRefused = true,
                                replyTo = emptyList(),
                                replyCc = emptyList(),
                            )
                        } else {
                            it.copy(
                                loadingPreview = false,
                                previewError = mailSendErrorText(outcome.error, aboutAMessage = true),
                            )
                        }
                    }
            }
        }
    }

    /** Prefills the text with the signature (04 §4.3); a failure only leaves the text empty. */
    private fun loadSignature() {
        viewModelScope.launch {
            val outcome = repository.mailPreferences()
            val signature = (outcome as? Outcome.Ok)?.value?.signature?.takeIf { it.isNotBlank() } ?: return@launch
            if (textEdited) return@launch
            // The signature starts the text separated by a blank line; the person edits it freely.
            _uiState.update { if (it.text.isEmpty() && it.sent == null) it.copy(text = "\n\n$signature") else it }
        }
    }

    companion object {
        fun factory(
            repository: MailTriageRepository,
            accountId: Long,
            kind: MailComposeKind,
            uid: Long?,
            folder: String?,
            generate: Boolean = false,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T =
                    MailComposeViewModel(repository, accountId, kind, uid, folder, generate) as T
            }
    }
}
