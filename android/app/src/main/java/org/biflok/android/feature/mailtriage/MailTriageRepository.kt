package org.biflok.android.feature.mailtriage

import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import retrofit2.HttpException

/**
 * Reads Mail triage profiles, items and the overview through the console routes the web app
 * uses, and the mail client routes under `/admin/api/mail` (mail-client-plan/02 §2.3). The server
 * pins a non-admin to their own person ("You can only see your own mailboxes"); this repository
 * never widens what it returns.
 */
class MailTriageRepository(
    private val apiClient: ApiClient,
) {
    private val api: MailTriageApi by lazy { apiClient.create(MailTriageApi::class.java) }

    suspend fun profiles(person: String? = null): Outcome<List<ProfileDto>> = apiClient.outcome { api.listProfiles(person) }

    suspend fun profile(id: Long): Outcome<ProfileDto> = apiClient.outcome { api.getProfile(id) }

    suspend fun createProfile(request: NewProfileRequest): Outcome<ProfileDto> = apiClient.outcome { api.createProfile(request) }

    /**
     * Saves settings; [ProfileUpdateRequest.version] is the version the form loaded. A stale
     * version comes back as [org.biflok.android.core.net.ApiError.Conflict] (409).
     */
    suspend fun updateProfile(
        id: Long,
        update: ProfileUpdateRequest,
    ): Outcome<ProfileDto> = apiClient.outcome { api.updateProfile(id, update) }

    suspend fun overview(
        range: String = MailTriageApi.DEFAULT_RANGE,
        profile: Long? = null,
        person: String? = null,
    ): Outcome<OverviewDto> = apiClient.outcome { api.overview(profile = profile, person = person, range = range) }

    suspend fun items(
        profile: Long? = null,
        person: String? = null,
        decision: String? = null,
        category: String? = null,
        action: String? = null,
        state: String? = null,
        corrected: Boolean? = null,
        query: String? = null,
        since: String? = null,
        until: String? = null,
        cursor: String? = null,
        limit: Int = MailTriageApi.DEFAULT_LIMIT,
    ): Outcome<ItemsPageDto> =
        apiClient.outcome {
            api.items(
                profile = profile,
                person = person,
                decision = decision,
                category = category,
                action = action,
                state = state,
                corrected = corrected,
                query = query,
                since = since,
                until = until,
                cursor = cursor,
                limit = limit.coerceAtMost(MailTriageApi.MAX_LIMIT),
            )
        }

    suspend fun item(id: Long): Outcome<ItemDetailDto> = apiClient.outcome { api.item(id) }

    suspend fun correct(
        id: Long,
        verdict: String,
        note: String? = null,
        markUnread: Boolean? = null,
    ): Outcome<ItemDetailDto> =
        apiClient.outcome {
            api.correct(id, CorrectRequest(verdict = verdict, note = note, markUnread = markUnread))
        }

    /** Classifies again without applying; follow with [applyDecision] to keep it. */
    suspend fun rerun(id: Long): Outcome<DecisionDto> = apiClient.outcome { api.rerun(id) }

    suspend fun applyDecision(
        id: Long,
        decisionId: Long,
    ): Outcome<ItemDetailDto> = apiClient.outcome { api.applyDecision(id, decisionId) }

    suspend fun retry(id: Long): Outcome<ItemDetailDto> = apiClient.outcome { api.retry(id) }

    suspend fun markUnread(id: Long): Outcome<ItemDetailDto> = apiClient.outcome { api.markUnread(id) }

    suspend fun pollProfile(id: Long): Outcome<QueuedDto> = apiClient.outcome { api.pollProfile(id) }

    // Mail client (mail-client-plan/02 §2.3). The server answers 404 for an account that is not
    // the caller's own (D9); nothing here widens that.

    suspend fun mailAccounts(): Outcome<List<MailAccountDto>> = apiClient.outcome { api.mailAccounts() }

    suspend fun mailFolders(accountId: Long): Outcome<List<MailFolderDto>> = apiClient.outcome { api.mailFolders(accountId) }

    suspend fun mailMessages(
        accountId: Long,
        folder: String = MailTriageApi.DEFAULT_FOLDER,
        offset: Int = 0,
        limit: Int = MailTriageApi.DEFAULT_LIMIT,
        query: String? = null,
        unread: Boolean? = null,
    ): Outcome<MailMessagesPageDto> =
        apiClient.outcome {
            api.mailMessages(
                id = accountId,
                folder = folder,
                offset = offset,
                limit = limit.coerceIn(1, MailTriageApi.MAIL_MESSAGES_MAX_LIMIT),
                query = query,
                unread = unread,
            )
        }

    /**
     * Instant cached search: `GET mail/accounts/{id}/messages/cached` (same page shape and
     * bounds as [mailMessages], no IMAP call). The VM caps `q` at 200 chars; the server rejects
     * non-ASCII or over-long text with a 422 whose text surfaces through the error helpers.
     */
    suspend fun mailCachedMessages(
        accountId: Long,
        folder: String = MailTriageApi.DEFAULT_FOLDER,
        offset: Int = 0,
        limit: Int = MailTriageApi.DEFAULT_LIMIT,
        query: String? = null,
        unread: Boolean? = null,
    ): Outcome<MailMessagesPageDto> =
        apiClient.outcome {
            api.mailCachedMessages(
                id = accountId,
                folder = folder,
                offset = offset,
                limit = limit.coerceIn(1, MailTriageApi.MAIL_MESSAGES_MAX_LIMIT),
                query = query,
                unread = unread,
            )
        }

    suspend fun mailMessage(
        accountId: Long,
        uid: Long,
        folder: String = MailTriageApi.DEFAULT_FOLDER,
    ): Outcome<MailMessageDetailDto> = mailSendOutcome { api.mailMessage(accountId, uid, folder) }

    /** The attachment's bytes, ready for the system download manager or share sheet (MC-22). */
    suspend fun mailAttachment(
        accountId: Long,
        uid: Long,
        index: Int,
        folder: String = MailTriageApi.DEFAULT_FOLDER,
    ): Outcome<ByteArray> = apiClient.outcome { api.mailAttachment(accountId, uid, index, folder).bytes() }

    suspend fun setMailSeen(
        accountId: Long,
        uid: Long,
        folder: String,
        seen: Boolean,
    ): Outcome<MailSeenResponseDto> = apiClient.outcome { api.mailSeen(accountId, uid, MailSeenRequest(folder = folder, seen = seen)) }

    suspend fun mailReplyPreview(
        accountId: Long,
        uid: Long,
        folder: String = MailTriageApi.DEFAULT_FOLDER,
        all: Boolean = false,
    ): Outcome<MailReplyPreviewDto> = mailSendOutcome { api.mailReplyPreview(accountId, uid, folder, all) }

    /**
     * Sends mail written by the person. A reply takes no recipients — the server chooses them
     * (D4) — so [SendMailRequest.to]/[cc]/[bcc] stay null for reply and reply_all.
     */
    suspend fun sendMail(
        accountId: Long,
        request: SendMailRequest,
    ): Outcome<SentMailDto> = mailSendOutcome { api.mailSend(accountId, request) }

    /** Postmaster composes and sends at once (D3); the answer carries the text it sent. */
    suspend fun askPostmaster(
        accountId: Long,
        uid: Long,
        request: AskPostmasterRequest,
    ): Outcome<SentMailDto> = mailSendOutcome { api.mailAskPostmaster(accountId, uid, request) }

    /** Postmaster writes a suggested reply; nothing is sent. */
    suspend fun draftReply(
        accountId: Long,
        uid: Long,
        request: AskPostmasterRequest,
    ): Outcome<DraftReplyDto> = mailSendOutcome { api.mailDraftReply(accountId, uid, request) }

    /** Moves one message (archive, junk, inbox, trash or a named folder). */
    suspend fun moveMail(
        accountId: Long,
        uid: Long,
        request: MoveMailRequest,
    ): Outcome<MoveMailResultDto> = mailSendOutcome { api.mailMove(accountId, uid, request) }

    /** Deletes one message: to Trash, or for good when [permanent]. */
    suspend fun deleteMail(
        accountId: Long,
        uid: Long,
        folder: String,
        permanent: Boolean,
    ): Outcome<MoveMailResultDto> = mailSendOutcome { api.mailDelete(accountId, uid, DeleteMailRequest(folder, permanent)) }

    /**
     * [ApiClient.outcome] for the mail client routes (message detail, reply preview, send,
     * ask-postmaster): an HTTP error that names a fixed 03 §3.7 code carries that code's message
     * (MC-23), and an uncoded 404 is the account's ([MailSendErrors.ACCOUNT_NOT_FOUND]) rather
     * than a message that left the mailbox; every other failure maps as [ApiClient.outcome] maps it.
     */
    private suspend fun <T> mailSendOutcome(block: suspend () -> T): Outcome<T> {
        var mapped: ApiError? = null
        val outcome =
            apiClient.outcome {
                try {
                    block()
                } catch (error: HttpException) {
                    val body = runCatching { error.response()?.errorBody()?.string() }.getOrNull()
                    mapped = MailSendErrors.apiErrorFor(error.code(), body)
                    throw error
                }
            }
        val error = mapped
        return if (outcome is Outcome.Err && error != null) Outcome.Err(error) else outcome
    }

    suspend fun sentMail(
        limit: Int = MailTriageApi.DEFAULT_LIMIT,
        beforeId: Long? = null,
    ): Outcome<List<SentMailDto>> =
        apiClient.outcome { api.mailSent(limit = limit.coerceAtMost(MailTriageApi.MAX_LIMIT), beforeId = beforeId) }

    suspend fun mailPreferences(): Outcome<MailPreferencesDto> = apiClient.outcome { api.mailPreferences() }

    suspend fun updateMailPreferences(signature: String?): Outcome<MailPreferencesDto> =
        apiClient.outcome { api.updateMailPreferences(MailPreferencesDto(signature = signature)) }

    suspend fun mailCache(): Outcome<MailCacheSettingsDto> = apiClient.outcome { api.mailCache() }

    suspend fun updateMailCache(months: Int): Outcome<MailCacheSettingsDto> =
        apiClient.outcome { api.updateMailCache(MailCacheSettingsDto(months = months)) }
}
