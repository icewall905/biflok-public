package org.biflok.android.core.ui

import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import java.time.Duration
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

fun parseServerInstant(raw: String): Instant? {
    val trimmed = raw.trim()
    if (trimmed.isEmpty()) return null
    return runCatching { Instant.parse(trimmed) }.getOrNull()
        ?: runCatching { OffsetDateTime.parse(trimmed).toInstant() }.getOrNull()
        ?: runCatching { ZonedDateTime.parse(trimmed).toInstant() }.getOrNull()
}

fun relativeTime(
    timestamp: String,
    now: Instant = Instant.now(),
): String {
    val instant = parseServerInstant(timestamp) ?: return timestamp
    val delta = Duration.between(instant, now)
    val isFuture = delta.isNegative
    val elapsed = if (isFuture) delta.negated() else delta

    val text =
        when {
            elapsed.seconds < 60 -> return if (isFuture) "in a moment" else "just now"
            elapsed.seconds < 60 * 60 -> "${elapsed.toMinutes()} min"
            elapsed.seconds < 24 * 60 * 60 -> "${elapsed.toHours()} hr"
            elapsed.toDays() < 7 -> "${elapsed.toDays()} d"
            elapsed.toDays() < 30 -> "${elapsed.toDays() / 7} wk"
            elapsed.toDays() < 365 -> "${elapsed.toDays() / 30} mo"
            else -> "${elapsed.toDays() / 365} y"
        }
    return if (isFuture) "in $text" else "$text ago"
}

fun absoluteTime(
    timestamp: String,
    zone: ZoneId = ZoneId.systemDefault(),
    locale: Locale = Locale.getDefault(),
): String {
    val instant = parseServerInstant(timestamp) ?: return timestamp
    val formatter = DateTimeFormatter.ofPattern("d MMM yyyy, HH:mm z", locale).withZone(zone)
    return formatter.format(instant)
}

@Composable
fun RelativeTime(
    timestamp: String,
    modifier: Modifier = Modifier,
    now: Instant = Instant.now(),
) {
    var showAbsolute by remember(timestamp) { mutableStateOf(false) }
    val relative = remember(timestamp, now) { relativeTime(timestamp, now) }
    val absolute = remember(timestamp) { absoluteTime(timestamp) }
    Text(
        text = if (showAbsolute) absolute else relative,
        modifier =
            modifier
                .defaultMinSize(minWidth = 40.dp, minHeight = 32.dp)
                .combinedClickable(
                    onClickLabel = "Show exact time",
                    onClick = { showAbsolute = !showAbsolute },
                    onLongClick = { showAbsolute = !showAbsolute },
                ).padding(horizontal = 4.dp, vertical = 6.dp),
        style = MaterialTheme.typography.labelMedium,
        color = LocalBiflokColors.current.faint,
    )
}

@Preview(showBackground = true)
@Composable
private fun RelativeTimePreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        RelativeTime(
            timestamp = "2026-12-16T14:29:00Z",
            now = Instant.parse("2026-12-16T14:32:00Z"),
        )
    }
}
