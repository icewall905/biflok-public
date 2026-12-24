package org.biflok.android.feature.widget

import android.appwidget.AppWidgetHostView
import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.glance.GlanceId
import androidx.glance.appwidget.ExperimentalGlanceRemoteViewsApi
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.compose
import androidx.glance.appwidget.provideContent
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.time.Instant

/**
 * Draws every widget through the RemoteViews the launcher gets. With BIFLOK_WIDGET_RENDERS set to a
 * folder, the pictures are saved there; the widget picker's previews are made that way.
 */
@OptIn(ExperimentalGlanceRemoteViewsApi::class)
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [35], application = android.app.Application::class, qualifiers = "w411dp-h891dp-xhdpi")
class WidgetRenderTest {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private val now = Instant.now()

    private fun row(
        title: String,
        detail: String = "",
        trailing: String = "",
        strong: Boolean = false,
        tone: WidgetTone = WidgetTone.Normal,
        color: Long? = null,
    ) = WidgetLine.Item(WidgetRow(title, detail, trailing, "biflok://today", strong, tone, color = color))

    private fun view(
        headline: String,
        lines: List<WidgetLine>,
        stats: List<WidgetStat> = emptyList(),
    ) = WidgetView(headline, stats, lines, null)

    private val samples =
        mapOf(
            WidgetKind.Overview to
                view(
                    "4° Light rain",
                    listOf(row("Dentist", "Next event", "14:30", true), row("Take the bins out", "Next reminder", "19:00")),
                    listOf(
                        WidgetStat("2", "Important"),
                        WidgetStat("1", "Messages"),
                        WidgetStat("3", "Reminders"),
                        WidgetStat("1", "Packages"),
                    ),
                ),
            WidgetKind.Mail to
                view(
                    "2 unread",
                    listOf(
                        row("Anna Holm", "Dinner on Friday?", "10:42", true, WidgetTone.Attention),
                        row("City Library", "Your book is ready", "09:15", true),
                        row("Weekly digest", "Five stories for you", "Mon 21 Dec"),
                    ),
                ),
            WidgetKind.ImportantMail to
                view(
                    "2 in 24 h",
                    listOf(row("Anna Holm", "Dinner on Friday?", "10:42", true), row("Dental clinic", "New time", "08:20", true)),
                ),
            WidgetKind.Calendar to
                view(
                    "2 today",
                    listOf(
                        WidgetLine.Heading("Today"),
                        row("Team meeting", "Work, Room 4", "13:00", color = 0xFF0082C9),
                        row("Dentist", "Personal, Main Street 12", "14:30", color = 0xFF2E9E5B),
                        WidgetLine.Heading("Tomorrow"),
                        row("Family visit", "Family", "All day", color = 0xFFD9822B),
                    ),
                ),
            WidgetKind.Reminders to
                view("1 today", listOf(WidgetLine.Heading("Today"), row("Take the bins out", "Repeats", "19:00"))),
            WidgetKind.Messages to view("1 unread", listOf(row("Anna", "See you at six", "11:05", true), row("Planner", "Done", "09:00"))),
            WidgetKind.Hive to
                view(
                    "1 needs you",
                    listOf(
                        row("Postmaster", "Needs a look: mailbox password", strong = true, tone = WidgetTone.Attention),
                        row("Scout", "Reading sources…", tone = WidgetTone.Live),
                    ),
                ),
            WidgetKind.Research to
                view("1 running", listOf(row("Best heat pump for an old house", "Reading sources", "11:20", tone = WidgetTone.Live))),
            WidgetKind.Health to
                view(
                    "",
                    listOf(row("Walk every day", "Goal", "64%")),
                    listOf(
                        WidgetStat("6240", "Steps"),
                        WidgetStat("1450", "kcal of 2200"),
                        WidgetStat("82 g", "Protein"),
                        WidgetStat("78", "Sleep score"),
                    ),
                ),
            WidgetKind.Desktop to view("1 connected", listOf(row("Anna · linux", "Desktop Bee is working", tone = WidgetTone.Live))),
        )

