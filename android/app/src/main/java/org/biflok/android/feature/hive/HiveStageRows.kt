package org.biflok.android.feature.hive

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Chat
import androidx.compose.material.icons.automirrored.outlined.MenuBook
import androidx.compose.material.icons.outlined.Build
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.DesktopWindows
import androidx.compose.material.icons.outlined.Dns
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.outlined.Hive
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Mail
import androidx.compose.material.icons.outlined.Movie
import androidx.compose.material.icons.outlined.Newspaper
import androidx.compose.material.icons.outlined.Restaurant
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Visibility
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.BeeAvatar
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.parseServerInstant
import org.biflok.android.core.ui.relativeTime
import org.biflok.android.core.ui.theme.LocalBiflokColors
import java.time.Instant
import kotlin.math.PI
import kotlin.math.sin

/** The sign of a bee's trade, by bee and then by role; the console's jobIcon. */
fun jobIcon(bee: HiveBee): ImageVector =
    when (bee.id) {
        "coordinator" -> Icons.Outlined.Hive
        "home" -> Icons.Outlined.Home
        "scout" -> Icons.Outlined.Search
        "sentinel" -> Icons.Outlined.Visibility
        "archivist" -> Icons.AutoMirrored.Outlined.MenuBook
        "planner" -> Icons.Outlined.CalendarMonth
        "kitchen" -> Icons.Outlined.Restaurant
        "media" -> Icons.Outlined.Movie
        "homelab" -> Icons.Outlined.Dns
        "home-assistant" -> Icons.AutoMirrored.Outlined.Chat
        "desktop" -> Icons.Outlined.DesktopWindows
        "postmaster" -> Icons.Outlined.Mail
        "health" -> Icons.Outlined.FavoriteBorder
        "worldnews", "technews" -> Icons.Outlined.Newspaper
        else ->
            when (bee.role.lowercase()) {
                "coordinator" -> Icons.Outlined.Hive
                "scout" -> Icons.Outlined.Search
                "sentinel" -> Icons.Outlined.Visibility
                "archivist" -> Icons.AutoMirrored.Outlined.MenuBook
                "planner" -> Icons.Outlined.CalendarMonth
                "speaker" -> Icons.AutoMirrored.Outlined.Chat
                "verifier" -> Icons.Outlined.CheckCircle
                "keeper" -> Icons.Outlined.Home
                else -> Icons.Outlined.Build
            }
    }

@Composable
private fun placeColor(place: HivePlace): Color {
    val colors = LocalBiflokColors.current
    return when (place) {
        HivePlace.Out -> MaterialTheme.colorScheme.primary
        HivePlace.Door -> colors.warn
        HivePlace.Back -> colors.ok
        HivePlace.Comb -> colors.muted
    }
}

@Composable
internal fun StageHeading(
    place: HivePlace,
    count: Int,
    modifier: Modifier = Modifier,
    title: String = place.title,
) {
    Row(
        modifier = modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 16.dp, bottom = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = title, style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
        if (count > 0) {
            Text(
                text = count.toString(),
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.Bold,
                color = placeColor(place),
                modifier =
                    Modifier
                        .clip(CircleShape)
                        .background(placeColor(place).copy(alpha = 0.16f))
                        .padding(horizontal = 8.dp, vertical = 2.dp),
            )
        }
    }
}

@Composable
private fun Portrait(
    bee: HiveBee,
    serverOrigin: String?,
    size: Dp,
    modifier: Modifier = Modifier,
) {
    // The name is right beside it, so a screen reader should not hear it twice.
    BeeAvatar(
        name = bee.name,
        avatarUrl = beePortrait(bee.id, bee.avatar),
        accent = bee.accent,
        serverOrigin = serverOrigin,
        modifier = modifier.clearAndSetSemantics {},
        size = size,
    )
}

