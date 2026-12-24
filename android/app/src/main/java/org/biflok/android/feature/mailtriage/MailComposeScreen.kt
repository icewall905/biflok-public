package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Send
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors

/** "a@x, b@y" for the recipients a [SentMailDto] went to (To and Cc; Bcc stays private). */
internal fun sentRecipientsText(sent: SentMailDto): String = (sent.toAddrs + sent.ccAddrs).joinToString(", ")

/**
 * The compose form (04 §4.3 rules on Android, 04 §4.6) for reply, reply all, forward and new
 * mail. Reply and reply all show the server's recipients read-only — there is no field to type
 * one (D4). Forward and new take To, Cc and Bcc as comma-separated text. Nothing is sent until
 * the Send button is tapped.
 */
@Composable
fun MailComposeScreen(
    state: MailComposeUiState,
    onToChange: (String) -> Unit,
    onCcChange: (String) -> Unit,
    onBccChange: (String) -> Unit,
    onSubjectChange: (String) -> Unit,
    onTextChange: (String) -> Unit,
    onSend: () -> Unit,
    onRetryPreview: () -> Unit,
    modifier: Modifier = Modifier,
    onBack: () -> Unit = {},
    onGuidanceChange: (String) -> Unit = {},
    onGenerate: () -> Unit = {},
    onConfirmSend: () -> Unit = {},
    onCancelConfirm: () -> Unit = {},
) {
    val sent = state.sent
    val editable = sent == null && !state.sending
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
                .testTag("mail_compose"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        ComposeTopBar(
            title = state.kind.title,
            titleTag = "mail_compose_title",
            backLabel = if (sent == null) "Cancel" else "Back",
            backTag = "mail_compose_back",
            onBack = onBack,
        )

        if (sent != null) {
            SentResult(sent = sent, tagPrefix = "mail_compose", onDone = onBack)
        }

        Surface(
            modifier = Modifier.fillMaxWidth(),
            shape = MaterialTheme.shapes.large,
            color = MaterialTheme.colorScheme.surface,
            border = BorderStroke(1.dp, LocalBiflokColors.current.line),
        ) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                if (state.kind.isReply) {
                    when {
                        state.loadingPreview -> {
                            LoadingList(modifier = Modifier.testTag("mail_compose_preview_loading"), rows = 2)
                        }
                        state.previewError != null -> {
                            ErrorState(
                                message = state.previewError,
                                onRetry = onRetryPreview,
                                modifier = Modifier.testTag("mail_compose_preview_error"),
                            )
                        }
                        else -> {
                            // D4: the server chose these from the original; they are shown, never edited.
                            ReadOnlyRecipients(label = "To", addresses = state.replyTo, tag = "mail_compose_to_readonly")
                            if (state.replyCc.isNotEmpty()) {
                                ReadOnlyRecipients(label = "Cc", addresses = state.replyCc, tag = "mail_compose_cc_readonly")
                            }
                            if (state.noReplyAddress) {
                                Text(
                                    text = MailSendErrors.MESSAGES.getValue(MailSendErrors.NO_REPLY_ADDRESS),
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.error,
                                    modifier = Modifier.testTag("mail_compose_no_reply_address"),
                                )
                            }
                        }
                    }
                } else {
                    AddressField(label = "To", value = state.to, onChange = onToChange, enabled = editable, tag = "mail_compose_to")
                    AddressField(label = "Cc", value = state.cc, onChange = onCcChange, enabled = editable, tag = "mail_compose_cc")
                    AddressField(label = "Bcc", value = state.bcc, onChange = onBccChange, enabled = editable, tag = "mail_compose_bcc")
                    Text(
                        text = "Separate addresses with commas.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }

                // A reply's form shows once the server's recipients are here (D4).
                val formReady = !state.kind.isReply || (!state.loadingPreview && state.previewError == null)
                if (formReady && state.kind.isReply && !state.noReplyAddress) {
                    PostmasterAssist(
                        state = state,
                        onGuidanceChange = onGuidanceChange,
                        onGenerate = onGenerate,
                    )
                }
                if (formReady) {
                    OutlinedTextField(
                        value = state.subject,
                        onValueChange = onSubjectChange,
                        label = { Text("Subject") },
                        singleLine = true,
                        enabled = editable,
                        modifier = Modifier.fillMaxWidth().testTag("mail_compose_subject"),
                    )
                    OutlinedTextField(
                        value = state.text,
                        onValueChange = onTextChange,
                        label = { Text(if (state.drafting) "Postmaster is writing…" else "Text") },
                        minLines = 7,
                        enabled = editable && !state.drafting,
                        modifier = Modifier.fillMaxWidth().testTag("mail_compose_text"),
                    )
                    if (state.generated && !state.drafting && sent == null) {
                        Text(
                            text = "Written by Postmaster. Read it and change anything; you confirm before it is sent.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("mail_compose_generated_note"),
                        )
                    }

                    if (state.kind == MailComposeKind.Forward) {
                        Text(
                            text = "The original mail is added below your text.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("mail_compose_forward_note"),
                        )
                    }
                }
            }
        }

        if (state.error != null) {
            Text(
                text = state.error,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.testTag("mail_compose_error"),
            )
        }

        val formReady = !state.kind.isReply || (!state.loadingPreview && state.previewError == null)
        if (sent == null && formReady) {
            Button(
                onClick = onSend,
                enabled = state.canSend,
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("mail_compose_send"),
            ) {
                Icon(
                    imageVector = Icons.AutoMirrored.Outlined.Send,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                )
                Spacer(modifier = Modifier.width(8.dp))
                Text(
                    when {
                        state.sending -> "Sending…"
                        state.generated -> "Review and send"
                        else -> "Send"
                    },
                )
            }
        }

        val quoted = state.quoted
        if (state.kind.isReply && !quoted.isNullOrBlank()) {
            // The quoted original, read-only below the text (04 §4.3), set off by a honey bar.
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Box(
                    modifier =
                        Modifier
                            .width(3.dp)
                            .heightIn(min = 48.dp)
                            .clip(RoundedCornerShape(2.dp))
                            .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.55f)),
                )
                Text(
                    text = quoted,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f).padding(vertical = 4.dp).testTag("mail_compose_quoted"),
                )
            }
        }
    }
    if (state.confirming) {
        ConfirmSendDialog(state = state, onConfirm = onConfirmSend, onCancel = onCancelConfirm)
    }
}

