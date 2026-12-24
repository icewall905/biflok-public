package org.biflok.android.feature.calendar

import android.app.DatePickerDialog
import android.app.TimePickerDialog
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.automirrored.outlined.Notes
import androidx.compose.material.icons.automirrored.outlined.Send
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.EventRepeat
import androidx.compose.material.icons.outlined.NotificationsNone
import androidx.compose.material.icons.outlined.Place
import androidx.compose.material.icons.outlined.Schedule
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.WarningAmber
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.MenuAnchorType
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.flow.Flow
import org.biflok.android.core.ui.EmptyState
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.LoadingList
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.format.TextStyle
import java.util.Locale

private val HOUR_HEIGHT = 56.dp

/** The colour of each shown calendar, by its address. */
private val LocalCalendarColors = staticCompositionLocalOf<Map<String, Color>> { emptyMap() }

/** The event's calendar colour, else one of six tints, stable per title, from the theme's own roles. */
@Composable
private fun tintOf(event: CalendarEventDto): Color {
    event.calendar?.let { url -> LocalCalendarColors.current[url]?.let { return it } }
    val scheme = MaterialTheme.colorScheme
    val tints = listOf(scheme.primary, scheme.tertiary, scheme.secondary, Color(0xFF59B37A), Color(0xFFE0864A), Color(0xFF7E8FD8))
    val text = (event.summary ?: event.uid ?: "").lowercase()
    var hash = 0L
    text.forEach { hash = (hash * 31 + it.code) and 0xFFFFFFFFL }
    return tints[(hash % tints.size).toInt()]
}

@Composable
fun CalendarRouteScreen(
    viewModel: CalendarViewModel,
    onOpenSettings: () -> Unit = {},
) {
    val state by viewModel.uiState.collectAsState()
    CalendarScreen(state = state, notices = viewModel.notices, actions = viewModel, onOpenSettings = onOpenSettings)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CalendarScreen(
    state: CalendarUiState,
    notices: Flow<String>,
    actions: CalendarViewModel,
    modifier: Modifier = Modifier,
    onOpenSettings: () -> Unit = {},
) {
    val colors =
        remember(state.calendars) {
            state.calendars.mapNotNull { info -> colorOf(info.color)?.let { info.url to Color(it) } }.toMap()
        }
    CompositionLocalProvider(LocalCalendarColors provides colors) {
        CalendarContent(state, notices, actions, modifier, onOpenSettings)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun CalendarContent(
    state: CalendarUiState,
    notices: Flow<String>,
    actions: CalendarViewModel,
    modifier: Modifier,
    onOpenSettings: () -> Unit,
) {
    val snackbar = remember { SnackbarHostState() }
    LaunchedEffect(notices) { notices.collect { snackbar.showSnackbar(it) } }
    val now = actions.now()
    val today = now.toLocalDate()

    Box(modifier.fillMaxSize().testTag("calendar_screen")) {
        when {
            state.statusError != null -> ErrorState(message = state.statusError, onRetry = actions::retry)
            state.status == null -> LoadingList()
            !state.connected ->
                EmptyState(
                    title = "Connect your calendar",
                    message = state.status.message ?: "Connect a CalDAV calendar in your accounts on the web console to manage it here.",
                    icon = Icons.Outlined.CalendarMonth,
                )
            else ->
                Column(Modifier.fillMaxSize()) {
                    CalendarHeader(state, actions, today, onOpenSettings)
                    if (state.editable) QuickAddField(state, actions)
                    if (state.source == "household") {
                        Text(
                            "The household calendar, read-only. Connect your own calendar to edit here.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
                        )
                    }
                    if (state.loading && state.events.isEmpty()) LinearProgressIndicator(Modifier.fillMaxWidth())
                    PullToRefreshBox(isRefreshing = state.refreshing, onRefresh = actions::refresh, modifier = Modifier.weight(1f)) {
                        when {
                            state.error != null && state.events.isEmpty() -> ErrorState(message = state.error, onRetry = actions::retry)
                            state.mode == CalendarMode.Agenda -> AgendaList(state, now, actions)
                            state.mode == CalendarMode.Day -> DayTimeline(state, now, actions)
                            else -> MonthGrid(state, today, actions)
                        }
                    }
                }
        }
        SnackbarHost(snackbar, Modifier.align(Alignment.BottomCenter).padding(16.dp))
    }

    state.opened?.let { event -> EventSheet(event, state, now, actions) }
    state.editor?.let { editor -> EditorSheet(editor, writableCalendars(state.calendars, state.defaultCalendar), actions) }
    if (state.drafts.isNotEmpty()) DraftsDialog(state.drafts, actions)
    if (state.assistantOpen) AssistantSheet(state, actions)
}

@Composable
private fun CalendarHeader(
    state: CalendarUiState,
    actions: CalendarViewModel,
    today: LocalDate,
    onOpenSettings: () -> Unit,
) {
    Column(Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "Calendar",
                style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.weight(1f),
            )
            IconButton(onClick = { actions.setAssistantOpen(true) }, modifier = Modifier.testTag("calendar_assistant")) {
                Icon(Icons.Outlined.AutoAwesome, contentDescription = "Calendar assistant", tint = MaterialTheme.colorScheme.primary)
            }
            IconButton(onClick = onOpenSettings, modifier = Modifier.testTag("calendar_settings")) {
                Icon(Icons.Outlined.Settings, contentDescription = "Calendar settings")
            }
            if (state.editable) {
                IconButton(onClick = { actions.newEvent() }, modifier = Modifier.testTag("calendar_new")) {
                    Icon(Icons.Outlined.Add, contentDescription = "New event")
                }
            }
        }
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            CalendarMode.entries.forEach { mode ->
                FilterChip(selected = state.mode == mode, onClick = { actions.setMode(mode) }, label = { Text(mode.name) })
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconButton(
                onClick = { actions.step(-1) },
            ) { Icon(Icons.AutoMirrored.Filled.KeyboardArrowLeft, contentDescription = "Previous") }
            Text(
                when (state.mode) {
                    CalendarMode.Month -> monthTitle(state.selected)
                    CalendarMode.Day -> "${longDate(state.selected)} ${state.selected.year}"
                    CalendarMode.Agenda -> "From ${shortDate(state.selected)}"
                },
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            IconButton(onClick = { actions.step(1) }) { Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = "Next") }
            if (state.selected != today) TextButton(onClick = actions::goToday) { Text("Today") }
        }
    }
}

@Composable
private fun QuickAddField(
    state: CalendarUiState,
    actions: CalendarViewModel,
) {
    OutlinedTextField(
        value = state.quickText,
        onValueChange = actions::setQuickText,
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp).testTag("calendar_quick_add"),
        placeholder = { Text("Lunch with Anna Friday 12:30 at Mash…") },
        leadingIcon = { Icon(Icons.Outlined.AutoAwesome, contentDescription = null, tint = MaterialTheme.colorScheme.primary) },
        trailingIcon = {
            if (state.quickBusy) {
                CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
            } else if (state.quickText.isNotBlank()) {
                IconButton(onClick = actions::quickAdd) { Icon(Icons.AutoMirrored.Outlined.Send, contentDescription = "Add with words") }
            }
        },
        singleLine = true,
        enabled = !state.quickBusy,
        shape = RoundedCornerShape(24.dp),
        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
        keyboardActions = KeyboardActions(onDone = { actions.quickAdd() }),
    )
}

