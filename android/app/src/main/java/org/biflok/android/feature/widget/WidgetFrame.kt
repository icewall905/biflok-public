package org.biflok.android.feature.widget

import android.content.Context
import android.content.Intent
import androidx.annotation.DrawableRes
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.net.toUri
import androidx.glance.ColorFilter
import androidx.glance.GlanceModifier
import androidx.glance.Image
import androidx.glance.ImageProvider
import androidx.glance.LocalContext
import androidx.glance.LocalSize
import androidx.glance.action.actionParametersOf
import androidx.glance.action.clickable
import androidx.glance.appwidget.action.actionRunCallback
import androidx.glance.appwidget.action.actionStartActivity
import androidx.glance.appwidget.appWidgetBackground
import androidx.glance.appwidget.lazy.LazyColumn
import androidx.glance.appwidget.lazy.items
import androidx.glance.background
import androidx.glance.color.ColorProvider
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxHeight
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.size
import androidx.glance.layout.width
import androidx.glance.semantics.contentDescription
import androidx.glance.semantics.semantics
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import org.biflok.android.MainActivity
import org.biflok.android.R
import org.biflok.android.core.ui.theme.BiflokDarkColorScheme
import org.biflok.android.core.ui.theme.BiflokLightColorScheme
import java.time.Instant

private val ink = ColorProvider(BiflokLightColorScheme.onSurface, BiflokDarkColorScheme.onSurface)
private val muted = ColorProvider(BiflokLightColorScheme.onSurfaceVariant, BiflokDarkColorScheme.onSurfaceVariant)
private val accent = ColorProvider(BiflokLightColorScheme.primary, BiflokDarkColorScheme.primary)
private val live = ColorProvider(BiflokLightColorScheme.secondary, BiflokDarkColorScheme.secondary)
private val attention = ColorProvider(BiflokLightColorScheme.error, BiflokDarkColorScheme.error)

private val titleStyle = TextStyle(color = ink, fontSize = 15.sp, fontWeight = FontWeight.Bold)
private val bodyStyle = TextStyle(color = ink, fontSize = 14.sp)
private val strongStyle = TextStyle(color = ink, fontSize = 14.sp, fontWeight = FontWeight.Bold)
private val smallStyle = TextStyle(color = muted, fontSize = 12.sp)
private val headingStyle = TextStyle(color = accent, fontSize = 12.sp, fontWeight = FontWeight.Bold)
private val statStyle = TextStyle(color = ink, fontSize = 20.sp, fontWeight = FontWeight.Bold)

/** Opens the app at a `biflok://` page, behind the app lock like any other way in. */
internal fun deepLinkIntent(
    context: Context,
    link: String,
): Intent =
    Intent(context, MainActivity::class.java).apply {
        action = Intent.ACTION_VIEW
        data = link.toUri()
        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
    }

@Composable
private fun GlanceModifier.opens(link: String): GlanceModifier = clickable(actionStartActivity(deepLinkIntent(LocalContext.current, link)))

@DrawableRes
private fun iconFor(kind: WidgetKind): Int =
    when (kind) {
        WidgetKind.Overview -> R.drawable.ic_widget_overview
        WidgetKind.Mail -> R.drawable.ic_widget_mail
        WidgetKind.ImportantMail -> R.drawable.ic_widget_important
        WidgetKind.Calendar -> R.drawable.ic_widget_calendar
        WidgetKind.Reminders -> R.drawable.ic_widget_reminder
        WidgetKind.Messages -> R.drawable.ic_widget_chat
        WidgetKind.Hive -> R.drawable.ic_widget_hive
        WidgetKind.Research -> R.drawable.ic_widget_research
        WidgetKind.Health -> R.drawable.ic_widget_health
        WidgetKind.Desktop -> R.drawable.ic_widget_desktop
    }

@Composable
internal fun WidgetFrame(
    kind: WidgetKind,
    view: WidgetView,
    updatedAt: Long,
) {
    val size = LocalSize.current
    val frame = GlanceModifier.fillMaxSize().appWidgetBackground().background(ImageProvider(R.drawable.widget_background))
    if (size.height < BiflokWidget.NARROW.height) {
        CompactFrame(kind, view, frame)
        return
    }
    val wide = size.width >= BiflokWidget.WIDE.width
    Column(frame.padding(start = 12.dp, end = 12.dp, top = 4.dp, bottom = 8.dp)) {
        Header(kind, view.headline, wide, updatedAt.takeIf { wide && it > 0 })
        LazyColumn(GlanceModifier.fillMaxWidth().defaultWeight()) {
            view.note?.let { note ->
                item { Text(note, GlanceModifier.fillMaxWidth().padding(vertical = 6.dp).opens(kind.link), smallStyle, maxLines = 3) }
            }
            items(view.stats.chunked(if (wide) 4 else 2)) { StatRow(it, kind.link) }
            items(view.lines) { line ->
                when (line) {
                    is WidgetLine.Heading ->
                        Text(line.text, GlanceModifier.fillMaxWidth().padding(top = 8.dp, bottom = 2.dp), headingStyle, maxLines = 1)
                    is WidgetLine.Item -> RowItem(line.row, wide)
                }
            }
        }
    }
}

