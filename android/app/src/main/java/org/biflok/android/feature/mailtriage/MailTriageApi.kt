package org.biflok.android.feature.mailtriage

import okhttp3.ResponseBody
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Path
import retrofit2.http.Query

/**
 * Console routes under `/admin/api`: the mail triage routes (`mail-triage/…`,
 * server/biflok/mailtriage/api.py) and the mail client routes (`mail/…`, mail-client-plan/02 §2.3,
 * D11; the read routes follow server/biflok/mailsend/api.py, the send and sent routes follow 02
 * as written until MC-13…MC-15 land).
 */
interface MailTriageApi {
    @POST("mail-triage/profiles")
    suspend fun createProfile(
        @Body body: NewProfileRequest,
    ): ProfileDto

    @GET("mail-triage/profiles")
    suspend fun listProfiles(
        @Query("person") person: String? = null,
    ): List<ProfileDto>

    @GET("mail-triage/profiles/{id}")
    suspend fun getProfile(
        @Path("id") id: Long,
    ): ProfileDto

    /** Full settings save; the body's [ProfileUpdateRequest.version] must match or the server answers 409. */
    @PUT("mail-triage/profiles/{id}")
    suspend fun updateProfile(
        @Path("id") id: Long,
        @Body body: ProfileUpdateRequest,
    ): ProfileDto

    @GET("mail-triage/overview")
    suspend fun overview(
        @Query("profile") profile: Long? = null,
        @Query("person") person: String? = null,
        @Query("range") range: String = DEFAULT_RANGE,
    ): OverviewDto

    /** Keyset page, newest first; pass [nextCursor] from the previous [ItemsPageDto]. */
    @GET("mail-triage/items")
    suspend fun items(
        @Query("profile") profile: Long? = null,
        @Query("person") person: String? = null,
        @Query("decision") decision: String? = null,
        @Query("category") category: String? = null,
        @Query("action") action: String? = null,
        @Query("state") state: String? = null,
        @Query("corrected") corrected: Boolean? = null,
        @Query("q") query: String? = null,
        @Query("since") since: String? = null,
        @Query("until") until: String? = null,
        @Query("cursor") cursor: String? = null,
        @Query("limit") limit: Int = DEFAULT_LIMIT,
    ): ItemsPageDto

    @GET("mail-triage/items/{id}")
    suspend fun item(
        @Path("id") id: Long,
    ): ItemDetailDto

    @POST("mail-triage/items/{id}/correct")
    suspend fun correct(
        @Path("id") id: Long,
        @Body body: CorrectRequest,
    ): ItemDetailDto

    @POST("mail-triage/items/{id}/rerun")
    suspend fun rerun(
        @Path("id") id: Long,
    ): DecisionDto

    @POST("mail-triage/items/{id}/decisions/{decisionId}/apply")
    suspend fun applyDecision(
        @Path("id") id: Long,
        @Path("decisionId") decisionId: Long,
    ): ItemDetailDto

    @POST("mail-triage/items/{id}/retry")
    suspend fun retry(
        @Path("id") id: Long,
    ): ItemDetailDto

    @POST("mail-triage/items/{id}/mark-unread")
    suspend fun markUnread(
        @Path("id") id: Long,
    ): ItemDetailDto

    @POST("mail-triage/profiles/{id}/poll")
    suspend fun pollProfile(
        @Path("id") id: Long,
    ): QueuedDto

    // Mail client routes under `/admin/api/mail` (mail-client-plan/02 §2.3). Every account must
    // belong to the caller's person, else the server answers 404 (D9).

    @GET("mail/accounts")
    suspend fun mailAccounts(): List<MailAccountDto>

    @GET("mail/accounts/{id}/folders")
    suspend fun mailFolders(
        @Path("id") id: Long,
    ): List<MailFolderDto>

    /** Keyset page, newest first; pass [MailMessagesPageDto.nextOffset] as the next [offset]. */
    @GET("mail/accounts/{id}/messages")
    suspend fun mailMessages(
        @Path("id") id: Long,
        @Query("folder") folder: String = DEFAULT_FOLDER,
        @Query("offset") offset: Int = 0,
        @Query("limit") limit: Int = DEFAULT_LIMIT,
        @Query("q") query: String? = null,
        @Query("unread") unread: Boolean? = null,
    ): MailMessagesPageDto