// --- Views -----------------------------------------------------------------------------------------

@Composable
private fun EventRow(
    event: CalendarEventDto,
    clash: Boolean,
    until: String?,
    onClick: () -> Unit,
) {
    val tint = tintOf(event)
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier
                .width(4.dp)
                .height(36.dp)
                .clip(RoundedCornerShape(2.dp))
                .background(tint),
        )
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(
                event.summary ?: "(no title)",
                style = MaterialTheme.typography.bodyLarge,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            val detail = listOfNotNull(timeLabel(event), event.location, if (event.recurring) repeatLabel(event.rrule) else null)
            Text(
                detail.joinToString(" · "),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (clash) {
            Icon(
                Icons.Outlined.WarningAmber,
                contentDescription = "Overlaps another event",
                tint = MaterialTheme.colorScheme.error,
                modifier = Modifier.size(18.dp),
            )
        }
        until?.let {
            Text(
                it,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary,
                modifier = Modifier.padding(start = 8.dp),
            )
        }
    }
}

@Composable
private fun AgendaList(
    state: CalendarUiState,
    now: LocalDateTime,
    actions: CalendarViewModel,
) {
    val clashes = remember(state.events) { conflicting(state.events) }
    val days =
        remember(state.events, state.selected) {
            (0 until CalendarUiState.AGENDA_DAYS)
                .map { state.selected.plusDays(it) }
                .map { it to eventsOn(state.events, it) }
                .filter { it.second.isNotEmpty() }
        }
    if (days.isEmpty() && !state.loading) {
        EmptyState(title = "Nothing planned", message = "No events in the next 30 days.", icon = Icons.Outlined.CalendarMonth)
        return
    }
    LazyColumn(Modifier.fillMaxSize().testTag("calendar_agenda"), contentPadding = PaddingValues(horizontal = 8.dp, vertical = 8.dp)) {
        days.forEach { (day, list) ->
            item(key = "head-$day") {
                val isToday = day == now.toLocalDate()
                Text(
                    (if (isToday) "Today · " else "") + longDate(day),
                    style = MaterialTheme.typography.labelLarge,
                    color = if (isToday) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(start = 12.dp, top = 12.dp, bottom = 4.dp),
                )
            }
            list.forEach { event ->
                item(key = "$day-${eventKey(event)}") {
                    EventRow(
                        event,
                        eventKey(event) in clashes,
                        if (day ==
                            now.toLocalDate()
                        ) {
                            untilLabel(now, event)
                        } else {
                            null
                        },
                    ) { actions.open(event) }
                }
            }
        }
    }
}

