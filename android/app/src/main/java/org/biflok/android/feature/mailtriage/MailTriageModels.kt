package org.biflok.android.feature.mailtriage

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject

// DTOs follow the server shapes in server/biflok/mailtriage/models.py (mail-bee-plan/05-api.md):
// - GET /admin/api/mail-triage/overview -> OverviewDto
// - GET /admin/api/mail-triage/items -> ItemsPageDto
// - GET /admin/api/mail-triage/items/{id} -> ItemDetailDto
// - GET /admin/api/mail-triage/profiles -> [ProfileDto]
// - POST /admin/api/mail-triage/profiles -> ProfileDto
// - PUT /admin/api/mail-triage/profiles/{id} -> ProfileDto (409 on a stale version)
// - POST /admin/api/mail-triage/profiles/{id}/poll -> QueuedDto
// Everything is optional with a default so a newer server shape still parses; unknown keys are
// ignored by BiflokJson.

/** The criteria a profile starts from (04 §4.8, `server/biflok/mailtriage/models.py`). */
object MailTriageCriteria {
    const val TRUSTED_SENDERS = ""

    const val IMPORTANT_RULES =
        "Personal messages written by a real person to me, including casual ones with no " +
            "deadline or action required \u2014 a personal message is important even if it " +
            "could safely wait hours or days; legitimate one-time passwords and verification " +
            "codes; account or security alerts; messages with a real deadline or expiring " +
            "opportunity; appointments, cancellations, travel changes, order confirmations, " +
            "or shipping notifications, delivery notifications which might require someone " +
            "be home; urgent work or family matters."

    const val NOT_IMPORTANT_RULES =
        "Newsletters and digests; marketing and promotions; product follow-ups, review " +
            "requests, onboarding drip campaigns and feature announcements; social " +
            "notifications; routine automated reports; ordinary receipts or confirmations " +
            "requiring no action; cold outreach; spam, phishing and scams."

    const val EXTRA_INSTRUCTIONS = ""
    const val OFFER_INTERESTS = ""
}

/**
 * Body of `POST /profiles` (`ProfileCreate`): account_id and name are required, every other
 * field is optional and the server fills its default (05 §5.1, 02 §2.1). Unset fields are
 * omitted from the body, so the server applies its own defaults.
 */
@Serializable
data class NewProfileRequest(
    @SerialName("account_id") val accountId: Long,
    val name: String,
    val folder: String? = null,
    val enabled: Boolean? = null,
    @SerialName("dry_run") val dryRun: Boolean? = null,
    @SerialName("poll_seconds") val pollSeconds: Int? = null,
    @SerialName("backfill_unread_days") val backfillUnreadDays: Int? = null,
    @SerialName("trusted_senders") val trustedSenders: String? = null,
    @SerialName("important_rules") val importantRules: String? = null,
    @SerialName("not_important_rules") val notImportantRules: String? = null,
    @SerialName("extra_instructions") val extraInstructions: String? = null,
    @SerialName("offer_interests") val offerInterests: String? = null,
    val rules: List<MailTriageRuleDto>? = null,
    @SerialName("uncertain_threshold") val uncertainThreshold: Double? = null,
    @SerialName("mark_important_read") val markImportantRead: Boolean? = null,
    @SerialName("skip_if_read") val skipIfRead: Boolean? = null,
    @SerialName("fetch_images") val fetchImages: Boolean? = null,
    @SerialName("trusted_always_important") val trustedAlwaysImportant: Boolean? = null,
    @SerialName("max_attempts") val maxAttempts: Int? = null,
    @SerialName("retry_seconds") val retrySeconds: Int? = null,
    @SerialName("max_body_chars") val maxBodyChars: Int? = null,
    @SerialName("model_role") val modelRole: String? = null,
    val channels: List<String>? = null,
    @SerialName("retention_days") val retentionDays: Int? = null,
    @SerialName("excerpt_retention_days") val excerptRetentionDays: Int? = null,
)