/** A bee out working: hovering, with the job it is on in a bubble and the sign of its trade. */
@Composable
private fun OutRow(
    placed: PlacedBee,
    serverOrigin: String?,
    now: Long,
) {
    val bee = placed.bee
    val transition = rememberInfiniteTransition(label = "hover")
    val phase by transition.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(3_200, easing = LinearEasing), RepeatMode.Restart),
        label = "hover",
    )
    // Each bee starts elsewhere on the loop, so a busy hive does not bob in step.
    val start = (bee.id.hashCode() and 0xFF) / 255f
    Box {
        Portrait(
            bee,
            serverOrigin,
            size = 84.dp,
            modifier =
                Modifier.graphicsLayer {
                    val angle = (phase + start) * 2 * PI.toFloat()
                    translationX = sin(angle) * 4.dp.toPx()
                    translationY = sin(angle * 2) * 4.dp.toPx()
                    rotationZ = sin(angle) * 3f
                },
        )
        HexIcon(
            icon = jobIcon(bee),
            size = 34.dp,
            filled = true,
            modifier = Modifier.align(Alignment.BottomEnd).offset(x = 6.dp, y = 6.dp),
        )
    }
    Column(modifier = Modifier.padding(start = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(bee.name, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            Text(
                text = stopwatch(placed.since, now),
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Text(
            text = doingLine(bee),
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.inverseOnSurface,
            maxLines = 3,
            overflow = TextOverflow.Ellipsis,
            modifier =
                Modifier
                    .clip(RoundedCornerShape(topStart = 4.dp, topEnd = 14.dp, bottomEnd = 14.dp, bottomStart = 14.dp))
                    .background(MaterialTheme.colorScheme.inverseSurface)
                    .padding(horizontal = 12.dp, vertical = 8.dp),
        )
    }
}

/** One bee in its place. Keyed by bee in the list, so it glides across when its place changes. */
@Composable
internal fun StageRow(
    placed: PlacedBee,
    serverOrigin: String?,
    now: Long,
    live: Boolean,
    onClick: () -> Unit,
    onTakeALook: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val bee = placed.bee
    val color = placeColor(placed.place)
    val shape = MaterialTheme.shapes.large
    val fill =
        when (placed.place) {
            HivePlace.Out, HivePlace.Door -> color.copy(alpha = 0.12f)
            else -> Color.Transparent
        }
    Row(
        modifier =
            modifier
                .fillMaxWidth()
                .padding(horizontal = 8.dp)
                .clip(shape)
                .background(fill)
                .clickable(onClick = onClick)
                .heightIn(min = 56.dp)
                .padding(horizontal = 8.dp, vertical = if (placed.place == HivePlace.Out) 14.dp else 6.dp)
                .testTag("bee_card_${bee.id}"),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (placed.place == HivePlace.Out) {
            OutRow(placed, serverOrigin, now)
            return@Row
        }
        Portrait(bee, serverOrigin, size = 52.dp)
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = bee.name,
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = if (placed.place == HivePlace.Comb) jobLine(bee) else resultLine(bee),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = if (placed.place == HivePlace.Door) 3 else 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
        when (placed.place) {
            HivePlace.Door -> TextButton(onClick = onTakeALook) { Text("Take a look", color = color) }
            HivePlace.Back -> Trailing(relativeTime(bee.updatedAt.orEmpty(), Instant.ofEpochMilli(now)), color)
            else ->
                if (live) {
                    val scheduled = bee.nextRunAt != null
                    Trailing(nextLine(bee, now), if (scheduled) MaterialTheme.colorScheme.primary else LocalBiflokColors.current.faint)
                }
        }
    }
}

@Composable
private fun Trailing(
    text: String,
    color: Color,
) {
    Text(text = text, style = MaterialTheme.typography.labelMedium, color = color)
}

/** What the sky says when nobody is out: who leaves next, for what, and when. */
@Composable
internal fun CalmLine(
    next: HiveBee?,
    paused: Boolean,
    now: Long,
    modifier: Modifier = Modifier,
) {
    val leaving = next?.nextRunAt
    val text =
        when {
            paused -> "Paused. Nobody leaves until you resume."
            next == null || leaving == null -> "Nobody is out right now."
            else -> {
                val job =
                    next.nextTitle
                        ?.trim()
                        ?.takeIf { it.isNotEmpty() }
                        ?.let { " for $it" }
                        .orEmpty()
                val soon = parseServerInstant(leaving)?.let { it.toEpochMilli() - now < 60_000 } == true
                val time = if (soon) "any moment" else relativeTime(leaving, Instant.ofEpochMilli(now))
                "Nobody is out right now. ${next.name} leaves next$job, $time."
            }
        }
    Text(
        text = text,
        style = MaterialTheme.typography.bodyLarge,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = modifier.padding(horizontal = 16.dp, vertical = 4.dp),
    )
}