@Composable
private fun WeekStrip(
    selected: LocalDate,
    today: LocalDate,
    events: List<CalendarEventDto>,
    onSelect: (LocalDate) -> Unit,
) {
    val monday = mondayOf(selected)
    Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp), horizontalArrangement = Arrangement.SpaceBetween) {
        (0 until 7).map { monday.plusDays(it.toLong()) }.forEach { day ->
            val chosen = day == selected
            Column(
                Modifier
                    .weight(1f)
                    .clip(RoundedCornerShape(12.dp))
                    .clickable { onSelect(day) }
                    .padding(vertical = 6.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    day.dayOfWeek.getDisplayName(TextStyle.NARROW, Locale.ENGLISH),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Box(
                    Modifier.size(32.dp).clip(CircleShape).background(
                        when {
                            chosen -> MaterialTheme.colorScheme.primary
                            day == today -> MaterialTheme.colorScheme.primaryContainer
                            else -> Color.Transparent
                        },
                    ),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        "${day.dayOfMonth}",
                        fontWeight = FontWeight.SemiBold,
                        color = if (chosen) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface,
                    )
                }
                Box(
                    Modifier.size(5.dp).clip(CircleShape).background(
                        if (eventsOn(events, day).isNotEmpty()) MaterialTheme.colorScheme.primary.copy(alpha = .7f) else Color.Transparent,
                    ),
                )
            }
        }
    }
}