/** One home screen row high: the icon and the one thing worth knowing. */
@Composable
private fun CompactFrame(
    kind: WidgetKind,
    view: WidgetView,
    modifier: GlanceModifier,
) {
    val first = view.stats.firstOrNull()
    val text = view.headline.ifEmpty { first?.let { "${it.value} ${it.label}" } ?: view.note.orEmpty() }
    Row(modifier.padding(horizontal = 12.dp).opens(kind.link), verticalAlignment = Alignment.CenterVertically) {
        Icon(iconFor(kind), null)
        Spacer(GlanceModifier.width(8.dp))
        Column(GlanceModifier.defaultWeight()) {
            Text(kind.title, style = smallStyle, maxLines = 1)
            if (text.isNotEmpty()) Text(text, style = strongStyle, maxLines = 1)
        }
    }
}

@Composable
private fun Header(
    kind: WidgetKind,
    headline: String,
    wide: Boolean,
    updatedAt: Long?,
) {
    Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Row(GlanceModifier.defaultWeight().height(44.dp).opens(kind.link), verticalAlignment = Alignment.CenterVertically) {
            // A narrow widget needs the width for its name.
            if (wide) {
                Icon(iconFor(kind), null)
                Spacer(GlanceModifier.width(8.dp))
            }
            Column {
                Text(kind.title, style = titleStyle, maxLines = 1)
                if (headline.isNotEmpty()) Text(headline, style = smallStyle, maxLines = 1)
            }
        }
        if (updatedAt != null) {
            val updated = Instant.ofEpochMilli(updatedAt)
            Text(widgetTime(updated.toString(), Instant.now()), style = smallStyle, maxLines = 1)
        }
        Box(
            GlanceModifier
                .size(44.dp)
                .clickable(actionRunCallback<RefreshWidgetAction>(actionParametersOf(RefreshWidgetAction.KIND to kind.name))),
            contentAlignment = Alignment.Center,
        ) {
            Icon(R.drawable.ic_widget_refresh, "Refresh ${kind.title}", 20)
        }
    }
}

@Composable
private fun Icon(
    @DrawableRes icon: Int,
    description: String?,
    size: Int = 22,
) = Image(ImageProvider(icon), description, GlanceModifier.size(size.dp), colorFilter = ColorFilter.tint(accent))

@Composable
private fun StatRow(
    stats: List<WidgetStat>,
    fallback: String,
) {
    Row(GlanceModifier.fillMaxWidth().padding(vertical = 4.dp)) {
        stats.forEach { stat ->
            Column(GlanceModifier.defaultWeight().opens(stat.link ?: fallback)) {
                Text(stat.value, style = statStyle, maxLines = 1)
                Text(stat.label, style = smallStyle, maxLines = 1)
            }
        }
    }
}

@Composable
private fun RowItem(
    row: WidgetRow,
    wide: Boolean,
) {
    Row(
        GlanceModifier.fillMaxWidth().padding(vertical = 5.dp).opens(row.link),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (row.tone != WidgetTone.Normal) {
            val tint = if (row.tone == WidgetTone.Attention) attention else live
            Image(
                ImageProvider(R.drawable.widget_dot),
                if (row.tone == WidgetTone.Attention) "Important" else "Working now",
                GlanceModifier.size(8.dp),
                colorFilter = ColorFilter.tint(tint),
            )
            Spacer(GlanceModifier.width(8.dp))
        } else if (row.color != null) {
            // The calendar's own colour, the same in light and dark; its name is on the second line.
            val tint = Color(row.color)
            Image(
                ImageProvider(R.drawable.widget_dot),
                null,
                GlanceModifier.size(8.dp),
                colorFilter = ColorFilter.tint(ColorProvider(tint, tint)),
            )
            Spacer(GlanceModifier.width(8.dp))
        }
        Column(GlanceModifier.defaultWeight()) {
            Text(row.title, style = if (row.strong) strongStyle else bodyStyle, maxLines = 1)
            // Without room beside the title, the time goes in front of the second line.
            val detail = listOf(if (wide) "" else row.trailing, row.detail).filter { it.isNotEmpty() }.joinToString(" · ")
            if (detail.isNotEmpty()) Text(detail, style = smallStyle, maxLines = 1)
        }
        if (wide && row.trailing.isNotEmpty()) {
            Spacer(GlanceModifier.width(8.dp))
            Text(row.trailing, style = smallStyle, maxLines = 1)
        }
    }
}

internal enum class WidgetShortcut(
    val label: String,
    val link: String,
    @param:DrawableRes val icon: Int,
) {
    Ask("Ask", "biflok://chat", R.drawable.ic_widget_chat),
    Remind("Remind me", "biflok://new/reminder", R.drawable.ic_widget_reminder),
    Remember("Remember", "biflok://new/memory", R.drawable.ic_widget_memory),
    Research("Research", "biflok://new/research", R.drawable.ic_widget_research),
}

@Composable
internal fun ActionsFrame() {
    val size = LocalSize.current
    val wide = size.width >= BiflokWidget.WIDE.width
    val tall = size.height >= BiflokWidget.NARROW.height
    val rows =
        when {
            wide -> listOf(WidgetShortcut.entries)
            tall -> WidgetShortcut.entries.chunked(2)
            else -> listOf(WidgetShortcut.entries.take(2))
        }
    Column(
        GlanceModifier
            .fillMaxSize()
            .appWidgetBackground()
            .background(ImageProvider(R.drawable.widget_background))
            .padding(4.dp),
    ) {
        rows.forEach { row ->
            Row(GlanceModifier.fillMaxWidth().defaultWeight()) {
                row.forEach { shortcut ->
                    Column(
                        GlanceModifier
                            .defaultWeight()
                            .fillMaxHeight()
                            .semantics { contentDescription = shortcut.label }
                            .opens(shortcut.link),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(shortcut.icon, null, 24)
                        Text(shortcut.label, style = smallStyle, maxLines = 1)
                    }
                }
            }
        }
    }
}