/**
 * Body of `PUT /profiles/{id}` (`ProfileUpdate`): every field optional — an unset field keeps
 * its stored value — plus the required [version] the client loaded (409 when it is stale).
 */
@Serializable
data class ProfileUpdateRequest(
    val version: Int,
    @SerialName("account_id") val accountId: Long? = null,
    val name: String? = null,
    val folder: String? = null,
    val enabled: Boolean? = null,
    @SerialName("dry_run") val dryRun: Boolean? = null,
    @SerialName("poll_seconds") val pollSeconds: Int? = null,
    @SerialName("backfill_unread_days") val backfillUnreadDays: Int? = null,
    @SerialName("trusted_senders") val trustedSenders: String? = null,
    @SerialName("important_rules") val importantRules: String? = null,
    @SerialName("not_important_rules") val notImportantRules: String? = null,
    @SerialName("extra_instructions") val extraInstructions: String? = null,
    @SerialName("offer_interests") val offerInterests: String? = null,
    val rules: List<MailTriageRuleDto>? = null,
    @SerialName("uncertain_threshold") val uncertainThreshold: Double? = null,
    @SerialName("mark_important_read") val markImportantRead: Boolean? = null,
    @SerialName("skip_if_read") val skipIfRead: Boolean? = null,
    @SerialName("fetch_images") val fetchImages: Boolean? = null,
    @SerialName("trusted_always_important") val trustedAlwaysImportant: Boolean? = null,
    @SerialName("max_attempts") val maxAttempts: Int? = null,
    @SerialName("retry_seconds") val retrySeconds: Int? = null,
    @SerialName("max_body_chars") val maxBodyChars: Int? = null,
    @SerialName("model_role") val modelRole: String? = null,
    val channels: List<String>? = null,
    @SerialName("retention_days") val retentionDays: Int? = null,
    @SerialName("excerpt_retention_days") val excerptRetentionDays: Int? = null,
)

@Serializable
data class ProfileAccountDto(
    val id: Long = 0,
    val label: String = "",
    val username: String? = null,
    val host: String? = null,
)

@Serializable
data class ProfileCursorDto(
    val uidvalidity: Long? = null,
    @SerialName("last_seen_uid") val lastSeenUid: Long? = null,
)

@Serializable
data class RuleMatchDto(
    @SerialName("from") val from: String? = null,
    @SerialName("from_domain") val fromDomain: String? = null,
    @SerialName("subject_regex") val subjectRegex: String? = null,
)

/** One pre-model rule of 03 §3.4: `{"match": {...}, "then": "not_important"}`. */
@Serializable
data class MailTriageRuleDto(
    val match: RuleMatchDto = RuleMatchDto(),
    val then: String = "ask_model",
)

/** `Profile` of 05 §5.1: every column the console reads plus `account`, `cursor` and `status`. */
@Serializable
data class ProfileDto(
    val id: Long = 0,
    @SerialName("person_key") val personKey: String = "",
    @SerialName("account_id") val accountId: Long? = null,
    val name: String = "",
    val folder: String = "INBOX",
    val enabled: Boolean = true,
    @SerialName("dry_run") val dryRun: Boolean = true,
    @SerialName("poll_seconds") val pollSeconds: Int? = null,
    @SerialName("backfill_unread_days") val backfillUnreadDays: Int? = null,
    @SerialName("trusted_senders") val trustedSenders: String = "",
    @SerialName("important_rules") val importantRules: String = "",
    @SerialName("not_important_rules") val notImportantRules: String = "",
    @SerialName("extra_instructions") val extraInstructions: String = "",
    @SerialName("offer_interests") val offerInterests: String = "",
    val rules: List<MailTriageRuleDto> = emptyList(),
    @SerialName("uncertain_threshold") val uncertainThreshold: Double = 0.8,
    @SerialName("mark_important_read") val markImportantRead: Boolean = true,
    @SerialName("skip_if_read") val skipIfRead: Boolean = true,
    @SerialName("fetch_images") val fetchImages: Boolean = false,
    @SerialName("trusted_always_important") val trustedAlwaysImportant: Boolean = false,
    @SerialName("max_attempts") val maxAttempts: Int? = null,
    @SerialName("retry_seconds") val retrySeconds: Int? = null,
    @SerialName("max_body_chars") val maxBodyChars: Int? = null,
    @SerialName("model_role") val modelRole: String = "primary",
    val channels: List<String> = emptyList(),
    @SerialName("retention_days") val retentionDays: Int? = null,
    @SerialName("excerpt_retention_days") val excerptRetentionDays: Int? = null,
    @SerialName("last_poll_at") val lastPollAt: String? = null,
    @SerialName("next_poll_at") val nextPollAt: String? = null,
    @SerialName("last_error") val lastError: String? = null,
    @SerialName("error_since") val errorSince: String? = null,
    @SerialName("outage_alerted") val outageAlerted: Boolean = false,
    val version: Int = 1,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("created_by") val createdBy: String? = null,
    val cursor: ProfileCursorDto? = null,
    val account: ProfileAccountDto? = null,
    /** error | paused | dry_run | active */
    val status: String = "",
)