    private class Fixed(
        size: DpSize,
        private val content: @androidx.compose.runtime.Composable () -> Unit,
    ) : GlanceAppWidget() {
        override val sizeMode = SizeMode.Responsive(setOf(size))

        override suspend fun provideGlance(
            context: Context,
            id: GlanceId,
        ) = provideContent { content() }
    }

    /** The launcher's part: inflate the RemoteViews, lay them out at the size and draw. */
    private fun draw(
        name: String,
        width: Int,
        height: Int,
        content: @androidx.compose.runtime.Composable () -> Unit,
    ): View {
        val size = DpSize(width.dp, height.dp)
        val remote = runBlocking { Fixed(size, content).compose(context, size = size) }
        val density = context.resources.displayMetrics.density
        val root = AppWidgetHostView(context) // Lists only fill inside a widget host.
        root.addView(remote.apply(context, root))
        val w = (width * density).toInt()
        val h = (height * density).toInt()
        repeat(2) {
            root.measure(
                View.MeasureSpec.makeMeasureSpec(w, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(h, View.MeasureSpec.EXACTLY),
            )
            root.layout(0, 0, w, h)
            org.robolectric.shadows.ShadowLooper
                .idleMainLooper()
        }
        val bitmap = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        root.draw(Canvas(bitmap))
        System.getenv("BIFLOK_WIDGET_RENDERS")?.let { folder ->
            File(folder).mkdirs()
            File(folder, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        }
        return root
    }

    private fun texts(view: View): List<String> =
        when (view) {
            is TextView -> listOf(view.text.toString())
            is ViewGroup -> (0 until view.childCount).flatMap { texts(view.getChildAt(it)) }
            else -> emptyList()
        }

    private fun drawAll(theme: String) {
        samples.forEach { (kind, view) ->
            val wide = texts(draw("${theme}_${kind.name}", 320, 210) { WidgetFrame(kind, view, now.toEpochMilli()) })
            assertTrue("$kind: $wide", kind.title in wide)
            val first = view.lines.filterIsInstance<WidgetLine.Item>().first()
            assertTrue("$kind: $wide", first.row.title in wide)
            draw("${theme}_${kind.name}_narrow", 150, 180) { WidgetFrame(kind, view, now.toEpochMilli()) }
            draw("${theme}_${kind.name}_compact", 150, 56) { WidgetFrame(kind, view, now.toEpochMilli()) }
        }
        val actions = texts(draw("${theme}_Actions", 320, 72) { ActionsFrame() })
        assertEquals(WidgetShortcut.entries.map { it.label }, actions)
        draw("${theme}_Actions_square", 150, 150) { ActionsFrame() }
        val note = widgetView(WidgetKind.Mail, WidgetSnapshot(signedOut = true), true, now)
        assertTrue(SIGNED_OUT_NOTE in texts(draw("${theme}_signed_out", 320, 120) { WidgetFrame(WidgetKind.Mail, note, 0) }))
    }

    @Test fun drawsEveryWidgetInLight() = drawAll("light")

    @Test
    @Config(qualifiers = "+night")
    fun drawsEveryWidgetInDark() = drawAll("dark")

    @Test
    fun everyKindHasItsOwnReceiverInTheManifest() {
        val providers =
            AppWidgetManager
                .getInstance(context)
                .installedProviders
                .map { it.provider }
                .toSet() +
                context.packageManager
                    .queryBroadcastReceivers(
                        android.content.Intent(AppWidgetManager.ACTION_APPWIDGET_UPDATE).setPackage(context.packageName),
                        0,
                    ).map { ComponentName(it.activityInfo.packageName, it.activityInfo.name) }
        WidgetKind.entries.forEach { kind ->
            assertTrue("$kind", ComponentName(context, receiverFor(kind)) in providers)
            assertEquals(kind, widgetFor(kind).kind)
        }
        assertEquals(
            WidgetKind.entries.size,
            WidgetKind.entries
                .map(::receiverFor)
                .distinct()
                .size,
        )
    }
}