@Composable
private fun DayTimeline(
    state: CalendarUiState,
    now: LocalDateTime,
    actions: CalendarViewModel,
) {
    val day = state.selected
    val clashes = remember(state.events) { conflicting(state.events) }
    val allDay = eventsOn(state.events, day).filter { it.allDay }
    val placed = remember(state.events, day) { layoutDay(state.events, day) }
    val scroll = rememberScrollState()
    val density = LocalDensity.current
    LaunchedEffect(day) {
        val first = placed.minOfOrNull { it.top } ?: (7 * 60)
        val minutes = (minOf(first - 60, 7 * 60)).coerceAtLeast(0)
        scroll.scrollTo(with(density) { (HOUR_HEIGHT * (minutes / 60f)).roundToPx() })
    }
    Column(Modifier.fillMaxSize()) {
        WeekStrip(day, now.toLocalDate(), state.events, actions::select)
        if (allDay.isNotEmpty()) {
            Column(Modifier.padding(horizontal = 12.dp, vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                allDay.forEach { event ->
                    Text(
                        event.summary ?: "(no title)",
                        modifier =
                            Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(8.dp))
                                .background(tintOf(event).copy(alpha = .22f))
                                .clickable { actions.open(event) }
                                .padding(horizontal = 10.dp, vertical = 6.dp),
                        style = MaterialTheme.typography.bodyMedium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
        HorizontalDivider()
        Box(Modifier.fillMaxSize().verticalScroll(scroll).testTag("calendar_timeline")) {
            Row(Modifier.fillMaxWidth().height(HOUR_HEIGHT * 24)) {
                Box(Modifier.width(52.dp).fillMaxSize()) {
                    (1 until 24).forEach { hour ->
                        Text(
                            "%02d:00".format(hour),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.offset(x = 8.dp, y = HOUR_HEIGHT * hour - 7.dp),
                        )
                    }
                }
                BoxWithConstraints(
                    Modifier.weight(1f).fillMaxSize().pointerInput(day, state.editable) {
                        detectTapGestures { offset ->
                            if (!state.editable) return@detectTapGestures
                            val minutes = (offset.y / HOUR_HEIGHT.toPx() * 60).toInt()
                            actions.newEvent(CalendarViewModel.slotAt(day, minutes))
                        }
                    },
                ) {
                    (0 until 24).forEach { hour ->
                        HorizontalDivider(
                            Modifier.offset(y = HOUR_HEIGHT * hour),
                            color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = .5f),
                        )
                    }
                    val width = maxWidth
                    placed.forEach { item ->
                        val column = width / item.columns
                        TimelineBlock(
                            item = item,
                            clash = eventKey(item.event) in clashes,
                            modifier =
                                Modifier
                                    .offset(x = column * item.column + 2.dp, y = HOUR_HEIGHT * (item.top / 60f))
                                    .width(column - 4.dp)
                                    .height(maxOf(HOUR_HEIGHT * (item.height / 60f) - 2.dp, 20.dp)),
                            onClick = { actions.open(item.event) },
                        )
                    }
                    if (day == now.toLocalDate()) {
                        val minutes = now.hour * 60 + now.minute
                        Box(
                            Modifier
                                .offset(
                                    y = HOUR_HEIGHT * (minutes / 60f),
                                ).fillMaxWidth()
                                .height(2.dp)
                                .background(MaterialTheme.colorScheme.error),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun TimelineBlock(
    item: Placed,
    clash: Boolean,
    modifier: Modifier,
    onClick: () -> Unit,
) {
    val tint = tintOf(item.event)
    Column(
        modifier
            .clip(RoundedCornerShape(8.dp))
            .background(tint.copy(alpha = .22f))
            .then(if (clash) Modifier.border(1.dp, MaterialTheme.colorScheme.error, RoundedCornerShape(8.dp)) else Modifier)
            .clickable(onClick = onClick)
            .padding(horizontal = 6.dp, vertical = 3.dp),
    ) {
        Text(
            item.event.summary ?: "(no title)",
            style = MaterialTheme.typography.labelLarge,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        if (item.height >= 40) {
            Text(
                timeLabel(item.event),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
            )
        }
    }
}

@Composable
private fun MonthGrid(
    state: CalendarUiState,
    today: LocalDate,
    actions: CalendarViewModel,
) {
    val grid = remember(state.selected.year, state.selected.month) { monthGrid(state.selected) }
    val clashes = remember(state.events) { conflicting(state.events) }
    val dayEvents = eventsOn(state.events, state.selected)
    LazyColumn(Modifier.fillMaxSize().testTag("calendar_month"), contentPadding = PaddingValues(8.dp)) {
        item {
            Row(Modifier.fillMaxWidth()) {
                listOf("M", "T", "W", "T", "F", "S", "S").forEach {
                    Text(
                        it,
                        Modifier.weight(1f),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                    )
                }
            }
        }
        items(6) { week ->
            Row(Modifier.fillMaxWidth()) {
                grid.subList(week * 7, week * 7 + 7).forEach { day ->
                    val inMonth = day.month == state.selected.month
                    val chosen = day == state.selected
                    val count = eventsOn(state.events, day).size
                    Column(
                        Modifier
                            .weight(1f)
                            .aspectRatio(1f)
                            .clip(RoundedCornerShape(10.dp))
                            .clickable { actions.select(day) },
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.Center,
                    ) {
                        Box(
                            Modifier.size(30.dp).clip(CircleShape).background(
                                when {
                                    chosen -> MaterialTheme.colorScheme.primary
                                    day == today -> MaterialTheme.colorScheme.primaryContainer
                                    else -> Color.Transparent
                                },
                            ),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                "${day.dayOfMonth}",
                                color =
                                    when {
                                        chosen -> MaterialTheme.colorScheme.onPrimary
                                        !inMonth -> MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = .5f)
                                        else -> MaterialTheme.colorScheme.onSurface
                                    },
                                fontWeight = if (day == today) FontWeight.Bold else FontWeight.Normal,
                            )
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(2.dp), modifier = Modifier.height(6.dp)) {
                            repeat(minOf(count, 3)) {
                                Box(
                                    Modifier
                                        .size(
                                            5.dp,
                                        ).clip(
                                            CircleShape,
                                        ).background(MaterialTheme.colorScheme.primary.copy(alpha = if (inMonth) .8f else .35f)),
                                )
                            }
                        }
                    }
                }
            }
        }
        item {
            Text(
                longDate(state.selected),
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.padding(start = 12.dp, top = 12.dp, bottom = 4.dp),
            )
            if (dayEvents.isEmpty()) {
                Text(
                    "Nothing planned.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                )
            }
        }
        items(dayEvents.size) { index ->
            val event = dayEvents[index]
            EventRow(event, eventKey(event) in clashes, null) { actions.open(event) }
        }
    }
}

// --- Sheets and dialogs ------------------------------------------------------------------------------

@Composable
private fun DetailLine(
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    text: String,
    tint: Color = MaterialTheme.colorScheme.onSurfaceVariant,
) {
    Row(verticalAlignment = Alignment.Top, modifier = Modifier.padding(vertical = 4.dp)) {
        Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size(20.dp))
        Spacer(Modifier.width(12.dp))
        Text(text, style = MaterialTheme.typography.bodyMedium)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun EventSheet(
    event: CalendarEventDto,
    state: CalendarUiState,
    now: LocalDateTime,
    actions: CalendarViewModel,
) {
    var asking by remember(event) { mutableStateOf(false) }
    val editable = state.editable && event.editable
    val clash = eventKey(event) in conflicting(state.events)
    ModalBottomSheet(onDismissRequest = { actions.open(null) }, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp)
                .padding(bottom = 24.dp)
                .verticalScroll(rememberScrollState()),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(12.dp).clip(CircleShape).background(tintOf(event)))
                Spacer(Modifier.width(10.dp))
                Text(event.summary ?: "(no title)", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold)
            }
            Spacer(Modifier.height(8.dp))
            val start = wallOf(event.start)
            val until = untilLabel(now, event)
            DetailLine(
                Icons.Outlined.Schedule,
                listOfNotNull(start?.let { longDate(it.toLocalDate()) }, timeLabel(event), until).joinToString(" · "),
            )
            if (clash) DetailLine(Icons.Outlined.WarningAmber, "Overlaps another event", MaterialTheme.colorScheme.error)
            if (event.recurring) DetailLine(Icons.Outlined.EventRepeat, repeatLabel(event.rrule) ?: "Repeats")
            event.location?.let { DetailLine(Icons.Outlined.Place, it) }
            alarmLabel(event.alarmMinutes)?.let { DetailLine(Icons.Outlined.NotificationsNone, it) }
            event.description?.let { DetailLine(Icons.AutoMirrored.Outlined.Notes, it) }

            if (editable) {
                Spacer(Modifier.height(12.dp))
                val prep = state.prep
                when {
                    prep.result != null -> PrepCard(prep.result, onSave = { actions.savePrep(event) })
                    else ->
                        OutlinedButton(
                            onClick = { actions.prepare(event) },
                            enabled = !prep.loading,
                            modifier = Modifier.testTag("calendar_prep"),
                        ) {
                            if (prep.loading) {
                                CircularProgressIndicator(
                                    Modifier.size(16.dp),
                                    strokeWidth = 2.dp,
                                )
                            } else {
                                Icon(Icons.Outlined.AutoAwesome, null, Modifier.size(18.dp))
                            }
                            Spacer(Modifier.width(8.dp))
                            Text(if (prep.loading) "Thinking…" else "Help me prepare")
                        }
                }
                prep.error?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
                Spacer(Modifier.height(16.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = { actions.edit(event) }) {
                        Icon(Icons.Outlined.Edit, null, Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Edit")
                    }
                    OutlinedButton(onClick = { actions.duplicate(event) }) { Icon(Icons.Outlined.ContentCopy, null, Modifier.size(18.dp)) }
                    OutlinedButton(onClick = { asking = true }) {
                        Icon(
                            Icons.Outlined.Delete,
                            contentDescription = "Delete",
                            tint = MaterialTheme.colorScheme.error,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
            }
        }
    }
    if (asking) {
        AlertDialog(
            onDismissRequest = { asking = false },
            title = { Text(if (event.recurring) "Delete a repeating event" else "Delete this event?") },
            text = {
                Text(
                    if (event.recurring) {
                        "Delete only this occurrence, or every occurrence of “${event.summary}”?"
                    } else {
                        "“${event.summary}” is removed from your calendar."
                    },
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    asking = false
                    actions.delete(event, onlyThisOne = false)
                }) {
                    Text(if (event.recurring) "Every occurrence" else "Delete", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                Row {
                    if (event.recurring) {
                        TextButton(onClick = {
                            asking = false
                            actions.delete(event, onlyThisOne = true)
                        }) { Text("Only this one") }
                    }
                    TextButton(onClick = { asking = false }) { Text("Cancel") }
                }
            },
        )
    }
}

@Composable
private fun PrepCard(
    prep: PrepDto,
    onSave: () -> Unit,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .clip(
                RoundedCornerShape(12.dp),
            ).background(MaterialTheme.colorScheme.primaryContainer.copy(alpha = .45f))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        prep.leaveBy?.let { Text(it, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.primary) }
        prep.checklist.forEach { Text("• $it", style = MaterialTheme.typography.bodyMedium) }
        prep.notes?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        TextButton(onClick = onSave) { Text("Save to the event's notes") }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ChoiceField(
    label: String,
    value: String,
    choices: List<Choice>,
    onChange: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    var open by remember { mutableStateOf(false) }
    val options = if (choices.any { it.value == value }) choices else choices + Choice(value, repeatLabel(value) ?: value)
    ExposedDropdownMenuBox(expanded = open, onExpandedChange = { open = it }, modifier = modifier) {
        OutlinedTextField(
            value = options.firstOrNull { it.value == value }?.label.orEmpty(),
            onValueChange = {},
            readOnly = true,
            label = { Text(label) },
            trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(open) },
            modifier = Modifier.menuAnchor(MenuAnchorType.PrimaryNotEditable).fillMaxWidth(),
        )
        ExposedDropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            options.forEach { choice ->
                DropdownMenuItem(text = { Text(choice.label) }, onClick = {
                    onChange(choice.value)
                    open = false
                })
            }
        }
    }
}

@Composable
private fun PickerField(
    label: String,
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier
            .clip(RoundedCornerShape(10.dp))
            .border(1.dp, MaterialTheme.colorScheme.outline, RoundedCornerShape(10.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 8.dp),
    ) {
        Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(text, style = MaterialTheme.typography.bodyLarge)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun EditorSheet(
    editor: EditorState,
    calendars: List<CalendarInfoDto>,
    actions: CalendarViewModel,
) {
    val context = LocalContext.current
    val form = editor.form

    fun pickDate(
        initial: LocalDate,
        onPick: (LocalDate) -> Unit,
    ) = DatePickerDialog(
        context,
        { _, y, m, d -> onPick(LocalDate.of(y, m + 1, d)) },
        initial.year,
        initial.monthValue - 1,
        initial.dayOfMonth,
    ).show()

    fun pickTime(
        initial: LocalTime,
        onPick: (LocalTime) -> Unit,
    ) = TimePickerDialog(context, { _, h, min -> onPick(LocalTime.of(h, min)) }, initial.hour, initial.minute, true).show()

    ModalBottomSheet(onDismissRequest = actions::closeEditor, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp)
                .padding(bottom = 24.dp)
                .imePadding()
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                if (editor.event ==
                    null
                ) {
                    "New event"
                } else {
                    "Edit event"
                },
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.SemiBold,
            )
            OutlinedTextField(
                value = form.title,
                onValueChange = { actions.updateForm(form.copy(title = it.take(200))) },
                label = { Text("Title") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth().testTag("calendar_editor_title"),
            )
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("All day", Modifier.weight(1f))
                Switch(checked = form.allDay, onCheckedChange = { actions.updateForm(form.copy(allDay = it)) })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PickerField("Starts", longDate(form.startDate), {
                    pickDate(form.startDate) { actions.updateForm(form.withStart(date = it)) }
                }, Modifier.weight(1f))
                if (!form.allDay) {
                    PickerField(
                        "",
                        form.startTime.toString(),
                        { pickTime(form.startTime) { actions.updateForm(form.withStart(time = it)) } },
                    )
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PickerField(
                    "Ends",
                    longDate(form.endDate),
                    { pickDate(form.endDate) { actions.updateForm(form.copy(endDate = it)) } },
                    Modifier.weight(1f),
                )
                if (!form.allDay) {
                    PickerField(
                        "",
                        form.endTime.toString(),
                        { pickTime(form.endTime) { actions.updateForm(form.copy(endTime = it)) } },
                    )
                }
            }
            if (editor.event == null && calendars.size > 1) {
                ChoiceField(
                    "Calendar",
                    form.calendar.ifEmpty { calendars.first().url },
                    calendars.map { Choice(it.url, it.name) },
                    { actions.updateForm(form.copy(calendar = it)) },
                )
            }
            ChoiceField("Repeat", form.repeat, REPEAT_CHOICES, { actions.updateForm(form.copy(repeat = it)) })
            ChoiceField("Alert", form.alarm, ALARM_CHOICES, { actions.updateForm(form.copy(alarm = it)) })
            OutlinedTextField(
                form.location,
                { actions.updateForm(form.copy(location = it.take(200))) },
                label = { Text("Place") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                form.description,
                { actions.updateForm(form.copy(description = it.take(2000))) },
                label = { Text("Notes") },
                minLines = 3,
                modifier = Modifier.fillMaxWidth(),
            )
            if (editor.event?.recurring == true) {
                Text(
                    "This is a repeating event: a new time moves every occurrence by the same amount.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            editor.error?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = actions::save,
                    enabled = !editor.saving && form.valid,
                    modifier = Modifier.testTag("calendar_editor_save"),
                ) {
                    Text(if (editor.event == null) "Add event" else "Save")
                }
                TextButton(onClick = actions::closeEditor) { Text("Cancel") }
            }
        }
    }
}

@Composable
private fun DraftsDialog(
    drafts: List<EventDraftDto>,
    actions: CalendarViewModel,
) {
    AlertDialog(
        onDismissRequest = actions::dismissDrafts,
        title = { Text("Found ${drafts.size} events") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                drafts.forEach { draft ->
                    val event = CalendarEventDto(summary = draft.title, start = draft.start, end = draft.end, allDay = draft.allDay)
                    Row(
                        Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(8.dp))
                            .clickable { actions.openDraft(draft) }
                            .padding(8.dp),
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(draft.title, fontWeight = FontWeight.SemiBold)
                            Text(
                                "${wallOf(draft.start)?.let { longDate(it.toLocalDate()) }.orEmpty()} · ${timeLabel(event)}",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Text("Review", color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelLarge)
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = actions::addAllDrafts) { Text("Add all") } },
        dismissButton = { TextButton(onClick = actions::dismissDrafts) { Text("Cancel") } },
    )
}

// --- The assistant sheet -------------------------------------------------------------------------------

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AssistantSheet(
    state: CalendarUiState,
    actions: CalendarViewModel,
) {
    ModalBottomSheet(onDismissRequest = {
        actions.setAssistantOpen(false)
    }, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.fillMaxWidth().heightIn(min = 420.dp).padding(bottom = 16.dp)) {
            TabRow(selectedTabIndex = state.assistTab.ordinal) {
                AssistTab.entries.forEach { tab ->
                    Tab(selected = state.assistTab == tab, onClick = { actions.setAssistTab(tab) }, text = {
                        Text(
                            when (tab) {
                                AssistTab.Briefing -> "Briefing"
                                AssistTab.Ask -> "Ask"
                                AssistTab.FindTime -> "Find time"
                            },
                        )
                    })
                }
            }
            Column(Modifier.padding(16.dp)) {
                when (state.assistTab) {
                    AssistTab.Briefing -> BriefingPane(state, actions)
                    AssistTab.Ask -> AskPane(state, actions)
                    AssistTab.FindTime -> FindTimePane(state, actions)
                }
            }
        }
    }
}

@Composable
private fun BriefingPane(
    state: CalendarUiState,
    actions: CalendarViewModel,
) {
    Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf(1 to "Today", -1 to "Tomorrow", 7 to "Next 7 days").forEach { (days, label) ->
                FilterChip(selected = state.briefingDays == days, onClick = { actions.setBriefingDays(days) }, label = { Text(label) })
            }
        }
        if (state.briefingLoading) LinearProgressIndicator(Modifier.fillMaxWidth())
        val briefing = state.briefing ?: return@Column
        Row(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant)
                .padding(12.dp),
        ) {
            Icon(Icons.Outlined.AutoAwesome, null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(20.dp))
            Spacer(Modifier.width(10.dp))
            Text(
                briefing.summary
                    ?: (if (briefing.count > 0) "${briefing.count} event${if (briefing.count == 1) "" else "s"}." else "Nothing planned.") +
                    (if (!briefing.model) " The assistant's model is not answering, so this is the plain summary." else ""),
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        briefing.tips.forEach {
            Text(
                "• $it",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (briefing.analysis.conflicts.isNotEmpty()) {
            Text("Clashes", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.error)
            briefing.analysis.conflicts.forEach {
                Text("${it.a.summary} and ${it.b.summary} overlap ${durationLabel(it.minutes)}", style = MaterialTheme.typography.bodySmall)
            }
        }
        if (briefing.analysis.backToBack.isNotEmpty()) {
            Text("Back to back", style = MaterialTheme.typography.labelLarge)
            briefing.analysis.backToBack.forEach {
                Text(
                    "${it.a.summary} → ${it.b.summary}" + if (it.gapMinutes > 0) " (${it.gapMinutes} min)" else " (no break)",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
        Text("Load", style = MaterialTheme.typography.labelLarge)
        val most = maxOf(60, briefing.analysis.days.maxOfOrNull { it.busyMinutes } ?: 0)
        briefing.analysis.days.forEach { day ->
            val date = runCatching { LocalDate.parse(day.date) }.getOrNull() ?: return@forEach
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier =
                    Modifier
                        .fillMaxWidth()
                        .clickable {
                            actions.setAssistantOpen(false)
                            actions.setMode(CalendarMode.Day)
                            actions.select(date)
                        },
            ) {
                Text(shortDate(date), Modifier.width(64.dp), style = MaterialTheme.typography.bodySmall)
                LinearProgressIndicator(
                    progress = { day.busyMinutes / most.toFloat() },
                    modifier = Modifier.weight(1f).height(6.dp).clip(CircleShape),
                )
                Text(
                    if (day.events > 0) " ${day.events} · ${durationLabel(day.busyMinutes)}" else " free",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            day.longestFree?.takeIf { it.minutes >= 45 }?.let { free ->
                val from = wallOf(free.start)
                val to = wallOf(free.end)
                if (from != null && to != null) {
                    Text(
                        "Longest free stretch ${clockOf(from)}–${clockOf(to)}",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

private val ASK_SUGGESTIONS =
    listOf("What does my week look like?", "When am I free for a 1 hour workout tomorrow?", "Do I have any clashes this week?")

@Composable
private fun ColumnScope.AskPane(
    state: CalendarUiState,
    actions: CalendarViewModel,
) {
    var message by rememberSaveable { mutableStateOf("") }
    val list = rememberLazyListState()
    LaunchedEffect(state.chat.size) { if (state.chat.isNotEmpty()) list.animateScrollToItem(state.chat.size - 1) }
    LazyColumn(
        Modifier.heightIn(min = 200.dp, max = 420.dp).fillMaxWidth(),
        state = list,
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (state.chat.isEmpty()) {
            item {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        "Ask about your calendar, or tell me what to change. I suggest; you apply.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    ASK_SUGGESTIONS.forEach { suggestion ->
                        OutlinedButton(
                            onClick = { actions.ask(suggestion) },
                        ) { Text(suggestion, style = MaterialTheme.typography.labelMedium) }
                    }
                }
            }
        }
        itemsIndexed(state.chat) { turnIndex, turn ->
            val mine = turn.role == "user"
            Column(Modifier.fillMaxWidth(), horizontalAlignment = if (mine) Alignment.End else Alignment.Start) {
                Text(
                    turn.text,
                    modifier =
                        Modifier
                            .clip(RoundedCornerShape(14.dp))
                            .background(if (mine) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surfaceVariant)
                            .padding(horizontal = 12.dp, vertical = 8.dp),
                    color = if (mine) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface,
                    style = MaterialTheme.typography.bodyMedium,
                )
                turn.proposals.forEachIndexed { index, item ->
                    ProposalCard(
                        item,
                        state.editable,
                        onApply = { actions.applyProposal(turnIndex, index) },
                        onDismiss = { actions.dismissProposal(turnIndex, index) },
                        onReview =
                            item.proposal.draft?.takeIf { item.proposal.action == "create" }?.let { draft ->
                                { actions.openDraft(draft) }
                            },
                    )
                }
            }
        }
        if (state.asking) item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(vertical = 8.dp)) }
    }
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp).imePadding()) {
        OutlinedTextField(
            value = message,
            onValueChange = { message = it.take(2000) },
            modifier = Modifier.weight(1f).testTag("calendar_ask"),
            placeholder = { Text("Ask or tell the calendar…") },
            maxLines = 3,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
            keyboardActions =
                KeyboardActions(onSend = {
                    actions.ask(message)
                    message = ""
                }),
        )
        IconButton(onClick = {
            actions.ask(message)
            message = ""
        }, enabled = message.isNotBlank() && !state.asking) {
            Icon(Icons.AutoMirrored.Outlined.Send, contentDescription = "Send")
        }
    }
}

@Composable
private fun ProposalCard(
    item: ProposalItem,
    editable: Boolean,
    onApply: () -> Unit,
    onDismiss: () -> Unit,
    onReview: (() -> Unit)?,
) {
    val proposal = item.proposal
    val accent =
        when (proposal.action) {
            "delete" -> MaterialTheme.colorScheme.error
            "update" -> MaterialTheme.colorScheme.tertiary
            else -> MaterialTheme.colorScheme.primary
        }
    val (title, detail) =
        when (proposal.action) {
            "create" -> {
                val draft = proposal.draft
                val event = CalendarEventDto(summary = draft?.title, start = draft?.start, end = draft?.end, allDay = draft?.allDay == true)
                "Add ${draft?.title}" to
                    listOfNotNull(wallOf(draft?.start)?.let { longDate(it.toLocalDate()) }, timeLabel(event)).joinToString(" · ")
            }
            "delete" -> "Delete ${proposal.event?.summary}" to (proposal.event?.let { timeLabel(it) } ?: "")
            else -> {
                val changes = proposal.changes
                val parts = mutableListOf<String>()
                changes?.title?.let { parts += "rename to “$it”" }
                wallOf(changes?.start)?.let {
                    parts +=
                        "move to ${longDate(it.toLocalDate())} ${if (changes?.allDay == true) "all day" else clockOf(it)}"
                }
                changes?.location?.let { parts += "place: $it" }
                if (changes?.description != null) parts += "update notes"
                "Change ${proposal.event?.summary}" to parts.joinToString(", ")
            }
        }
    Row(
        Modifier
            .padding(top = 6.dp)
            .fillMaxWidth(.92f)
            .height(IntrinsicSize.Min)
            .clip(RoundedCornerShape(10.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = .6f)),
    ) {
        Box(Modifier.width(4.dp).fillMaxHeight().background(accent))
        Column(Modifier.padding(10.dp)) {
            Text(title, fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodyMedium)
            if (detail.isNotBlank()) {
                Text(
                    detail,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            proposal.reason?.let {
                Text(
                    it,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            when (item.state) {
                "applied" -> Text("Done", color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelMedium)
                "dismissed" ->
                    Text(
                        "Dismissed",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        style = MaterialTheme.typography.labelMedium,
                    )
                "busy" -> LinearProgressIndicator(Modifier.fillMaxWidth().padding(top = 4.dp))
                else ->
                    if (editable) {
                        Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                            FilledTonalButton(onClick = onApply, contentPadding = PaddingValues(horizontal = 12.dp)) {
                                Text(
                                    when (proposal.action) {
                                        "create" -> "Add"
                                        "delete" -> "Delete"
                                        else -> "Apply"
                                    },
                                )
                            }
                            onReview?.let { TextButton(onClick = it) { Text("Review") } }
                            TextButton(onClick = onDismiss) { Text("Dismiss") }
                        }
                    }
            }
        }
    }
}

@Composable
private fun FindTimePane(
    state: CalendarUiState,
    actions: CalendarViewModel,
) {
    val find = state.findTime
    Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        OutlinedTextField(
            value = find.text,
            onValueChange = { actions.updateFindTime(find.copy(text = it.take(300))) },
            modifier = Modifier.fillMaxWidth().testTag("calendar_find_words"),
            placeholder = { Text("90 minutes with Anna next week, afternoons") },
            leadingIcon = { Icon(Icons.Outlined.AutoAwesome, null, tint = MaterialTheme.colorScheme.primary) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
            keyboardActions = KeyboardActions(onSearch = { actions.findTime(useWords = true) }),
        )
        Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf(30, 60, 90, 120).forEach { minutes ->
                FilterChip(
                    selected = find.durationMinutes == minutes,
                    onClick = { actions.updateFindTime(find.copy(durationMinutes = minutes)) },
                    label = { Text(durationLabel(minutes)) },
                )
            }
        }
        Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf(1 to "Today", 3 to "3 days", 7 to "A week", 14 to "2 weeks").forEach { (days, label) ->
                FilterChip(
                    selected = find.days == days,
                    onClick = { actions.updateFindTime(find.copy(days = days)) },
                    label = { Text(label) },
                )
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Weekdays only", Modifier.weight(1f))
            Switch(checked = find.weekdaysOnly, onCheckedChange = { actions.updateFindTime(find.copy(weekdaysOnly = it)) })
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { actions.findTime(useWords = find.text.isNotBlank()) }, enabled = !find.loading) { Text("Find a time") }
            if (find.loading) CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp)
        }
        find.result?.let { result ->
            if (result.slots.isEmpty()) {
                Text(
                    "No free time fits. Try a longer span or a shorter length.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            result.slots.forEach { slot ->
                val from = wallOf(slot.start) ?: return@forEach
                val to = wallOf(slot.end) ?: return@forEach
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(
                            RoundedCornerShape(10.dp),
                        ).background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = .6f))
                        .clickable(enabled = state.editable) {
                            actions.setAssistantOpen(false)
                            actions.useSlot(slot)
                        }.padding(12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(longDate(from.toLocalDate()), fontWeight = FontWeight.SemiBold)
                        Text(
                            "${clockOf(from)}–${clockOf(to)} · ${durationLabel(slot.freeMinutes)} free",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    if (state.editable) Icon(Icons.Outlined.Add, contentDescription = "Plan it here")
                }
            }
        }
    }
}