/** One row of the items list (05 §5.1) with the server-computed `decision`. */
@Serializable
data class ItemSummaryDto(
    val id: Long = 0,
    /** The message's number in its mailbox folder; null from an older server. */
    val uid: Long? = null,
    @SerialName("profile_id") val profileId: Long = 0,
    @SerialName("received_at") val receivedAt: String? = null,
    @SerialName("sent_at") val sentAt: String? = null,
    @SerialName("from_name") val fromName: String? = null,
    @SerialName("from_addr") val fromAddr: String? = null,
    val subject: String? = null,
    val state: String = "",
    val decision: String = "",
    val important: Boolean? = null,
    val upgraded: Boolean = false,
    val confidence: Double? = null,
    val category: String? = null,
    val action: String? = null,
    @SerialName("decided_by") val decidedBy: String? = null,
    @SerialName("model_name") val modelName: String? = null,
    val corrected: Boolean = false,
    @SerialName("user_verdict") val userVerdict: String? = null,
)

@Serializable
data class ItemsPageDto(
    val items: List<ItemSummaryDto> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)

@Serializable
data class DecisionDto(
    val id: Long = 0,
    @SerialName("item_id") val itemId: Long = 0,
    val at: String? = null,
    /** initial | rerun */
    val kind: String = "initial",
    val applied: Boolean = false,
    val important: Boolean? = null,
    val confidence: Double? = null,
    val category: String? = null,
    val reason: String? = null,
    val notification: String? = null,
    val suspicious: Boolean = false,
    val upgraded: Boolean = false,
    @SerialName("decided_by") val decidedBy: String? = null,
    @SerialName("model_name") val modelName: String? = null,
)

@Serializable
data class ItemEventDto(
    val id: Long = 0,
    val at: String? = null,
    val kind: String = "",
    val detail: JsonObject = JsonObject(emptyMap()),
)

