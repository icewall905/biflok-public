package org.biflok.android.feature.mailtriage

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.biflok.android.core.ui.theme.LocalBiflokColors

/** The colour of mail that needed the person: the theme's honey accent. */
@Composable
internal fun importantColor(): Color = MaterialTheme.colorScheme.primary

/** The colour of mail handled quietly: a muted line tone that works in light and dark. */
@Composable
internal fun quietColor(): Color {
    val colors = LocalBiflokColors.current
    return colors.muted.copy(alpha = 0.35f).compositeOverLine(colors.line)
}

private fun Color.compositeOverLine(line: Color): Color =
    Color(
        red = red * alpha + line.red * (1 - alpha),
        green = green * alpha + line.green * (1 - alpha),
        blue = blue * alpha + line.blue * (1 - alpha),
        alpha = 1f,
    )

private fun fraction(
    part: Int,
    whole: Int,
): Float = if (whole <= 0) 0f else (part.toFloat() / whole).coerceIn(0f, 1f)

/** One rounded bar split into "needed you" and "handled quietly". */
@Composable
internal fun SplitBar(
    important: Int,
    quiet: Int,
    modifier: Modifier = Modifier,
) {
    val total = important + quiet
    val imp = importantColor()
    val calm = quietColor()
    val line = LocalBiflokColors.current.line
    Row(
        modifier =
            modifier
                .fillMaxWidth()
                .height(10.dp)
                .clip(RoundedCornerShape(50))
                .background(line)
                .semantics { contentDescription = "$important needed you, $quiet handled quietly" }
                .testTag("mailtriage_split_bar"),
        horizontalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        if (important > 0) Box(Modifier.weight(fraction(important, total).coerceAtLeast(0.001f)).height(10.dp).background(imp))
        if (quiet > 0) Box(Modifier.weight(fraction(quiet, total).coerceAtLeast(0.001f)).height(10.dp).background(calm))
    }
}

/** The two-swatch legend under the important/quiet charts. */
@Composable
internal fun OutcomeLegend(modifier: Modifier = Modifier) {
    Row(modifier = modifier, horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        LegendItem(importantColor(), "Needed you")
        LegendItem(quietColor(), "Handled quietly")
    }
}

@Composable
private fun LegendItem(
    color: Color,
    label: String,
) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Box(Modifier.size(10.dp).clip(RoundedCornerShape(3.dp)).background(color))
        Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

