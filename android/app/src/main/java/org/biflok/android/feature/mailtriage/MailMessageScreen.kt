package org.biflok.android.feature.mailtriage

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.provider.MediaStore
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.automirrored.outlined.DriveFileMove
import androidx.compose.material.icons.automirrored.outlined.Forward
import androidx.compose.material.icons.automirrored.outlined.InsertDriveFile
import androidx.compose.material.icons.automirrored.outlined.Reply
import androidx.compose.material.icons.automirrored.outlined.ReplyAll
import androidx.compose.material.icons.outlined.Archive
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.DeleteForever
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.outlined.MarkEmailRead
import androidx.compose.material.icons.outlined.MarkEmailUnread
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material.icons.outlined.MoveToInbox
import androidx.compose.material.icons.outlined.PictureAsPdf
import androidx.compose.material.icons.outlined.Report
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.absoluteTime
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import java.util.Locale

/**
 * The message reader (04 §4.6): a top bar with Back, Archive, Delete, read/unread and a menu
 * (Junk, Move to…), the sender, subject and Postmaster's decision, the plain text body (D8 — HTML
 * is never rendered), attachment cards, and a bottom bar with Reply / Reply all / Forward and
 * Generate reply (Postmaster drafts a reply the person checks before anything is sent). Reading
 * never marks read (02 §2.3). Mail content is untrusted data (03 §3.6): shown as text only.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MailMessageScreen(
    state: MailMessageUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onSetSeen: (Boolean) -> Unit,
    onDownloadAttachment: (Int) -> Unit,
    modifier: Modifier = Modifier,
    // These open the compose screen (reply, reply all, forward, or a reply Postmaster drafts).
    onReply: () -> Unit = {},
    onReplyAll: () -> Unit = {},
    onForward: () -> Unit = {},
    onGenerateReply: () -> Unit = {},
    onFile: (MailFileAction) -> Unit = {},
    onMoveTo: (String) -> Unit = {},
    onOpenMove: () -> Unit = {},
    onConfirmDeleteForever: () -> Unit = {},
    onCancelDeleteForever: () -> Unit = {},
    onOpenTriageItem: (Long) -> Unit = {},
    onBack: () -> Unit = {},
) {
    val message = state.message
    var menuOpen by remember { mutableStateOf(false) }
    var moveOpen by remember { mutableStateOf(false) }
    val kind = state.folderKind
    val filing = state.filing != null
    Column(modifier = modifier.fillMaxSize().testTag("mail_message_screen")) {
        Row(
            modifier = Modifier.fillMaxWidth().height(56.dp).padding(horizontal = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = onBack, modifier = Modifier.testTag("mail_message_back")) {
                Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "Back to the mailbox")
            }
            Spacer(modifier = Modifier.weight(1f))
            if (message != null) {
                if (kind != "archive") {
                    IconButton(
                        onClick = { onFile(MailFileAction.Archive) },
                        enabled = !filing,
                        modifier = Modifier.testTag("mail_message_archive"),
                    ) { Icon(Icons.Outlined.Archive, contentDescription = "Archive") }
                }
                IconButton(
                    onClick = { onFile(MailFileAction.Delete) },
                    enabled = !filing,
                    modifier = Modifier.testTag("mail_message_delete"),
                ) {
                    Icon(
                        if (kind == "trash") Icons.Outlined.DeleteForever else Icons.Outlined.Delete,
                        contentDescription = if (kind == "trash") "Delete forever" else "Delete",
                    )
                }
                val markSeen = message.unread
                IconButton(
                    onClick = { onSetSeen(markSeen) },
                    enabled = !state.seenRunning,
                    modifier = Modifier.testTag("mail_message_toggle_seen"),
                ) {
                    Icon(
                        if (markSeen) Icons.Outlined.MarkEmailRead else Icons.Outlined.MarkEmailUnread,
                        contentDescription = if (markSeen) "Mark read" else "Mark unread",
                    )
                }
                Box {
                    IconButton(onClick = { menuOpen = true }, modifier = Modifier.testTag("mail_message_more")) {
                        Icon(Icons.Outlined.MoreVert, contentDescription = "More actions")
                    }
                    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                        if (kind == "junk" || kind == "trash" || kind == "archive") {
                            DropdownMenuItem(
                                text = { Text(if (kind == "junk") "Not junk" else "Move to Inbox") },
                                leadingIcon = { Icon(Icons.Outlined.MoveToInbox, contentDescription = null) },
                                onClick = {
                                    menuOpen = false
                                    onFile(MailFileAction.Inbox)
                                },
                                enabled = !filing,
                                modifier = Modifier.testTag("mail_message_inbox"),
                            )
                        }
                        if (kind != "junk") {
                            DropdownMenuItem(
                                text = { Text("Mark as junk") },
                                leadingIcon = { Icon(Icons.Outlined.Report, contentDescription = null) },
                                onClick = {
                                    menuOpen = false
                                    onFile(MailFileAction.Junk)
                                },
                                enabled = !filing,
                                modifier = Modifier.testTag("mail_message_junk"),
                            )
                        }
                        DropdownMenuItem(
                            text = { Text("Move to…") },
                            leadingIcon = { Icon(Icons.AutoMirrored.Outlined.DriveFileMove, contentDescription = null) },
                            onClick = {
                                menuOpen = false
                                moveOpen = true
                            },
                            enabled = !filing && state.moveTargets.isNotEmpty(),
                            modifier = Modifier.testTag("mail_message_move"),
                        )
                    }
                }
            }
        }
        if (filing) {
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth().testTag("mail_message_filing"))
        }
        PullToRefreshBox(
            isRefreshing = state.refreshing,
            onRefresh = onRefresh,
            modifier = Modifier.weight(1f).fillMaxWidth(),
        ) {
            when {
                state.loading && message == null -> {
                    LoadingList(
                        modifier = Modifier.testTag("mail_message_loading"),
                        rows = 4,
                    )
                }
                state.error != null && message == null -> {
                    ErrorState(
                        message = state.error,
                        onRetry = onRetry,
                        modifier = Modifier.testTag("mail_message_error"),
                    )
                }
                message == null -> {
                    Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                        EmptyState(
                            title = "No message",
                            message = "Choose a message from the mailbox.",
                            modifier = Modifier.testTag("mail_message_empty"),
                        )
                    }
                }
                else -> MessageBody(state, message, onRetry, onDownloadAttachment, onOpenTriageItem)
            }
        }
        if (message != null) {
            Surface(
                tonalElevation = 2.dp,
                modifier = Modifier.fillMaxWidth().testTag("mail_message_actions"),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    // Recipients never come from the mail content (D4, 03 §3.6): the server chooses them.
                    IconButton(onClick = onReply, modifier = Modifier.testTag("mail_message_reply")) {
                        Icon(Icons.AutoMirrored.Outlined.Reply, contentDescription = "Reply")
                    }
                    IconButton(onClick = onReplyAll, modifier = Modifier.testTag("mail_message_reply_all")) {
                        Icon(Icons.AutoMirrored.Outlined.ReplyAll, contentDescription = "Reply all")
                    }
                    IconButton(onClick = onForward, modifier = Modifier.testTag("mail_message_forward")) {
                        Icon(Icons.AutoMirrored.Outlined.Forward, contentDescription = "Forward")
                    }
                    Spacer(modifier = Modifier.weight(1f))
                    Button(onClick = onGenerateReply, modifier = Modifier.testTag("mail_message_generate_reply")) {
                        Icon(Icons.Outlined.AutoAwesome, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(modifier = Modifier.width(6.dp))
                        Text("Generate reply")
                    }
                }
            }
        }
    }
    if (state.confirmDeleteForever) {
        AlertDialog(
            onDismissRequest = onCancelDeleteForever,
            title = { Text("Delete for good?") },
            text = { Text("This removes the message from the mail server. It cannot be undone.") },
            confirmButton = {
                TextButton(onClick = onConfirmDeleteForever, modifier = Modifier.testTag("mail_message_delete_forever")) {
                    Text("Delete forever", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(onClick = onCancelDeleteForever) { Text("Cancel") } },
            modifier = Modifier.testTag("mail_message_delete_dialog"),
        )
    }
    if (moveOpen) {
        AlertDialog(
            onDismissRequest = { moveOpen = false },
            title = { Text("Move to") },
            text = {
                if (state.foldersLoading) {
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
                LazyColumn(modifier = Modifier.testTag("mail_message_move_list")) {
                    items(state.moveTargets, key = { it.name }) { folder ->
                        TextButton(
                            onClick = {
                                moveOpen = false
                                onMoveTo(folder.name)
                            },
                            modifier = Modifier.fillMaxWidth().testTag("mail_message_move_${folder.name}"),
                        ) {
                            Text(mailFolderLabel(folder), modifier = Modifier.fillMaxWidth())
                        }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { moveOpen = false }) { Text("Cancel") } },
        )
    }
}

@Composable
private fun MessageBody(
    state: MailMessageUiState,
    message: MailMessageDetailDto,
    onRetry: () -> Unit,
    onDownloadAttachment: (Int) -> Unit,
    onOpenTriageItem: (Long) -> Unit,
) {
    val triage = message.triage
    var details by remember { mutableStateOf(false) }
    LazyColumn(
        modifier = Modifier.fillMaxSize().testTag("mail_message"),
        contentPadding = PaddingValues(horizontal = 20.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item(key = "subject") {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = message.subject?.ifBlank { null } ?: "(No subject)",
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.testTag("mail_message_subject"),
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    if (message.unread) {
                        StatePill(
                            label = "Unread",
                            tone = StatePillTone.Info,
                            modifier = Modifier.testTag("mail_message_seen_state"),
                        )
                    }
                    if (triage != null) {
                        val decision = decisionDisplay(triage.decision)
                        StatePill(
                            label = decision.label,
                            tone = decision.tone,
                            modifier = Modifier.testTag("mail_message_triage"),
                        )
                    }
                }
                if (state.error != null) {
                    // A failed refresh over a message that is still here.
                    Row(
                        modifier = Modifier.fillMaxWidth().testTag("mail_message_inline_error"),
                        verticalAlignment = Alignment.CenterVertically,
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
                InlineError(state.filingError, "mail_message_filing_error")
                InlineError(state.seenError, "mail_message_seen_error")
                if (state.seenRunning) {
                    Text(
                        text = "Saving…",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("mail_message_seen_running"),
                    )
                }
            }
        }
        item(key = "headers") {
            Column(
                modifier = Modifier.fillMaxWidth().testTag("mail_message_headers"),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth().clickable { details = !details }.testTag("mail_message_sender"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    SenderAvatar(sender = message.from)
                    Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(
                            text = message.from.orEmpty().ifBlank { "Unknown sender" },
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.testTag("mail_message_from"),
                        )
                        Text(
                            text = if (details) "Hide details" else "to ${message.to.orEmpty().ifBlank { "—" }}",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    if (message.date != null) {
                        Text(
                            text = absoluteTime(message.date),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("mail_message_date"),
                        )
                    }
                }
                AnimatedVisibility(visible = details) {
                    Column(
                        modifier = Modifier.fillMaxWidth().padding(start = 54.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        HeaderLine(label = "Reply-To", value = message.replyTo, tag = "mail_message_reply_to")
                        HeaderLine(label = "To", value = message.to, tag = "mail_message_to")
                        HeaderLine(label = "Cc", value = message.cc, tag = "mail_message_cc")
                    }
                }
                // 04 §4.2: a link to Postmaster's decision when the mail was triaged.
                if (triage != null) {
                    TextButton(
                        onClick = { onOpenTriageItem(triage.itemId) },
                        modifier = Modifier.testTag("mail_message_triage_link"),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.AutoAwesome,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                        Spacer(modifier = Modifier.width(6.dp))
                        Text("Why Postmaster decided this")
                    }
                }
                HorizontalDivider()
            }
        }
        item(key = "body") {
            Column(
                modifier = Modifier.fillMaxWidth().testTag("mail_message_body"),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                // D8: plain text only; the server's body_text conversion has already removed HTML.
                SelectionContainer {
                    Text(
                        text = message.text.orEmpty(),
                        style = MaterialTheme.typography.bodyLarge,
                        color = MaterialTheme.colorScheme.onSurface,
                        modifier = Modifier.testTag("mail_message_text"),
                    )
                }
                if (message.textTruncated) {
                    Text(
                        text = "The rest of this message was too long to show.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("mail_message_truncated"),
                    )
                }
            }
        }
        if (message.attachments.isNotEmpty()) {
            item(key = "attachments_title") {
                Text(
                    text = "Attachments",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.padding(top = 4.dp),
                )
            }
            items(message.attachments, key = { "attachment_${it.index}" }) { attachment ->
                AttachmentRow(
                    attachment = attachment,
                    downloading = state.downloadingIndex == attachment.index,
                    downloadEnabled = state.downloadingIndex == null,
                    onDownload = onDownloadAttachment,
                )
            }
        }
        if (state.downloadError != null) {
            item(key = "download_error") {
                Text(
                    text = state.downloadError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("mail_message_download_error"),
                )
            }
        }
        item(key = "end") { Spacer(modifier = Modifier.height(24.dp)) }
    }
}

@Composable
private fun InlineError(
    text: String?,
    tag: String,
) {
    if (text == null) return
    Text(
        text = text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.error,
        modifier = Modifier.testTag(tag),
    )
}

/** A folder as the Move list shows it: the standard name for a special folder, else its own. */
internal fun mailFolderLabel(folder: MailFolderDto): String =
    when (folder.special) {
        "inbox" -> "Inbox"
        "archive" -> "Archive"
        "trash" -> "Trash"
        "junk" -> "Junk"
        "sent" -> "Sent"
        "drafts" -> "Drafts"
        else -> folder.display.ifBlank { folder.name }
    }