/** `ItemDetail` of 05 §5.1: a summary plus what the item page shows. */
@Serializable
data class ItemDetailDto(
    val id: Long = 0,
    @SerialName("profile_id") val profileId: Long = 0,
    @SerialName("received_at") val receivedAt: String? = null,
    @SerialName("sent_at") val sentAt: String? = null,
    @SerialName("from_name") val fromName: String? = null,
    @SerialName("from_addr") val fromAddr: String? = null,
    val subject: String? = null,
    val state: String = "",
    val decision: String = "",
    val important: Boolean? = null,
    val upgraded: Boolean = false,
    val confidence: Double? = null,
    val category: String? = null,
    val action: String? = null,
    @SerialName("decided_by") val decidedBy: String? = null,
    @SerialName("model_name") val modelName: String? = null,
    val corrected: Boolean = false,
    @SerialName("user_verdict") val userVerdict: String? = null,
    @SerialName("reply_to") val replyTo: String? = null,
    @SerialName("to_addr") val toAddr: String? = null,
    @SerialName("message_id") val messageId: String? = null,
    @SerialName("has_attachments") val hasAttachments: Boolean = false,
    @SerialName("body_source") val bodySource: String? = null,
    @SerialName("body_excerpt") val bodyExcerpt: String? = null,
    @SerialName("link_hosts") val linkHosts: List<String> = emptyList(),
    val images: JsonObject = JsonObject(emptyMap()),
    val suspicious: Boolean = false,
    val reason: String? = null,
    val notification: String? = null,
    @SerialName("model_important") val modelImportant: Boolean? = null,
    @SerialName("model_role") val modelRole: String? = null,
    @SerialName("notify_detail") val notifyDetail: JsonObject = JsonObject(emptyMap()),
    @SerialName("job_id") val jobId: Long? = null,
    @SerialName("skip_reason") val skipReason: String? = null,
    val attempts: Int = 0,
    @SerialName("retry_phase") val retryPhase: String? = null,
    @SerialName("last_error") val lastError: String? = null,
    @SerialName("latency_ms") val latencyMs: Long? = null,
    @SerialName("user_note") val userNote: String? = null,
    @SerialName("corrected_at") val correctedAt: String? = null,
    val decisions: List<DecisionDto> = emptyList(),
    val events: List<ItemEventDto> = emptyList(),
)

/** Body of `POST /items/{id}/correct`. */
@Serializable
data class CorrectRequest(
    /** important | not_important */
    val verdict: String,
    val note: String? = null,
    @SerialName("mark_unread") val markUnread: Boolean? = null,
)

@Serializable
data class OverviewProfileDto(
    val id: Long = 0,
    val name: String = "",
    /** error | paused | dry_run | active */
    val status: String = "",
    val mailbox: String = "",
    @SerialName("last_poll_at") val lastPollAt: String? = null,
    @SerialName("next_poll_at") val nextPollAt: String? = null,
    @SerialName("last_error") val lastError: String? = null,
    @SerialName("dry_run") val dryRun: Boolean = true,
)

@Serializable
data class OverviewTotalsDto(
    val handled: Int = 0,
    val important: Int = 0,
    @SerialName("not_important") val notImportant: Int = 0,
    val upgraded: Int = 0,
    val deferred: Int = 0,
    val skipped: Int = 0,
    @SerialName("alert_failed") val alertFailed: Int = 0,
    val corrections: Int = 0,
    @SerialName("agreement_rate") val agreementRate: Double? = null,
    @SerialName("median_latency_ms") val medianLatencyMs: Long? = null,
)

@Serializable
data class CategoryBucketDto(
    val category: String = "",
    val important: Int = 0,
    @SerialName("not_important") val notImportant: Int = 0,
)

@Serializable
data class TimelineBucketDto(
    /** An hour for 24h, a day otherwise. */
    val bucket: String = "",
    val important: Int = 0,
    @SerialName("not_important") val notImportant: Int = 0,
)

@Serializable
data class SenderCountDto(
    @SerialName("from_addr") val fromAddr: String = "",
    val count: Int = 0,
    val important: Int = 0,
)

@Serializable
data class OverviewDto(
    /** 24h | 7d | 30d */
    val range: String = "7d",
    val profiles: List<OverviewProfileDto> = emptyList(),
    val totals: OverviewTotalsDto = OverviewTotalsDto(),
    @SerialName("by_category") val byCategory: List<CategoryBucketDto> = emptyList(),
    val timeline: List<TimelineBucketDto> = emptyList(),
    @SerialName("top_senders") val topSenders: List<SenderCountDto> = emptyList(),
    val attention: List<ItemSummaryDto> = emptyList(),
)

/** `POST /profiles/{id}/poll` answers `202 {"queued": true}`. */
@Serializable
data class QueuedDto(
    val queued: Boolean? = null,
)

// Mail client DTOs for the routes under `/admin/api/mail` (mail-client-plan/02 §2.3, D11). The
// server router lands with MC-12…MC-15, so these shapes follow 02 §2.3 as written and may need
// adjustment when it does — MC-21 flags the send/ask-postmaster answers in particular. Like the
// triage DTOs above, fields are optional with defaults so a newer server shape still parses, and
// BiflokJson ignores unknown keys.

