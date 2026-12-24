package org.biflok.android.feature.pets

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.MarkdownText
import org.biflok.android.core.ui.RelativeTime
import org.biflok.android.core.ui.StatePill

@Composable
fun PetDetailScreen(
    state: PetDetailUiState,
    onRetry: () -> Unit,
    onComposerChange: (String) -> Unit,
    onSend: () -> Unit,
    onRetryChat: () -> Unit,
    modifier: Modifier = Modifier,
    serverOrigin: String? = null,
) {
    val pet = state.pet
    when {
        state.loading && pet == null -> {
            LoadingList(modifier = modifier.testTag("pet_detail_loading"), rows = 4)
            return
        }
        state.error != null && pet == null -> {
            ErrorState(
                message = state.error,
                onRetry = onRetry,
                modifier = modifier.testTag("pet_detail_error"),
            )
            return
        }
        pet == null -> {
            EmptyState(
                title = "Pet not found",
                message = "It may have been removed.",
                modifier = modifier,
            )
            return
        }
    }

    PetDetailContent(
        pet = pet,
        state = state,
        onComposerChange = onComposerChange,
        onSend = onSend,
        onRetryChat = onRetryChat,
        serverOrigin = serverOrigin,
        modifier = modifier,
    )
}

@Composable
private fun PetDetailContent(
    pet: PetDto,
    state: PetDetailUiState,
    onComposerChange: (String) -> Unit,
    onSend: () -> Unit,
    onRetryChat: () -> Unit,
    serverOrigin: String?,
    modifier: Modifier = Modifier,
) {
    val canSend = !state.sending && state.composerText.isNotBlank()
    Column(
        modifier = modifier.fillMaxSize().imePadding().testTag("pet_detail_screen"),
    ) {
        LazyColumn(
            modifier = Modifier.weight(1f).fillMaxWidth().testTag("pet_detail_list"),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item(key = "header") {
                PetHeader(pet = pet, serverOrigin = serverOrigin)
            }
            item(key = "description") {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(
                        text = "Who they are",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.primary,
                    )
                    Text(
                        text = pet.descriptionText().ifBlank { "No description yet." },
                        style = MaterialTheme.typography.bodyLarge,
                        modifier = Modifier.testTag("pet_detail_description"),
                    )
                    if (pet.story.isNotBlank()) {
                        Text(
                            text = pet.story,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.testTag("pet_detail_story"),
                        )
                    }
                }
            }
            item(key = "journal_title") {
                Text(
                    text = "Journal",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
            }
            if (pet.journal.isEmpty()) {
                item(key = "journal_empty") {
                    Text(
                        text = "Nothing yet. The journal fills up as ${pet.name} gets turns.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("pet_journal_empty"),
                    )
                }
            } else {
                itemsIndexed(pet.journal, key = { index, entry -> "${entry.createdAt}-$index" }) { _, entry ->
                    JournalRow(entry = entry)
                }
            }
            item(key = "chat_title") {
                Text(
                    text = "Talk to ${pet.name}",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
            }
            if (state.messages.isEmpty()) {
                item(key = "chat_empty") {
                    Text(
                        text = "Say hi to ${pet.name}.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.testTag("pet_chat_empty"),
                    )
                }
            } else {
                items(state.messages, key = { it.id }) { message ->
                    PetChatBubble(message = message)
                }
            }
            if (state.sending) {
                item(key = "chat_pending") {
                    Row(
                        modifier = Modifier.fillMaxWidth().testTag("pet_chat_pending"),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                        Text(
                            text = "Waiting for ${pet.name}…",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            if (state.chatError != null) {
                item(key = "chat_error") {
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.errorContainer,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(
                            modifier = Modifier.padding(12.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Text(
                                text = state.chatError,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onErrorContainer,
                                modifier = Modifier.testTag("pet_chat_error"),
                            )
                            if (state.canRetryChat) {
                                Button(
                                    onClick = onRetryChat,
                                    enabled = !state.sending,
                                    modifier = Modifier.heightIn(min = 48.dp).testTag("pet_chat_retry"),
                                ) {
                                    Text("Retry")
                                }
                            }
                        }
                    }
                }
            }
        }
        Surface(
            color = MaterialTheme.colorScheme.surface,
            tonalElevation = 2.dp,
            modifier = Modifier.fillMaxWidth().testTag("pet_chat_composer"),
        ) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = state.composerText,
                    onValueChange = onComposerChange,
                    enabled = !state.sending,
                    placeholder = { Text("Say hi to ${pet.name}") },
                    maxLines = 4,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions =
                        KeyboardActions(
                            onSend = {
                                if (canSend) onSend()
                            },
                        ),
                    modifier = Modifier.fillMaxWidth().testTag("pet_chat_input"),
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End,
                ) {
                    Button(
                        onClick = onSend,
                        enabled = canSend,
                        modifier = Modifier.heightIn(min = 48.dp).testTag("pet_chat_send"),
                    ) {
                        Text("Send")
                    }
                }
            }
        }
    }
}

@Composable
private fun PetHeader(
    pet: PetDto,
    serverOrigin: String?,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.Top,
    ) {
        BeeAvatar(
            name = pet.name,
            avatarUrl = pet.avatar,
            accent = null,
            serverOrigin = serverOrigin,
            size = 64.dp,
        )
        Column(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(
                text = pet.name.ifBlank { pet.id },
                style = MaterialTheme.typography.headlineSmall,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = speciesLabel(pet.species),
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary,
                modifier = Modifier.testTag("pet_detail_kind"),
            )
            val pills = detailPills(pet)
            if (pills.isNotEmpty()) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    pills.forEach { pill ->
                        StatePill(label = pill.label, tone = pill.tone)
                    }
                }
            }
            if (pet.frozen) {
                Text(
                    text = "Not changing (frozen)",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun JournalRow(entry: PetJournalEntryDto) {
    Column(
        modifier = Modifier.fillMaxWidth().testTag("pet_journal_entry"),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = labelWord(entry.kind).ifBlank { "Note" },
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary,
            )
            if (entry.createdAt.isNotBlank()) {
                RelativeTime(timestamp = entry.createdAt)
            }
        }
        Text(
            text = entry.text,
            style = MaterialTheme.typography.bodyMedium,
        )
    }
}

@Composable
private fun PetChatBubble(message: PetChatMessage) {
    val isUser = message.fromUser
    Box(
        modifier = Modifier.fillMaxWidth(),
        contentAlignment = if (isUser) Alignment.CenterEnd else Alignment.CenterStart,
    ) {
        Surface(
            shape = RoundedCornerShape(16.dp),
            color =
                if (isUser) {
                    MaterialTheme.colorScheme.primaryContainer
                } else {
                    MaterialTheme.colorScheme.surface
                },
            contentColor =
                if (isUser) {
                    MaterialTheme.colorScheme.onPrimaryContainer
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
            tonalElevation = if (isUser) 0.dp else 2.dp,
            modifier =
                Modifier
                    .widthIn(max = 520.dp)
                    .testTag(if (isUser) "pet_bubble_user" else "pet_bubble_assistant"),
        ) {
            if (isUser) {
                Text(
                    text = message.text,
                    style = MaterialTheme.typography.bodyLarge,
                    modifier = Modifier.padding(12.dp),
                )
            } else {
                MarkdownText(
                    markdown = message.text,
                    modifier = Modifier.padding(12.dp).testTag("pet_markdown"),
                )
            }
        }
    }
}
