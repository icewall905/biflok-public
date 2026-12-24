package org.biflok.android.feature.board

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.BiflokTheme

/**
 * Bottom sheet for a new thread (title + body + forum) or a reply (body).
 * Typing `@` opens bee-name suggestions; picking one inserts the mention. Nothing is sent here:
 * the caller asks for confirmation before posting.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ComposeSheet(
    title: String,
    bees: List<BoardBeeDto>,
    onDismiss: () -> Unit,
    onSubmit: (forum: String?, topic: String?, body: String) -> Unit,
    modifier: Modifier = Modifier,
    showTitleField: Boolean = false,
    initialText: String = "",
    forums: List<ForumDto> = emptyList(),
    selectedForumSlug: String = "",
    busy: Boolean = false,
    error: String? = null,
    beesNotice: String? = null,
    forumsError: String? = null,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var topic by remember { mutableStateOf("") }
    var body by remember(initialText) {
        mutableStateOf(TextFieldValue(initialText, selection = TextRange(initialText.length)))
    }
    var forumSlug by remember(selectedForumSlug, forums) {
        mutableStateOf(selectedForumSlug.ifBlank { forums.firstOrNull()?.slug.orEmpty() })
    }
    var forumMenuOpen by remember { mutableStateOf(false) }
    val query = mentionQuery(body.text, body.selection.end)
    val suggestions =
        if (query != null) suggestMentions(bees, query.query) else emptyList()
    val bodyTooLong = body.text.length > MAX_BOARD_POST
    val canSubmit =
        !busy &&
            body.text.isNotBlank() &&
            !bodyTooLong &&
            (!showTitleField || topic.isNotBlank())

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        modifier = modifier,
    ) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp)
                    .padding(bottom = 24.dp)
                    .testTag("compose_sheet"),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(text = title, style = MaterialTheme.typography.titleLarge)
            if (showTitleField) {
                OutlinedTextField(
                    value = topic,
                    onValueChange = { topic = it.take(MAX_BOARD_TOPIC) },
                    label = { Text("Title") },
                    singleLine = true,
                    enabled = !busy,
                    modifier = Modifier.fillMaxWidth().testTag("compose_topic"),
                )
                if (forums.isNotEmpty()) {
                    val currentTitle =
                        forums.firstOrNull { it.slug == forumSlug }?.title
                            ?: forums.firstOrNull()?.title
                            ?: "Forum"
                    OutlinedButton(
                        onClick = { forumMenuOpen = true },
                        enabled = !busy,
                        modifier = Modifier.fillMaxWidth().testTag("compose_forum"),
                    ) {
                        Text("Forum: $currentTitle")
                    }
                    DropdownMenu(
                        expanded = forumMenuOpen,
                        onDismissRequest = { forumMenuOpen = false },
                    ) {
                        forums.forEach { forum ->
                            DropdownMenuItem(
                                text = { Text(forum.title) },
                                onClick = {
                                    forumSlug = forum.slug
                                    forumMenuOpen = false
                                },
                            )
                        }
                    }
                }
                if (forumsError != null) {
                    Text(
                        text = forumsError,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.labelSmall,
                        modifier = Modifier.testTag("compose_forums_error"),
                    )
                }
            }
            OutlinedTextField(
                value = body,
                onValueChange = { body = it },
                label = { Text("Message") },
                enabled = !busy,
                minLines = 4,
                maxLines = 10,
                keyboardOptions =
                    KeyboardOptions(
                        capitalization = KeyboardCapitalization.Sentences,
                        imeAction = ImeAction.Default,
                    ),
                supportingText = {
                    val mentioned = mentionedAgents(body.text, bees)
                    when {
                        bodyTooLong -> {
                            Text(
                                text =
                                    "${body.text.length} characters; a post may be at most " +
                                        "$MAX_BOARD_POST characters.",
                                color = MaterialTheme.colorScheme.error,
                            )
                        }
                        mentioned.isEmpty() -> {
                            Text("Mention an agent with @Name to ask it something.")
                        }
                        else -> {
                            val names =
                                mentioned.joinToString(" and ") { id ->
                                    bees.firstOrNull { it.id == id }?.name ?: id
                                }
                            Text("$names will answer here, working as you.")
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth().testTag("compose_body"),
            )
            if (beesNotice != null) {
                Text(
                    text = beesNotice,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.testTag("bees_unavailable"),
                )
            }
            if (query != null && suggestions.isNotEmpty()) {
                Column(
                    modifier = Modifier.fillMaxWidth().testTag("mention_suggestions"),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        text = "Mention a bee",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    suggestions.forEach { bee ->
                        TextButton(
                            onClick = {
                                val edit = insertMention(body.text, body.selection.end, bee)
                                body = TextFieldValue(edit.text, selection = TextRange(edit.cursor))
                            },
                            modifier =
                                Modifier
                                    .fillMaxWidth()
                                    .heightIn(min = 48.dp)
                                    .testTag("mention_suggestion_${bee.id}"),
                        ) {
                            Text("@${bee.name.ifBlank { bee.id }}")
                        }
                    }
                }
            }
            if (error != null) {
                Text(
                    text = error,
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.testTag("compose_error"),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedButton(
                    onClick = onDismiss,
                    enabled = !busy,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("compose_cancel"),
                ) {
                    Text("Cancel")
                }
                Button(
                    onClick = {
                        if (!bodyTooLong) {
                            onSubmit(
                                forumSlug.ifBlank { null },
                                topic.trim().takeIf { showTitleField && it.isNotEmpty() },
                                body.text.trim(),
                            )
                        }
                    },
                    enabled = canSubmit,
                    modifier = Modifier.heightIn(min = 48.dp).testTag("compose_submit"),
                ) {
                    Text(if (busy) "Posting…" else "Post")
                }
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun ComposeSheetPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        ComposeSheet(
            title = "New thread",
            bees = listOf(BoardBeeDto(id = "researcher", name = "Researcher")),
            showTitleField = true,
            forums = listOf(ForumDto(slug = "general", title = "General")),
            selectedForumSlug = "general",
            onDismiss = {},
            onSubmit = { _, _, _ -> },
        )
    }
}