@Composable
private fun SenderAvatar(sender: String?) {
    val initials = senderInitials(sender)
    Box(
        modifier =
            Modifier
                .size(42.dp)
                .clip(CircleShape)
                .background(MaterialTheme.colorScheme.primaryContainer),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = initials,
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.onPrimaryContainer,
        )
    }
}

/** Deterministic initials for the sender header avatar ("Ada <ada@example.net>" → "A"). */
internal fun senderInitials(sender: String?): String {
    val raw = sender?.trim().orEmpty()
    if (raw.isEmpty()) return "?"
    val display = raw.substringBefore("<").trim().ifEmpty { raw.substringAfter("@", raw) }
    val words = display.split(Regex("[\\s._-]+")).filter { it.isNotBlank() }
    val letters =
        when {
            words.size >= 2 -> "${words.first().first()}${words.last().first()}"
            words.size == 1 -> words.first().take(1)
            else -> display.take(1)
        }
    return letters.uppercase().ifBlank { "?" }
}

@Composable
private fun HeaderLine(
    label: String,
    value: String?,
    tag: String,
    strong: Boolean = false,
) {
    if (value.isNullOrBlank()) return
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(
            text = "$label:",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(
            text = value,
            style = if (strong) MaterialTheme.typography.titleSmall else MaterialTheme.typography.bodySmall,
            fontWeight = if (strong) FontWeight.SemiBold else FontWeight.Normal,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).testTag(tag),
        )
    }
}