/** `GET /mail/accounts` row (02 §2.3 `MailAccountSummary`): one of the caller's imap accounts. */
@Serializable
data class MailAccountDto(
    val id: Long = 0,
    val label: String = "",
    val address: String = "",
    @SerialName("can_send") val canSend: Boolean = false,
    @SerialName("sent_folder") val sentFolder: String? = null,
)

/**
 * `GET /mail/accounts/{id}/folders` row (02 §2.3 `FolderEntry`); [special] is
 * inbox|sent|drafts|trash|junk|archive, or null for an ordinary folder.
 */
@Serializable
data class MailFolderDto(
    val name: String = "",
    val display: String = "",
    val special: String? = null,
)

/** The Postmaster decision on a triaged message (02 §2.3 `triage`); null when it was not triaged. */
@Serializable
data class MailMessageTriageDto(
    @SerialName("item_id") val itemId: Long = 0,
    val decision: String = "",
    val important: Boolean? = null,
)

/** One row of `GET /mail/accounts/{id}/messages` (02 §2.3 `MessageSummary`), newest first. */
@Serializable
data class MailMessageSummaryDto(
    val uid: Long = 0,
    val folder: String = "",
    val date: String? = null,
    @SerialName("from_name") val fromName: String? = null,
    @SerialName("from_addr") val fromAddr: String? = null,
    val to: String? = null,
    val subject: String? = null,
    val unread: Boolean = false,
    @SerialName("has_attachments") val hasAttachments: Boolean = false,
    val triage: MailMessageTriageDto? = null,
)

/** `GET /mail/accounts/{id}/messages` answer; [nextOffset] pages further and is null at the end. */
@Serializable
data class MailMessagesPageDto(
    val messages: List<MailMessageSummaryDto> = emptyList(),
    @SerialName("next_offset") val nextOffset: Int? = null,
)

/** One attachment listed on a message (02 §2.3); its bytes come from the attachments route. */
@Serializable
data class MailAttachmentDto(
    val index: Int = 0,
    val filename: String? = null,
    val size: Long = 0,
    @SerialName("content_type") val contentType: String? = null,
)

/** `GET /mail/accounts/{id}/messages/{uid}` (02 §2.3 `MessageDetail`); reading never marks read. */
@Serializable
data class MailMessageDetailDto(
    val uid: Long = 0,
    val folder: String = "",
    val uidvalidity: Long? = null,
    @SerialName("message_id") val messageId: String? = null,
    val date: String? = null,
    val from: String? = null,
    @SerialName("reply_to") val replyTo: String? = null,
    val to: String? = null,
    val cc: String? = null,
    val subject: String? = null,
    val text: String? = null,
    @SerialName("text_truncated") val textTruncated: Boolean = false,
    val attachments: List<MailAttachmentDto> = emptyList(),
    val unread: Boolean = false,
    val triage: MailMessageTriageDto? = null,
)

/** Body of `POST /mail/accounts/{id}/messages/{uid}/seen` (02 §2.3). */
@Serializable
data class MailSeenRequest(
    val folder: String,
    val seen: Boolean,
)

/** `POST …/seen` answer: the message's unread state after the flag store. */
@Serializable
data class MailSeenResponseDto(
    val unread: Boolean = false,
)

/**
 * `GET /mail/accounts/{id}/messages/{uid}/reply-preview` (02 §2.3 `ReplyPreview`): the
 * server-chosen recipients of a reply (D4) for the read-only form, with the quoted original.
 */
@Serializable
data class MailReplyPreviewDto(
    val to: List<String> = emptyList(),
    val cc: List<String> = emptyList(),
    val subject: String? = null,
    val quoted: String? = null,
)

