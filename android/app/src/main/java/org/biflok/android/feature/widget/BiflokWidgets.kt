package org.biflok.android.feature.widget

import android.content.Context
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.glance.GlanceId
import androidx.glance.action.ActionParameters
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.action.ActionCallback
import androidx.glance.appwidget.provideContent
import kotlinx.coroutines.flow.first
import org.biflok.android.BiflokApp
import java.time.Instant

/** A widget that draws the saved snapshot of its [kind]; it never waits for the network. */
abstract class BiflokWidget(
    val kind: WidgetKind,
) : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(WIDGET_SIZES)

    override suspend fun provideGlance(
        context: Context,
        id: GlanceId,
    ) {
        val snapshots = WidgetStore.from(context).snapshot(kind)
        val details = (context.applicationContext as BiflokApp).container.appSettings.widgetDetails
        val firstSnapshot = snapshots.first()
        val firstDetails = details.first()
        provideContent {
            val snapshot by snapshots.collectAsState(firstSnapshot)
            val showDetails by details.collectAsState(firstDetails)
            WidgetFrame(kind, widgetView(kind, snapshot, showDetails, Instant.now()), snapshot?.updatedAt ?: 0)
        }
    }

    companion object {
        val COMPACT = DpSize(110.dp, 40.dp)
        val NARROW = DpSize(110.dp, 110.dp)
        val WIDE = DpSize(250.dp, 110.dp)
        internal val WIDGET_SIZES = setOf(COMPACT, DpSize(250.dp, 40.dp), NARROW, WIDE)
    }
}

class OverviewWidget : BiflokWidget(WidgetKind.Overview)

class MailWidget : BiflokWidget(WidgetKind.Mail)

class ImportantMailWidget : BiflokWidget(WidgetKind.ImportantMail)

class CalendarWidget : BiflokWidget(WidgetKind.Calendar)

class RemindersWidget : BiflokWidget(WidgetKind.Reminders)

class MessagesWidget : BiflokWidget(WidgetKind.Messages)

class HiveWidget : BiflokWidget(WidgetKind.Hive)

class ResearchWidget : BiflokWidget(WidgetKind.Research)

class HealthWidget : BiflokWidget(WidgetKind.Health)

class DesktopWidget : BiflokWidget(WidgetKind.Desktop)

/** Shortcuts into the app; it shows no data, so there is nothing to refresh. */
class ActionsWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Responsive(BiflokWidget.WIDGET_SIZES)

    override suspend fun provideGlance(
        context: Context,
        id: GlanceId,
    ) = provideContent { ActionsFrame() }
}

fun widgetFor(kind: WidgetKind): BiflokWidget =
    when (kind) {
        WidgetKind.Overview -> OverviewWidget()
        WidgetKind.Mail -> MailWidget()
        WidgetKind.ImportantMail -> ImportantMailWidget()
        WidgetKind.Calendar -> CalendarWidget()
        WidgetKind.Reminders -> RemindersWidget()
        WidgetKind.Messages -> MessagesWidget()
        WidgetKind.Hive -> HiveWidget()
        WidgetKind.Research -> ResearchWidget()
        WidgetKind.Health -> HealthWidget()
        WidgetKind.Desktop -> DesktopWidget()
    }

abstract class BiflokWidgetReceiver(
    private val kind: WidgetKind,
) : GlanceAppWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = widgetFor(kind)

    /** The first widget of this kind was placed: whatever is saved from earlier may be old. */
    override fun onEnabled(context: Context) {
        super.onEnabled(context)
        WidgetRefresh.request(context, kind)
    }
}

class OverviewWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Overview)

class MailWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Mail)

class ImportantMailWidgetReceiver : BiflokWidgetReceiver(WidgetKind.ImportantMail)

class CalendarWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Calendar)

class RemindersWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Reminders)

class MessagesWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Messages)

class HiveWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Hive)

class ResearchWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Research)

class HealthWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Health)

class DesktopWidgetReceiver : BiflokWidgetReceiver(WidgetKind.Desktop)

class ActionsWidgetReceiver : GlanceAppWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = ActionsWidget()
}

fun receiverFor(kind: WidgetKind): Class<out BiflokWidgetReceiver> =
    when (kind) {
        WidgetKind.Overview -> OverviewWidgetReceiver::class.java
        WidgetKind.Mail -> MailWidgetReceiver::class.java
        WidgetKind.ImportantMail -> ImportantMailWidgetReceiver::class.java
        WidgetKind.Calendar -> CalendarWidgetReceiver::class.java
        WidgetKind.Reminders -> RemindersWidgetReceiver::class.java
        WidgetKind.Messages -> MessagesWidgetReceiver::class.java
        WidgetKind.Hive -> HiveWidgetReceiver::class.java
        WidgetKind.Research -> ResearchWidgetReceiver::class.java
        WidgetKind.Health -> HealthWidgetReceiver::class.java
        WidgetKind.Desktop -> DesktopWidgetReceiver::class.java
    }

/** The refresh button in a widget's header. */
class RefreshWidgetAction : ActionCallback {
    override suspend fun onAction(
        context: Context,
        glanceId: GlanceId,
        parameters: ActionParameters,
    ) {
        val kind = WidgetKind.entries.firstOrNull { it.name == parameters[KIND] } ?: return
        WidgetRefresh.request(context, kind)
    }

    companion object {
        val KIND = ActionParameters.Key<String>("kind")
    }
}