private fun attachmentIcon(contentType: String?): ImageVector =
    when {
        contentType?.startsWith("image/") == true -> Icons.Outlined.Image
        contentType?.contains("pdf", ignoreCase = true) == true -> Icons.Outlined.PictureAsPdf
        else -> Icons.AutoMirrored.Outlined.InsertDriveFile
    }

@Composable
private fun AttachmentRow(
    attachment: MailAttachmentDto,
    downloading: Boolean,
    downloadEnabled: Boolean,
    onDownload: (Int) -> Unit,
) {
    val line = LocalBiflokColors.current.line
    Surface(
        modifier = Modifier.fillMaxWidth().testTag("mail_attachment_${attachment.index}"),
        shape = MaterialTheme.shapes.medium,
        color = MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.dp, line),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Box(
                modifier =
                    Modifier
                        .size(40.dp)
                        .clip(MaterialTheme.shapes.small)
                        .background(MaterialTheme.colorScheme.secondaryContainer),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    imageVector = attachmentIcon(attachment.contentType),
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSecondaryContainer,
                    modifier = Modifier.size(22.dp),
                )
            }
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    text = attachment.filename?.ifBlank { null } ?: "attachment-${attachment.index}",
                    style = MaterialTheme.typography.titleSmall,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.testTag("mail_attachment_name_${attachment.index}"),
                )
                Text(
                    text = "${attachmentSizeLabel(attachment.size)} · ${attachment.contentType ?: "application/octet-stream"}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (downloading) {
                    Text(
                        text = "Downloading…",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("mail_attachment_downloading_${attachment.index}"),
                    )
                }
            }
            // D8: attachments are downloaded as files, never rendered inline.
            TextButton(
                onClick = { onDownload(attachment.index) },
                enabled = downloadEnabled,
                modifier = Modifier.testTag("mail_attachment_download_${attachment.index}"),
            ) {
                Icon(
                    imageVector = Icons.Outlined.Download,
                    contentDescription = null,
                    modifier = Modifier.size(16.dp),
                )
                Spacer(modifier = Modifier.width(4.dp))
                Text("Download")
            }
        }
    }
}