/** A ring gauge for a 0–1 fraction, with the percentage in its middle. */
@Composable
internal fun AgreementRing(
    value: Double?,
    modifier: Modifier = Modifier,
) {
    val accent = importantColor()
    val track = LocalBiflokColors.current.line
    val pct = value?.let { (it.coerceIn(0.0, 1.0) * 100).toInt() }
    Box(
        modifier =
            modifier
                .size(84.dp)
                .semantics { contentDescription = if (pct == null) "Agreement rate: no data" else "Agreement rate $pct%" }
                .testTag("mailtriage_agreement_ring"),
        contentAlignment = Alignment.Center,
    ) {
        Canvas(Modifier.size(84.dp)) {
            val stroke = 7.dp.toPx()
            val inset = stroke / 2
            val arc = Size(size.width - stroke, size.height - stroke)
            drawArc(track, 0f, 360f, false, Offset(inset, inset), arc, style = Stroke(stroke))
            if (pct != null) {
                drawArc(accent, -90f, 360f * pct / 100f, false, Offset(inset, inset), arc, style = Stroke(stroke, cap = StrokeCap.Round))
            }
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(pct?.let { "$it%" } ?: "—", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Text("agree", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

/** Stacked columns over time: honey for mail that needed the person, muted for the rest. */
@Composable
internal fun TimelineBars(
    buckets: List<TimelineBucketDto>,
    modifier: Modifier = Modifier,
) {
    val imp = importantColor()
    val calm = quietColor()
    val grid = LocalBiflokColors.current.line
    val total = buckets.sumOf { it.important + it.notImportant }
    val peak = (buckets.maxOfOrNull { it.important + it.notImportant } ?: 0).coerceAtLeast(1)
    Canvas(
        modifier =
            modifier
                .fillMaxWidth()
                .height(120.dp)
                .semantics { contentDescription = "$total messages over ${buckets.size} periods, at most $peak in one" }
                .testTag("mailtriage_timeline_chart"),
    ) {
        if (buckets.isEmpty()) return@Canvas
        listOf(0.25f, 0.5f, 0.75f, 1f).forEach { step ->
            val y = size.height - size.height * step
            drawLine(grid, Offset(0f, y), Offset(size.width, y), strokeWidth = 1f)
        }
        val gap = if (buckets.size > 40) 1.dp.toPx() else 3.dp.toPx()
        val bar = ((size.width - gap * (buckets.size - 1)) / buckets.size).coerceAtLeast(2f)
        val radius = CornerRadius(minOf(3.dp.toPx(), bar / 3))
        buckets.forEachIndexed { index, bucket ->
            val x = index * (bar + gap)
            val quietH = size.height * bucket.notImportant / peak
            val impH = size.height * bucket.important / peak
            if (quietH > 0) drawRoundRect(calm, Offset(x, size.height - quietH), Size(bar, quietH), radius)
            if (impH > 0) drawRoundRect(imp, Offset(x, size.height - quietH - impH), Size(bar, impH), radius)
        }
    }
}

/** One row per category: label, a bar split by outcome scaled to the busiest category, and the count. */
@Composable
internal fun CategoryBars(
    rows: List<CategoryBucketDto>,
    modifier: Modifier = Modifier,
) {
    val sorted = rows.sortedByDescending { it.important + it.notImportant }
    val peak = (sorted.maxOfOrNull { it.important + it.notImportant } ?: 0).coerceAtLeast(1)
    val imp = importantColor()
    val calm = quietColor()
    Column(modifier = modifier.testTag("mailtriage_category_chart"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        sorted.forEach { row ->
            val count = row.important + row.notImportant
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier =
                    Modifier.semantics {
                        contentDescription =
                            "${categoryLabel(row.category)}: ${row.important} needed you, ${row.notImportant} handled quietly"
                    },
            ) {
                Text(
                    categoryLabel(row.category),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.width(96.dp),
                )
                Row(Modifier.weight(1f).height(8.dp), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                    val impW = fraction(row.important, peak)
                    val calmW = fraction(row.notImportant, peak)
                    if (impW > 0f) {
                        Box(
                            Modifier
                                .weight(impW)
                                .height(8.dp)
                                .clip(RoundedCornerShape(3.dp))
                                .background(imp),
                        )
                    }
                    if (calmW > 0f) {
                        Box(
                            Modifier
                                .weight(calmW)
                                .height(8.dp)
                                .clip(RoundedCornerShape(3.dp))
                                .background(calm),
                        )
                    }
                    val rest = 1f - impW - calmW
                    if (rest > 0.001f) Spacer(Modifier.weight(rest))
                }
                Text(
                    "$count",
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.padding(start = 8.dp).width(32.dp),
                )
            }
        }
    }
}

/** A sender row: address, a volume bar with its important share in honey, the count. */
@Composable
internal fun SenderBars(
    rows: List<SenderCountDto>,
    modifier: Modifier = Modifier,
) {
    val peak = (rows.maxOfOrNull { it.count } ?: 0).coerceAtLeast(1)
    val imp = importantColor()
    val calm = quietColor()
    Column(modifier = modifier.testTag("mailtriage_sender_chart"), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        rows.forEach { row ->
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        row.fromAddr,
                        style = MaterialTheme.typography.bodySmall,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        "${row.count} · ${importantShare(row.important, row.count)}",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Row(Modifier.fillMaxWidth().height(6.dp)) {
                    val width = fraction(row.count, peak)
                    Row(
                        Modifier
                            .weight(width.coerceAtLeast(0.001f))
                            .height(6.dp)
                            .clip(RoundedCornerShape(3.dp))
                            .background(calm),
                    ) {
                        val share = fraction(row.important, row.count)
                        if (share > 0f) Box(Modifier.weight(share).height(6.dp).background(imp))
                        if (share < 1f) Spacer(Modifier.weight(1f - share))
                    }
                    if (width < 1f) Spacer(Modifier.weight(1f - width))
                }
            }
        }
    }
}

/** A small status dot with a soft halo, coloured by tone. */
@Composable
internal fun StatusDot(
    color: Color,
    modifier: Modifier = Modifier,
) {
    Box(modifier.size(18.dp), contentAlignment = Alignment.Center) {
        Box(Modifier.size(18.dp).clip(CircleShape).background(color.copy(alpha = 0.18f)))
        Box(Modifier.size(9.dp).clip(CircleShape).background(color))
    }
}

/** A compact confidence meter: under 80% it turns to the warning tone. */
@Composable
internal fun ConfidenceMeter(
    value: Double?,
    modifier: Modifier = Modifier,
) {
    if (value == null) return
    val pct = (value.coerceIn(0.0, 1.0) * 100).toInt()
    val colors = LocalBiflokColors.current
    val fill = if (pct < 80) colors.warn else importantColor()
    Row(modifier = modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(
            Modifier
                .width(44.dp)
                .height(5.dp)
                .clip(RoundedCornerShape(50))
                .background(colors.line),
        ) {
            if (pct > 0) Box(Modifier.weight(pct / 100f).height(5.dp).background(fill))
            if (pct < 100) Spacer(Modifier.weight(1f - pct / 100f))
        }
        Text("$pct%", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
