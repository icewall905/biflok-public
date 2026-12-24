package org.biflok.android.feature.pets

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.Card
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import org.biflok.android.core.ui.StatePill
import org.biflok.android.core.ui.StatePillTone
import org.biflok.android.core.ui.relativeTime

internal data class PetPill(
    val label: String,
    val tone: StatePillTone,
)

internal fun summaryPill(pet: PetSummaryDto): PetPill {
    if (!pet.enabled) return PetPill(label = "Asleep", tone = StatePillTone.Neutral)
    val mood = pet.moodText()
    return if (mood != null) {
        PetPill(label = labelWord(mood), tone = StatePillTone.Info)
    } else {
        PetPill(label = "Awake", tone = StatePillTone.Info)
    }
}

internal fun detailPills(pet: PetDto): List<PetPill> {
    val pills = mutableListOf<PetPill>()
    val mood = pet.moodText()
    if (mood != null) {
        pills += PetPill(label = labelWord(mood), tone = StatePillTone.Info)
    } else if (pet.enabled) {
        pills += PetPill(label = "Awake", tone = StatePillTone.Info)
    }
    if (!pet.enabled) {
        pills += PetPill(label = "Asleep", tone = StatePillTone.Neutral)
    }
    return pills
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PetsScreen(
    state: PetsUiState,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onOpenPet: (String) -> Unit,
    modifier: Modifier = Modifier,
    serverOrigin: String? = null,
) {
    PullToRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = onRefresh,
        modifier = modifier.fillMaxSize().testTag("pets_screen"),
    ) {
        when {
            state.loading && state.pets.isEmpty() -> {
                LoadingList(
                    modifier = Modifier.testTag("pets_loading"),
                    rows = 4,
                )
            }
            state.error != null && state.pets.isEmpty() -> {
                ErrorState(
                    message = state.error,
                    onRetry = onRetry,
                    modifier = Modifier.testTag("pets_error"),
                )
            }
            else -> {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    item(key = "header") {
                        Column(
                            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            Text(
                                text = "Pets",
                                style = MaterialTheme.typography.headlineMedium,
                            )
                            Text(
                                text = "Bees with no job at all. They have a personality, potter about on their own and grow over time.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    if (state.error != null) {
                        item(key = "refresh_error") {
                            Text(
                                text = state.error,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.error,
                                modifier = Modifier.padding(horizontal = 16.dp).testTag("pets_refresh_error"),
                            )
                        }
                    }
                    if (state.pets.isEmpty()) {
                        item(key = "empty") {
                            EmptyState(
                                title = "No pets yet",
                                message = "Give one a personality and watch it grow.",
                                modifier = Modifier.testTag("pets_empty"),
                            )
                        }
                    } else {
                        items(state.pets, key = { it.id }) { pet ->
                            PetCard(
                                pet = pet,
                                serverOrigin = serverOrigin,
                                onClick = { onOpenPet(pet.id) },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PetCard(
    pet: PetSummaryDto,
    serverOrigin: String?,
    onClick: () -> Unit,
) {
    val pill = summaryPill(pet)
    Card(
        modifier =
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp)
                .clickable(onClick = onClick)
                .testTag("pet_card_${pet.id}"),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = Alignment.Top,
        ) {
            BeeAvatar(
                name = pet.name,
                avatarUrl = pet.avatar,
                accent = null,
                serverOrigin = serverOrigin,
                size = 56.dp,
            )
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        text = pet.name.ifBlank { pet.id },
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    StatePill(label = pill.label, tone = pill.tone)
                }
                val meta =
                    buildString {
                        append(speciesLabel(pet.species))
                        if (!pet.enabled) append(" · asleep (off)")
                    }
                Text(
                    text = meta,
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.primary,
                )
                val activity = pet.lastActivity
                if (activity != null && activity.text.isNotBlank()) {
                    val whenText = activity.at?.takeIf { it.isNotBlank() }?.let { relativeTime(it) }
                    val line = if (whenText != null) "${activity.text} · $whenText" else activity.text
                    Text(
                        text = line,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.testTag("pet_last_activity_${pet.id}"),
                    )
                }
            }
        }
    }
}