/** The Postmaster strip of a reply: optional guidance and Generate reply / Regenerate. */
@Composable
private fun PostmasterAssist(
    state: MailComposeUiState,
    onGuidanceChange: (String) -> Unit,
    onGenerate: () -> Unit,
) {
    Surface(
        modifier = Modifier.fillMaxWidth().testTag("mail_compose_assist"),
        shape = MaterialTheme.shapes.medium,
        color = MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.45f),
    ) {
        Column(modifier = Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(
                value = state.guidance,
                onValueChange = onGuidanceChange,
                placeholder = {
                    Text(if (state.generated) "What should Postmaster change?" else "Optional: what should the reply say?")
                },
                leadingIcon = { Icon(Icons.Outlined.AutoAwesome, contentDescription = null) },
                singleLine = true,
                enabled = !state.drafting && state.sent == null,
                modifier = Modifier.fillMaxWidth().testTag("mail_compose_guidance"),
            )
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilledTonalButton(
                    onClick = onGenerate,
                    enabled = state.canGenerate,
                    modifier = Modifier.testTag("mail_compose_generate"),
                ) {
                    Icon(
                        if (state.generated) Icons.Outlined.Refresh else Icons.Outlined.AutoAwesome,
                        contentDescription = null,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(modifier = Modifier.width(6.dp))
                    Text(if (state.generated) "Regenerate" else "Generate reply")
                }
                if (state.drafting) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp).testTag("mail_compose_drafting"), strokeWidth = 2.dp)
                }
            }
            if (state.draftError != null) {
                Text(
                    text = state.draftError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("mail_compose_draft_error"),
                )
            }
        }
    }
}