/**
 * Body of `POST /mail/accounts/{id}/send` (02 §2.3 `SendRequest`). [kind] is
 * reply|reply_all|forward|new; the server enforces the per-kind rules — a reply takes no
 * [to]/[cc]/[bcc] (D4), a forward or new mail needs its recipients — and answers 422 when they
 * are broken, so this DTO stays permissive.
 */
@Serializable
data class SendMailRequest(
    val kind: String,
    val text: String,
    val folder: String? = null,
    val uid: Long? = null,
    val to: List<String>? = null,
    val cc: List<String>? = null,
    val bcc: List<String>? = null,
    val subject: String? = null,
)

/** Body of `POST /mail/accounts/{id}/messages/{uid}/ask-postmaster` (02 §2.3). */
@Serializable
data class AskPostmasterRequest(
    val folder: String,
    val instruction: String,
    @SerialName("reply_all") val replyAll: Boolean = false,
)

/** The answer of `POST …/draft-reply`: Postmaster's suggested reply text. Nothing was sent. */
@Serializable
data class DraftReplyDto(
    val text: String,
    @SerialName("model_name") val modelName: String? = null,
    @SerialName("latency_ms") val latencyMs: Long? = null,
)

/** Body of `POST …/move`: exactly one of [to] (inbox|archive|junk|trash) or [toFolder] (a server name). */
@Serializable
data class MoveMailRequest(
    val folder: String,
    val to: String? = null,
    @SerialName("to_folder") val toFolder: String? = null,
)

/** Body of `POST …/delete`: to Trash, or for good when [permanent]. */
@Serializable
data class DeleteMailRequest(
    val folder: String,
    val permanent: Boolean = false,
)

/** Where a moved message went; [movedTo] null and [deleted] true when it was deleted for good. */
@Serializable
data class MoveMailResultDto(
    @SerialName("moved_to") val movedTo: String? = null,
    val deleted: Boolean = false,
)

/**
 * `SentMail` (02 §2.1 `mail_sent`, 02 §2.3): the 201 answer of send and ask-postmaster and the
 * rows of `GET /mail/sent`. [status] is sent|failed|refused and [error] a fixed 03 §3.7 code,
 * never upstream text. [text] is the body that was sent; the server fills it on the 201 answers
 * (ask-postmaster shows it, 04 §4.3) and leaves it null on `GET /mail/sent` rows, which keep
 * only [bodyExcerpt].
 */
@Serializable
data class SentMailDto(
    val id: Long = 0,
    @SerialName("account_id") val accountId: Long? = null,
    @SerialName("item_id") val itemId: Long? = null,
    val kind: String = "",
    val origin: String = "",
    @SerialName("composed_by") val composedBy: String = "",
    val instruction: String? = null,
    @SerialName("in_reply_to") val inReplyTo: String? = null,
    @SerialName("to_addrs") val toAddrs: List<String> = emptyList(),
    @SerialName("cc_addrs") val ccAddrs: List<String> = emptyList(),
    @SerialName("bcc_addrs") val bccAddrs: List<String> = emptyList(),
    val subject: String = "",
    val text: String? = null,
    @SerialName("body_excerpt") val bodyExcerpt: String? = null,
    @SerialName("body_chars") val bodyChars: Int = 0,
    @SerialName("message_id") val messageId: String? = null,
    val status: String = "",
    val error: String? = null,
    @SerialName("saved_to_sent") val savedToSent: Boolean = false,
    @SerialName("created_by") val createdBy: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
)

/**
 * `GET`/`PUT /mail/preferences` (02 §2.3): the person's mail signature (02 §2.2
 * `mail_signature`), appended by the composer and offered in the compose form.
 */
@Serializable
data class MailPreferencesDto(
    val signature: String? = null,
)

/**
 * `GET`/`PUT /mail/cache` (server/biflok/mailsend/models.py `MailCacheSettings`): how many
 * months of mail the local cache keeps, one of 3, 6, 12 (default) or 24. The mailbox search
 * filters this cache instantly; pressing Search queries the live mail server.
 */
@Serializable
data class MailCacheSettingsDto(
    val months: Int = 12,
)