/** "48213 B" → "47 KB"; one decimal only below 10 MB. */
internal fun attachmentSizeLabel(size: Long): String =
    when {
        size < 1024 -> "$size B"
        size < 1024 * 1024 -> "${size / 1024} KB"
        else -> String.format(Locale.US, "%.1f MB", size / (1024.0 * 1024.0))
    }

/**
 * An attachment's filename as a plain name, never a path (03 §3.6: mail content is untrusted) —
 * path separators and CR/LF become underscores, the name is capped at 150 characters, and a blank
 * name falls back to a neutral one.
 */
internal fun sanitizedAttachmentFilename(
    filename: String,
    index: Int,
): String =
    filename
        .replace(Regex("[/\\\\\r\n]"), "_")
        .take(150)
        .ifBlank { "attachment-$index" }

/**
 * The download action of 04 §4.6: writes the fetched bytes into the system Downloads collection
 * (where the system download manager shows them) and offers the file to a viewer or the share
 * sheet. The bytes come through the signed-in API client, so the system download manager cannot
 * fetch the URL itself.
 */
fun shareMailAttachment(
    context: Context,
    download: MailAttachmentDownload,
) {
    // The filename is mail content (03 §3.6): keep it a plain name, never a path.
    val filename = sanitizedAttachmentFilename(download.filename, download.index)
    val resolver = context.contentResolver
    val values =
        ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, filename)
            put(MediaStore.Downloads.MIME_TYPE, download.contentType ?: "application/octet-stream")
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
    val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: return
    val written =
        try {
            resolver.openOutputStream(uri)?.use { output -> output.write(download.bytes) }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            true
        } catch (e: Exception) {
            resolver.delete(uri, null, null)
            false
        }
    if (!written) return
    val view =
        Intent(Intent.ACTION_VIEW, uri)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    val chooser = Intent.createChooser(view, filename)
    if (context !is Activity) {
        chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    }
    try {
        context.startActivity(chooser)
    } catch (e: ActivityNotFoundException) {
        // No viewer for this type: the file still sits in the system Downloads.
    }
}

@Preview(showBackground = true)
@Composable
private fun MailMessageScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailMessageScreen(
            state =
                MailMessageUiState(
                    loading = false,
                    message =
                        MailMessageDetailDto(
                            uid = 101,
                            folder = "INBOX",
                            date = "2026-12-19T11:57:30Z",
                            from = "Ada <ada@example.net>",
                            to = "me@example.org",
                            subject = "Lunch on Friday?",
                            text = "Are you free for lunch on Friday? Ada",
                            attachments =
                                listOf(
                                    MailAttachmentDto(index = 1, filename = "menu.pdf", size = 48213, contentType = "application/pdf"),
                                ),
                            unread = true,
                            triage = MailMessageTriageDto(itemId = 9001, decision = "important", important = true),
                        ),
                ),
            onRefresh = {},
            onRetry = {},
            onSetSeen = {},
            onDownloadAttachment = {},
        )
    }
}