    /**
     * Instant local-cache search (server/biflok/mailsend/api.py `list_cached_messages`): same
     * page shape as [mailMessages] but no IMAP call. [query] matches senders, recipients,
     * subject and cached body words; the server caps it at 200 ASCII characters (422 otherwise).
     */
    @GET("mail/accounts/{id}/messages/cached")
    suspend fun mailCachedMessages(
        @Path("id") id: Long,
        @Query("folder") folder: String = DEFAULT_FOLDER,
        @Query("offset") offset: Int = 0,
        @Query("limit") limit: Int = DEFAULT_LIMIT,
        @Query("q") query: String? = null,
        @Query("unread") unread: Boolean? = null,
    ): MailMessagesPageDto

    /** Reading a message does not mark it read (PEEK, 02 §2.3). */
    @GET("mail/accounts/{id}/messages/{uid}")
    suspend fun mailMessage(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Query("folder") folder: String = DEFAULT_FOLDER,
    ): MailMessageDetailDto

    /** The attachment's bytes (Content-Disposition: attachment); 413 over 25 MB. */
    @GET("mail/accounts/{id}/messages/{uid}/attachments/{index}")
    suspend fun mailAttachment(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Path("index") index: Int,
        @Query("folder") folder: String = DEFAULT_FOLDER,
    ): ResponseBody

    @POST("mail/accounts/{id}/messages/{uid}/seen")
    suspend fun mailSeen(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Body body: MailSeenRequest,
    ): MailSeenResponseDto

    /** The server-chosen reply recipients (D4) for the read-only compose form. */
    @GET("mail/accounts/{id}/messages/{uid}/reply-preview")
    suspend fun mailReplyPreview(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Query("folder") folder: String = DEFAULT_FOLDER,
        @Query("all") all: Boolean = false,
    ): MailReplyPreviewDto

    /** 201 [SentMailDto]; 409 limit reached, 422 invalid, 503 sending disabled or no SMTP. */
    @POST("mail/accounts/{id}/send")
    suspend fun mailSend(
        @Path("id") id: Long,
        @Body body: SendMailRequest,
    ): SentMailDto

    /** 201 [SentMailDto] with the text Postmaster sent. */
    @POST("mail/accounts/{id}/messages/{uid}/ask-postmaster")
    suspend fun mailAskPostmaster(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Body body: AskPostmasterRequest,
    ): SentMailDto

    /** Postmaster's suggested reply; nothing is sent. 503 `compose_failed` when no model answers. */
    @POST("mail/accounts/{id}/messages/{uid}/draft-reply")
    suspend fun mailDraftReply(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Body body: AskPostmasterRequest,
    ): DraftReplyDto

    /** Move one message to Inbox, Archive, Junk, Trash or a named folder; 409 `no_folder` / `same_folder`. */
    @POST("mail/accounts/{id}/messages/{uid}/move")
    suspend fun mailMove(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Body body: MoveMailRequest,
    ): MoveMailResultDto

    /** To Trash, or for good with `permanent`; 409 `confirm_permanent` when only for good is possible. */
    @POST("mail/accounts/{id}/messages/{uid}/delete")
    suspend fun mailDelete(
        @Path("id") id: Long,
        @Path("uid") uid: Long,
        @Body body: DeleteMailRequest,
    ): MoveMailResultDto

    /** Newest first; pass the last row's id as [beforeId] for the next page. */
    @GET("mail/sent")
    suspend fun mailSent(
        @Query("limit") limit: Int = DEFAULT_LIMIT,
        @Query("before_id") beforeId: Long? = null,
    ): List<SentMailDto>

    @GET("mail/preferences")
    suspend fun mailPreferences(): MailPreferencesDto

    @PUT("mail/preferences")
    suspend fun updateMailPreferences(
        @Body body: MailPreferencesDto,
    ): MailPreferencesDto

    /** The caller's cache window in months (3, 6, 12 or 24; default 12). */
    @GET("mail/cache")
    suspend fun mailCache(): MailCacheSettingsDto

    /** Saves the cache window (3, 6, 12 or 24; 422 otherwise) and prunes older cached mail. */
    @PUT("mail/cache")
    suspend fun updateMailCache(
        @Body body: MailCacheSettingsDto,
    ): MailCacheSettingsDto

    companion object {
        const val DEFAULT_RANGE = "7d"
        const val DEFAULT_LIMIT = 50
        const val MAX_LIMIT = 100

        /** `GET mail/accounts/{id}/messages` takes `limit` 1…50 (mail.MAX_LIMIT); more is a 422. */
        const val MAIL_MESSAGES_MAX_LIMIT = 50
        const val DEFAULT_FOLDER = "INBOX"
        val RANGES = listOf("24h", "7d", "30d")
    }
}