/** "Send this reply?": who gets a Postmaster-written mail and its text, before it goes out. */
@Composable
internal fun ConfirmSendDialog(
    state: MailComposeUiState,
    onConfirm: () -> Unit,
    onCancel: () -> Unit,
) {
    val to = if (state.kind.isReply) state.replyTo.joinToString(", ") else state.to
    val cc = if (state.kind.isReply) state.replyCc.joinToString(", ") else state.cc
    AlertDialog(
        onDismissRequest = onCancel,
        icon = { Icon(Icons.Outlined.AutoAwesome, contentDescription = null) },
        title = { Text("Send this reply?") },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text("Postmaster wrote this text. Check it before it goes out.", style = MaterialTheme.typography.bodyMedium)
                Text(
                    "To: ${to.ifBlank { "—" }}",
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.testTag("mail_compose_confirm_to"),
                )
                if (cc.isNotBlank()) Text("Cc: $cc", style = MaterialTheme.typography.bodySmall)
                Text("Subject: ${state.subject.ifBlank { "(no subject)" }}", style = MaterialTheme.typography.bodySmall)
                Surface(
                    shape = MaterialTheme.shapes.small,
                    color = MaterialTheme.colorScheme.surfaceVariant,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(state.text, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(10.dp))
                }
            }
        },
        confirmButton = {
            Button(onClick = onConfirm, modifier = Modifier.testTag("mail_compose_confirm_send")) { Text("Send now") }
        },
        dismissButton = {
            TextButton(onClick = onCancel, modifier = Modifier.testTag("mail_compose_confirm_cancel")) { Text("Keep editing") }
        },
        modifier = Modifier.testTag("mail_compose_confirm"),
    )
}

@Composable
private fun ComposeTopBar(
    title: String,
    titleTag: String,
    backLabel: String,
    backTag: String,
    onBack: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        TextButton(onClick = onBack, modifier = Modifier.testTag(backTag)) {
            Icon(
                imageVector = Icons.Outlined.Close,
                contentDescription = null,
                modifier = Modifier.size(16.dp),
            )
            Spacer(modifier = Modifier.width(4.dp))
            Text(backLabel)
        }
        Text(
            text = title,
            style = MaterialTheme.typography.titleLarge,
            modifier = Modifier.weight(1f).testTag(titleTag),
            maxLines = 1,
        )
        Spacer(modifier = Modifier.width(64.dp))
    }
}

@Composable
private fun SentResult(
    sent: SentMailDto,
    tagPrefix: String,
    onDone: () -> Unit,
) {
    Surface(
        modifier = Modifier.fillMaxWidth().testTag("${tagPrefix}_sent"),
        shape = MaterialTheme.shapes.large,
        color = MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.7f),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.3f)),
    ) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.CheckCircle,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(20.dp),
                )
                Text(
                    text = "Sent to ${sentRecipientsText(sent)}",
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.testTag("${tagPrefix}_sent_to"),
                )
            }
            if (!sent.savedToSent) {
                Text(
                    text = "Not saved to Sent",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.testTag("${tagPrefix}_not_saved"),
                )
            }
            TextButton(onClick = onDone, modifier = Modifier.testTag("${tagPrefix}_done")) { Text("Done") }
        }
    }
}

@Composable
private fun ReadOnlyRecipients(
    label: String,
    addresses: List<String>,
    tag: String,
) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = MaterialTheme.shapes.small,
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                text = "$label:",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = addresses.joinToString(", "),
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.weight(1f).testTag(tag),
            )
        }
    }
}

@Composable
private fun AddressField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    enabled: Boolean,
    tag: String,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        label = { Text(label) },
        singleLine = true,
        enabled = enabled,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
        modifier = Modifier.fillMaxWidth().testTag(tag),
    )
}

@Preview(showBackground = true)
@Composable
private fun MailComposeScreenPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        MailComposeScreen(
            state =
                MailComposeUiState(
                    kind = MailComposeKind.ReplyAll,
                    replyTo = listOf("ada@example.net"),
                    replyCc = listOf("team@example.net"),
                    subject = "Re: Lunch on Friday?",
                    quoted = "On 2026-12-19, Ada wrote:\n> Are you free for lunch on Friday?",
                ),
            onToChange = {},
            onCcChange = {},
            onBccChange = {},
            onSubjectChange = {},
            onTextChange = {},
            onSend = {},
            onRetryPreview = {},
        )
    }
}
