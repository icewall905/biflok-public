package org.biflok.android.core.nav

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.automirrored.outlined.Chat
import androidx.compose.material.icons.automirrored.outlined.Logout
import androidx.compose.material.icons.automirrored.outlined.OpenInNew
import androidx.compose.material.icons.filled.Hive
import androidx.compose.material.icons.outlined.Hive
import androidx.compose.material.icons.outlined.OpenInBrowser
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.Today
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavDestination
import androidx.navigation.NavDestination.Companion.hasRoute
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.toRoute
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.biflok.android.BiflokApp
import org.biflok.android.core.AppContainer
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.net.ReachabilityState
import org.biflok.android.core.settings.NotificationToggles
import org.biflok.android.core.ui.BiflokMark
import org.biflok.android.core.ui.ErrorState
import org.biflok.android.core.ui.Eyebrow
import org.biflok.android.core.ui.HexIcon
import org.biflok.android.core.ui.HiveCard
import org.biflok.android.core.ui.OfflineBanner
import org.biflok.android.core.ui.goldEdgeBrush
import org.biflok.android.core.ui.honeyGlow
import org.biflok.android.core.ui.honeycombBackground
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.core.ui.theme.LocalBiflokColors
import org.biflok.android.feature.auth.AuthViewModel
import org.biflok.android.feature.auth.SignInScreen
import org.biflok.android.feature.automations.AutomationDetailScreen
import org.biflok.android.feature.automations.AutomationDetailViewModel
import org.biflok.android.feature.automations.AutomationsRepository
import org.biflok.android.feature.automations.AutomationsScreen
import org.biflok.android.feature.automations.AutomationsViewModel
import org.biflok.android.feature.board.BoardEvents
import org.biflok.android.feature.board.BoardRepository
import org.biflok.android.feature.board.ForumsRouteScreen
import org.biflok.android.feature.board.ForumsViewModel
import org.biflok.android.feature.board.ThreadListRouteScreen
import org.biflok.android.feature.board.ThreadListViewModel
import org.biflok.android.feature.board.ThreadRouteScreen
import org.biflok.android.feature.board.ThreadViewModel
import org.biflok.android.feature.calendar.CalendarRepository
import org.biflok.android.feature.calendar.CalendarRouteScreen
import org.biflok.android.feature.calendar.CalendarSettingsRouteScreen
import org.biflok.android.feature.calendar.CalendarSettingsViewModel
import org.biflok.android.feature.calendar.CalendarViewModel
import org.biflok.android.feature.calendar.eventKey
import org.biflok.android.feature.chat.ChatScreen
import org.biflok.android.feature.desktop.DesktopListScreen
import org.biflok.android.feature.desktop.DesktopListViewModel
import org.biflok.android.feature.desktop.DesktopRemoteActions
import org.biflok.android.feature.desktop.DesktopRemoteScreen
import org.biflok.android.feature.desktop.DesktopRemoteViewModel
import org.biflok.android.feature.desktop.DesktopRepository
import org.biflok.android.feature.desktop.DesktopToggleStore
import org.biflok.android.feature.desktop.RemoteTurnService
import org.biflok.android.feature.desktop.SecureWindow
import org.biflok.android.feature.health.HealthChatScreen
import org.biflok.android.feature.health.HealthChatViewModel
import org.biflok.android.feature.health.HealthDataScreen
import org.biflok.android.feature.health.HealthDataViewModel
import org.biflok.android.feature.health.HealthEntriesScreen
import org.biflok.android.feature.health.HealthEntriesViewModel
import org.biflok.android.feature.health.HealthOverviewScreen
import org.biflok.android.feature.health.HealthOverviewViewModel
import org.biflok.android.feature.health.HealthRepository
import org.biflok.android.feature.health.HealthRoutinesScreen
import org.biflok.android.feature.health.HealthRoutinesViewModel
import org.biflok.android.feature.hive.BeeDetailScreen
import org.biflok.android.feature.hive.BeeDetailViewModel
import org.biflok.android.feature.hive.HiveRepository
import org.biflok.android.feature.hive.HiveScreen
import org.biflok.android.feature.hive.HiveViewModel
import org.biflok.android.feature.hive.RunDetailScreen
import org.biflok.android.feature.hive.RunDetailViewModel
import org.biflok.android.feature.hive.serverOrigin
import org.biflok.android.feature.location.AndroidLocationServiceControl
import org.biflok.android.feature.location.FindMyRouteScreen
import org.biflok.android.feature.location.FindMyViewModel
import org.biflok.android.feature.location.LocationRepository
import org.biflok.android.feature.location.LocationSettingsRouteScreen
import org.biflok.android.feature.location.LocationSettingsViewModel
import org.biflok.android.feature.mailtriage.MailComposeKind
import org.biflok.android.feature.mailtriage.MailComposeScreen
import org.biflok.android.feature.mailtriage.MailComposeViewModel
import org.biflok.android.feature.mailtriage.MailMessageScreen
import org.biflok.android.feature.mailtriage.MailMessageViewModel
import org.biflok.android.feature.mailtriage.MailSentScreen
import org.biflok.android.feature.mailtriage.MailSentViewModel
import org.biflok.android.feature.mailtriage.MailTab
import org.biflok.android.feature.mailtriage.MailTriageActivityScreen
import org.biflok.android.feature.mailtriage.MailTriageActivityViewModel
import org.biflok.android.feature.mailtriage.MailTriageItemScreen
import org.biflok.android.feature.mailtriage.MailTriageItemViewModel
import org.biflok.android.feature.mailtriage.MailTriageOverviewScreen
import org.biflok.android.feature.mailtriage.MailTriageOverviewViewModel
import org.biflok.android.feature.mailtriage.MailTriageRepository
import org.biflok.android.feature.mailtriage.MailTriageSettingsScreen
import org.biflok.android.feature.mailtriage.MailTriageSettingsViewModel
import org.biflok.android.feature.mailtriage.MailboxScreen
import org.biflok.android.feature.mailtriage.MailboxViewModel
import org.biflok.android.feature.mailtriage.shareMailAttachment
import org.biflok.android.feature.me.MeRepository
import org.biflok.android.feature.me.MemoriesRouteScreen
import org.biflok.android.feature.me.MemoriesViewModel
import org.biflok.android.feature.me.RemindersRouteScreen
import org.biflok.android.feature.me.RemindersViewModel
import org.biflok.android.feature.messages.ConversationRouteScreen
import org.biflok.android.feature.messages.ConversationViewModel
import org.biflok.android.feature.messages.InboxRouteScreen
import org.biflok.android.feature.messages.InboxViewModel
import org.biflok.android.feature.messages.MessagesEvents
import org.biflok.android.feature.messages.MessagesRepository
import org.biflok.android.feature.messages.MessagesShortcutRoute
import org.biflok.android.feature.messages.UnreadMessagesViewModel
import org.biflok.android.feature.pets.PetDetailRouteScreen
import org.biflok.android.feature.pets.PetDetailViewModel
import org.biflok.android.feature.pets.PetsRepository
import org.biflok.android.feature.pets.PetsRouteScreen
import org.biflok.android.feature.pets.PetsViewModel
import org.biflok.android.feature.research.ResearchEvents
import org.biflok.android.feature.research.ResearchListRouteScreen
import org.biflok.android.feature.research.ResearchListViewModel
import org.biflok.android.feature.research.ResearchReportRouteScreen
import org.biflok.android.feature.research.ResearchReportViewModel
import org.biflok.android.feature.research.ResearchRepository
import org.biflok.android.feature.settings.AboutScreen
import org.biflok.android.feature.settings.AboutViewModel
import org.biflok.android.feature.settings.SettingsRepository
import org.biflok.android.feature.settings.SettingsScreen
import org.biflok.android.feature.settings.SettingsViewModel
import org.biflok.android.feature.teams.TeamDetailRouteScreen
import org.biflok.android.feature.teams.TeamDetailViewModel
import org.biflok.android.feature.teams.TeamRunRouteScreen
import org.biflok.android.feature.teams.TeamRunViewModel
import org.biflok.android.feature.teams.TeamsRepository
import org.biflok.android.feature.teams.TeamsRouteScreen
import org.biflok.android.feature.teams.TeamsViewModel
import org.biflok.android.feature.today.BoardActions
import org.biflok.android.feature.today.FeedRepository
import org.biflok.android.feature.today.OverviewBoardRepository
import org.biflok.android.feature.today.OverviewBoardViewModel
import org.biflok.android.feature.today.TodayQuickAction
import org.biflok.android.feature.today.TodayRepository
import org.biflok.android.feature.today.TodayScreen
import org.biflok.android.feature.today.TodayViewModel
import org.biflok.android.feature.turns.TurnDetailActions
import org.biflok.android.feature.turns.TurnDetailScreen
import org.biflok.android.feature.turns.TurnDetailViewModel
import org.biflok.android.feature.turns.TurnSearchActions
import org.biflok.android.feature.turns.TurnsRepository
import org.biflok.android.feature.turns.TurnsScreen
import org.biflok.android.feature.turns.TurnsViewModel
import java.time.LocalDate

/** Set on the turn list's entry by a turn's page that changed its mark or label. */
private const val CHANGED_TURN = "changed_turn"

/**
 * The screen name the top bar shows on a pushed screen; null on the bar's tabs, which show the brand.
 * Empty for screens that open with their own large headline, so the name is not said twice.
 */
internal fun screenTitleFor(
    destination: NavDestination?,
    tabs: List<BottomTab> = BottomTab.DEFAULT,
): String? =
    when {
        destination == null -> null
        (tabs + BottomTab.More).any { destination.hasRoute(it.route::class) } -> null
        destination.hasRoute<TurnsRoute>() -> ""
        destination.hasRoute<TurnDetailRoute>() -> "Turn"
        destination.hasRoute<DesktopRemoteRoute>() -> "Remote desktop"
        destination.hasRoute<BoardForumsRoute>() -> "Board"
        destination.hasRoute<BoardThreadListRoute>() -> "Board"
        destination.hasRoute<BoardThreadRoute>() -> "Thread"
        destination.hasRoute<BoardMessagesRoute>() -> ""
        destination.hasRoute<BoardConversationRoute>() -> "Messages"
        destination.hasRoute<ResearchListRoute>() -> ""
        destination.hasRoute<ResearchReportRoute>() -> "Report"
        destination.hasRoute<TeamsRoute>() -> ""
        destination.hasRoute<TeamDetailRoute>() -> "Team"
        destination.hasRoute<TeamRunRoute>() -> "Team run"
        destination.hasRoute<BeeDetailRoute>() -> "Bee"
        destination.hasRoute<RunDetailRoute>() -> "Run"
        destination.hasRoute<AutomationsRoute>() -> ""
        destination.hasRoute<AutomationDetailRoute>() -> "Automation"
        destination.hasRoute<MailTriageRoute>() -> ""
        destination.hasRoute<MailboxRoute>() -> ""
        destination.hasRoute<MailMessageRoute>() -> ""
        destination.hasRoute<MailComposeRoute>() -> ""
        destination.hasRoute<MailSentRoute>() -> ""
        destination.hasRoute<MailTriageActivityRoute>() -> "Mail activity"
        destination.hasRoute<MailTriageItemRoute>() -> ""
        destination.hasRoute<MailTriageSettingsRoute>() -> ""
        destination.hasRoute<HealthRoute>() -> ""
        destination.hasRoute<CalendarRoute>() -> ""
        destination.hasRoute<CalendarSettingsRoute>() -> "Calendar settings"
        destination.hasRoute<HealthChatRoute>() -> "Hale"
        destination.hasRoute<HealthEntriesRoute>() -> "Entries"
        destination.hasRoute<HealthDataRoute>() -> "My data"
        destination.hasRoute<HealthRoutinesRoute>() -> "Routines"
        destination.hasRoute<PetsRoute>() -> ""
        destination.hasRoute<PetDetailRoute>() -> "Pet"
        destination.hasRoute<FindMyRoute>() -> ""
        destination.hasRoute<LocationSharingRoute>() -> ""
        destination.hasRoute<RemindersRoute>() -> ""
        destination.hasRoute<MemoriesRoute>() -> ""
        destination.hasRoute<ProfileRoute>() -> "Profile"
        destination.hasRoute<SettingsRoute>() -> ""
        destination.hasRoute<AboutRoute>() -> ""
        else -> null
    }

/**
 * The Mail screen's top tabs (04 §4.6): Mailbox · Postmaster · Activity · Sent · Settings. The
 * overview, activity and settings screens stay and are reached from these tabs; each tab pushes
 * its route with launchSingleTop, so Back walks back through the tabs visited.
 */
private fun navigateToMailTab(
    navController: NavHostController,
    tab: MailTab,
) {
    when (tab) {
        MailTab.Mailbox -> navController.navigate(MailboxRoute) { launchSingleTop = true }
        MailTab.Postmaster -> navController.navigate(MailTriageRoute) { launchSingleTop = true }
        MailTab.Activity -> navController.navigate(MailTriageActivityRoute()) { launchSingleTop = true }
        MailTab.Sent -> navController.navigate(MailSentRoute) { launchSingleTop = true }
        MailTab.Settings -> navController.navigate(MailTriageSettingsRoute()) { launchSingleTop = true }
    }
}

/**
 * The Mail tab's own screens (04 §4.6): the mailbox, one message, compose, Ask Postmaster, the
 * Sent list and the Postmaster overview, activity, item and settings screens.
 */
private fun isMailScreen(destination: NavDestination?): Boolean {
    if (destination == null) return false
    return destination.hasRoute<MailboxRoute>() ||
        destination.hasRoute<MailMessageRoute>() ||
        destination.hasRoute<MailComposeRoute>() ||
        destination.hasRoute<MailSentRoute>() ||
        destination.hasRoute<MailTriageRoute>() ||
        destination.hasRoute<MailTriageActivityRoute>() ||
        destination.hasRoute<MailTriageItemRoute>() ||
        destination.hasRoute<MailTriageSettingsRoute>()
}

@Composable
fun BiflokBottomBar(
    currentDestination: NavDestination?,
    onSelect: (BottomTab) -> Unit,
    tabs: List<BottomTab> = BottomTab.DEFAULT,
    modifier: Modifier = Modifier,
) {
    val c = LocalBiflokColors.current
    Column(modifier = modifier) {
        HorizontalDivider(color = c.line, thickness = 1.dp)
        NavigationBar(
            containerColor = MaterialTheme.colorScheme.surfaceContainerLow,
            tonalElevation = 0.dp,
        ) {
            (tabs + BottomTab.More).forEach { tab ->
                // The Mail tab stays selected on every Mail screen (04 §4.6, isMailScreen).
                val selected =
                    currentDestination?.hasRoute(tab.route::class) == true ||
                        (tab == BottomTab.MailTriage && isMailScreen(currentDestination))
                NavigationBarItem(
                    selected = selected,
                    onClick = { onSelect(tab) },
                    icon = {
                        Icon(
                            imageVector = if (selected) tab.selectedIcon else tab.icon,
                            contentDescription = tab.label,
                        )
                    },
                    label = { Text(tab.label, style = MaterialTheme.typography.labelMedium) },
                    alwaysShowLabel = true,
                    colors =
                        NavigationBarItemDefaults.colors(
                            selectedIconColor = MaterialTheme.colorScheme.onPrimary,
                            selectedTextColor = MaterialTheme.colorScheme.primary,
                            indicatorColor = MaterialTheme.colorScheme.primary,
                            unselectedIconColor = c.faint,
                            unselectedTextColor = c.faint,
                        ),
                )
            }
        }
    }
}

fun consoleUrl(serverUrl: String): String {
    val trimmed = serverUrl.trim().trimEnd('/')
    val base =
        when {
            trimmed.isEmpty() -> ApiClient.DEFAULT_SERVER_URL
            trimmed.endsWith("/admin/api") -> trimmed.removeSuffix("/admin/api")
            else -> trimmed
        }
    return "$base/"
}

fun consoleIntent(url: String): Intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))

fun openConsoleInBrowser(
    context: Context,
    url: String,
) {
    val intent = consoleIntent(url)
    if (context !is Activity) {
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    }
    context.startActivity(intent)
}

/** A line under each screen's name in the More grid. */
private val BottomTab.blurb: String
    get() =
        when (this) {
            BottomTab.Today -> "Your day at a glance"
            BottomTab.Chat -> "Ask Biflok"
            BottomTab.Desktop -> "Your PCs"
            BottomTab.Hive -> "Bees and runs"
            BottomTab.Turns -> "Recent turns"
            BottomTab.Board -> "Threads and posts"
            BottomTab.Research -> "Ask for a report"
            BottomTab.Teams -> "Bees working together"
            BottomTab.Automations -> "Run, pause, resume"
            BottomTab.MailTriage -> "Read, write and send mail"
            BottomTab.Calendar -> "Plan your days, with help"
            BottomTab.Pets -> "Chat with the pets"
            BottomTab.FindMy -> "Where your people are"
            BottomTab.Reminders -> "Set, snooze, pause"
            BottomTab.Memories -> "What Biflok knows"
            BottomTab.Settings -> "Account and app"
            BottomTab.More -> ""
        }

@Composable
fun MoreMenuScreen(
    serverUrl: String,
    onNavigate: (Any) -> Unit,
    onOpenConsole: (String) -> Unit,
    items: List<BottomTab>,
    modifier: Modifier = Modifier,
) {
    val c = LocalBiflokColors.current
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 8.dp)
                .testTag("more_menu"),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(modifier = Modifier.padding(horizontal = 4.dp, vertical = 8.dp)) {
            Eyebrow("The hive")
            Text(text = "More", style = MaterialTheme.typography.headlineMedium)
        }
        items.chunked(2).forEach { pair ->
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                pair.forEach { item ->
                    HiveCard(
                        modifier = Modifier.weight(1f),
                        onClick = { onNavigate(item.route) },
                        contentPadding = 14.dp,
                    ) {
                        HexIcon(icon = item.icon, size = 40.dp)
                        Column {
                            Text(text = item.label, style = MaterialTheme.typography.titleSmall)
                            Text(
                                text = item.blurb,
                                style = MaterialTheme.typography.bodySmall,
                                color = c.faint,
                                maxLines = 1,
                            )
                        }
                    }
                }
                if (pair.size == 1) Spacer(Modifier.weight(1f))
            }
        }
        HiveCard(
            onClick = { onOpenConsole(consoleUrl(serverUrl)) },
            contentPadding = 14.dp,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                HexIcon(icon = Icons.Outlined.OpenInBrowser, size = 40.dp, tint = c.info)
                Column(modifier = Modifier.weight(1f)) {
                    Text(text = "Open console in browser", style = MaterialTheme.typography.titleSmall)
                    Text(
                        text = "Everything else lives in the web console",
                        style = MaterialTheme.typography.bodySmall,
                        color = c.faint,
                    )
                }
                Icon(
                    imageVector = Icons.AutoMirrored.Outlined.OpenInNew,
                    contentDescription = null,
                    tint = c.faint,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
        Spacer(Modifier.height(8.dp))
    }
}

@Composable
private fun AccountBadge(name: String?) {
    val initial =
        name
            ?.trim()
            ?.firstOrNull()
            ?.uppercaseChar()
            ?.toString() ?: "?"
    Box(
        modifier =
            Modifier
                .size(34.dp)
                .clip(CircleShape)
                .background(MaterialTheme.colorScheme.primaryContainer)
                .border(1.5.dp, goldEdgeBrush(), CircleShape)
                .semantics { contentDescription = "Account menu" },
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = initial,
            style = MaterialTheme.typography.titleSmall,
            color = MaterialTheme.colorScheme.primary,
        )
    }
}

@Composable
private fun AccountMenu(
    expanded: Boolean,
    name: String?,
    role: String?,
    onDismiss: () -> Unit,
    onSettings: () -> Unit,
    onSignOut: () -> Unit,
) {
    DropdownMenu(
        expanded = expanded,
        onDismissRequest = onDismiss,
        shape = MaterialTheme.shapes.medium,
        containerColor = MaterialTheme.colorScheme.surfaceContainerHigh,
    ) {
        DropdownMenuItem(
            text = {
                Column {
                    Text(
                        text = name ?: "Not signed in",
                        style = MaterialTheme.typography.titleSmall,
                    )
                    Text(
                        text = role ?: "Role not loaded",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            },
            onClick = {},
            enabled = false,
        )
        HorizontalDivider(color = LocalBiflokColors.current.line)
        DropdownMenuItem(
            text = { Text("Settings") },
            leadingIcon = { Icon(imageVector = Icons.Outlined.Settings, contentDescription = null) },
            onClick = onSettings,
        )
        DropdownMenuItem(
            text = { Text("Sign out") },
            leadingIcon = { Icon(imageVector = Icons.AutoMirrored.Outlined.Logout, contentDescription = null) },
            onClick = onSignOut,
        )
    }
}

@Composable
private fun rememberAppContainer(): AppContainer {
    val context = LocalContext.current
    return remember(context) { (context.applicationContext as BiflokApp).container }
}

/** Private messages, one tap away on every screen. Keyed by account so a count never outlives a sign-out. */
@Composable
private fun TopBarMessages(
    serverUrl: String,
    account: String?,
    screen: Any?,
    onOpen: () -> Unit,
) {
    val container = rememberAppContainer()
    val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
    val factory =
        remember(apiClient) {
            UnreadMessagesViewModel.factory(MessagesRepository(apiClient), MessagesEvents(apiClient))
        }
    val vm: UnreadMessagesViewModel = viewModel(key = "unread_messages_${serverUrl}_$account", factory = factory)
    MessagesShortcutRoute(viewModel = vm, screen = screen, onOpen = onOpen)
}

@Composable
private fun InvalidRouteScreen(
    message: String,
    onBack: () -> Unit,
) {
    Box(
        modifier = Modifier.fillMaxSize(),
        contentAlignment = Alignment.Center,
    ) {
        ErrorState(
            message = message,
            onRetry = onBack,
            retryLabel = "Back",
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

@Composable
private fun SettingsRouteContent(
    serverUrl: String,
    onOpenAbout: () -> Unit,
    onOpenConsole: ((String) -> Unit)?,
    onOpenLocationSharing: (() -> Unit)? = null,
) {
    val container = rememberAppContainer()
    val factory =
        remember(container, serverUrl) {
            SettingsViewModel.factory(
                settings = container.appSettings,
                repository = SettingsRepository.create { container.apiClientFor(serverUrl) },
                sessionState = container.sessionRepository.state,
            )
        }
    val vm: SettingsViewModel = viewModel(key = "settings_$serverUrl", factory = factory)
    val state by vm.uiState.collectAsState()
    SettingsScreen(
        state = state,
        onServerUrlChange = vm::onServerUrlChange,
        onSaveServerUrl = vm::saveServerUrl,
        onAppLockChange = vm::setAppLockEnabled,
        onWidgetDetailsChange = vm::setWidgetDetails,
        onNotificationTogglesChange = vm::setNotificationToggles,
        onPollIntervalChange = vm::setPollIntervalMinutes,
        onRetryAccount = vm::retryAccount,
        onDisplayNameChange = vm::onDisplayNameChange,
        onLanguageChange = vm::onLanguageChange,
        onSaveProfile = vm::saveProfile,
        onPrefLanguageChange = vm::onPrefLanguageChange,
        onPrefUnitsChange = vm::onPrefUnitsChange,
        onSavePreferences = vm::savePreferences,
        onAssistantChoiceChange = vm::onAssistantChoiceChange,
        onSaveAssistant = vm::saveAssistant,
        onRetryDesktop = vm::retryDesktop,
        onDesktopRemoteEnabledChange = vm::onDesktopRemoteEnabledChange,
        onDesktopMaxStepsChange = vm::onDesktopMaxStepsChange,
        onRequestDesktopSave = vm::requestDesktopSave,
        onConfirmDesktopSave = vm::confirmDesktopSave,
        onCancelDesktopSave = vm::cancelDesktopSave,
        onOpenAbout = onOpenAbout,
        onOpenConsole = onOpenConsole,
        onBottomTabsChange = vm::setBottomTabs,
        onOpenLocationSharing = onOpenLocationSharing,
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BiflokNavHost(
    navController: NavHostController = rememberNavController(),
    serverUrl: String = ApiClient.DEFAULT_SERVER_URL,
    accountName: String? = null,
    accountRole: String? = null,
    onSignOut: () -> Unit = {},
    onOpenConsole: ((String) -> Unit)? = null,
    startDestination: Any = TodayRoute,
    bottomTabs: List<BottomTab> = BottomTab.DEFAULT,
    reachabilityState: ReachabilityState = ReachabilityState.Online,
    onOpenWireGuard: () -> Unit = {},
    onRetryReachability: () -> Unit = {},
    authViewModel: AuthViewModel? = null,
    deepLink: String? = null,
    onDeepLinkConsumed: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val backStackEntry by navController.currentBackStackEntryAsState()
    val currentDestination = backStackEntry?.destination
    val context = LocalContext.current
    var accountMenuOpen by remember { mutableStateOf(false) }
    // A Today shortcut that opens its screen's "new" sheet once that screen is showing.
    var pendingQuickAction by remember { mutableStateOf<TodayQuickAction?>(null) }
    // The day and event picked on Today, for the calendar to open once it is showing.
    var pendingCalendarDay by remember { mutableStateOf<Pair<LocalDate, String?>?>(null) }
    val authState = authViewModel?.uiState?.collectAsState()?.value
    val signedInUser = authState?.signedIn
    val effectiveAccountName = signedInUser?.username ?: accountName
    val effectiveAccountRole = signedInUser?.role ?: accountRole
    val isAdmin =
        signedInUser?.isAdmin == true ||
            effectiveAccountRole.equals("admin", ignoreCase = true)
    val availableTabs = BottomTab.available(isAdmin)
    val shownTabs = bottomTabs.filter { it in availableTabs }

    // Some links also say what to do on their page: the day to show, or the "new" sheet to open.
    fun openedBy(link: String): Any {
        calendarDayIn(link)?.let { pendingCalendarDay = it to null }
        newSheetIn(link)?.let { pendingQuickAction = it }
        return deepLinkRouteFor(link)
    }
    var handledDeepLink by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(authViewModel, signedInUser, currentDestination, deepLink) {
        if (deepLink.isNullOrBlank()) handledDeepLink = null
        val destination = currentDestination ?: return@LaunchedEffect
        if (authViewModel != null) {
            if (signedInUser == null) {
                if (!destination.hasRoute<SignInRoute>()) {
                    navController.navigate(SignInRoute) {
                        popUpTo(navController.graph.id) { inclusive = true }
                        launchSingleTop = true
                    }
                }
                return@LaunchedEffect
            }
            val pendingDeepLink = deepLink?.takeIf { it.isNotBlank() && it != handledDeepLink }
            if (destination.hasRoute<SignInRoute>()) {
                val target = pendingDeepLink?.let(::openedBy) ?: TodayRoute
                if (pendingDeepLink != null) {
                    handledDeepLink = pendingDeepLink
                    onDeepLinkConsumed()
                }
                navController.navigate(target) {
                    popUpTo(navController.graph.id) { inclusive = true }
                    launchSingleTop = true
                }
                return@LaunchedEffect
            }
            if (pendingDeepLink != null) {
                handledDeepLink = pendingDeepLink
                onDeepLinkConsumed()
                navController.navigate(openedBy(pendingDeepLink)) { launchSingleTop = true }
            }
        } else {
            val pendingDeepLink = deepLink?.takeIf { it.isNotBlank() && it != handledDeepLink }
            if (pendingDeepLink != null && !destination.hasRoute<SignInRoute>()) {
                handledDeepLink = pendingDeepLink
                onDeepLinkConsumed()
                navController.navigate(openedBy(pendingDeepLink)) { launchSingleTop = true }
            }
        }
    }

    val onSignInDestination = currentDestination?.hasRoute<SignInRoute>() == true
    val onMessages =
        currentDestination?.let { it.hasRoute<BoardMessagesRoute>() || it.hasRoute<BoardConversationRoute>() } == true
    val biflokColors = LocalBiflokColors.current
    Scaffold(
        modifier =
            modifier
                .honeyGlow(MaterialTheme.colorScheme.primary.copy(alpha = if (biflokColors.isDark) 0.09f else 0.07f))
                .honeycombBackground(
                    color = MaterialTheme.colorScheme.primary.copy(alpha = if (biflokColors.isDark) 0.035f else 0.05f),
                ),
        containerColor = Color.Transparent,
        contentColor = MaterialTheme.colorScheme.onBackground,
        topBar = {
            Column(modifier = Modifier.statusBarsPadding()) {
                OfflineBanner(
                    visible = reachabilityState != ReachabilityState.Online,
                    onOpenWireGuard = onOpenWireGuard,
                    onRetry = onRetryReachability,
                )
                if (!onSignInDestination) {
                    val pushedTitle = screenTitleFor(currentDestination, shownTabs)
                    TopAppBar(
                        navigationIcon = {
                            if (pushedTitle != null) {
                                IconButton(onClick = { navController.navigateUp() }) {
                                    Icon(
                                        imageVector = Icons.AutoMirrored.Outlined.ArrowBack,
                                        contentDescription = "Back",
                                    )
                                }
                            }
                        },
                        title = {
                            if (pushedTitle != null) {
                                if (pushedTitle.isNotEmpty()) Text(pushedTitle, style = MaterialTheme.typography.titleLarge)
                            } else {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                                ) {
                                    BiflokMark(size = 30.dp)
                                    Text(
                                        "Biflok",
                                        style = MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.ExtraBold),
                                    )
                                }
                            }
                        },
                        colors =
                            TopAppBarDefaults.topAppBarColors(
                                containerColor = Color.Transparent,
                                scrolledContainerColor = Color.Transparent,
                            ),
                        windowInsets = WindowInsets(0, 0, 0, 0),
                        actions = {
                            // Nothing is read from the server before sign-in, not even in the frame before the redirect.
                            if (!onMessages && (authViewModel == null || signedInUser != null)) {
                                TopBarMessages(
                                    serverUrl = serverUrl,
                                    account = effectiveAccountName,
                                    screen = backStackEntry?.id,
                                    onOpen = { navController.navigate(BoardMessagesRoute()) { launchSingleTop = true } },
                                )
                            }
                            Box {
                                IconButton(onClick = { accountMenuOpen = true }) {
                                    AccountBadge(name = effectiveAccountName)
                                }
                                AccountMenu(
                                    expanded = accountMenuOpen,
                                    name = effectiveAccountName,
                                    role = effectiveAccountRole,
                                    onDismiss = { accountMenuOpen = false },
                                    onSettings = {
                                        accountMenuOpen = false
                                        navController.navigate(SettingsRoute) { launchSingleTop = true }
                                    },
                                    onSignOut = {
                                        accountMenuOpen = false
                                        onSignOut()
                                    },
                                )
                            }
                        },
                    )
                }
            }
        },
        bottomBar = {
            if (!onSignInDestination) {
                BiflokBottomBar(
                    currentDestination = currentDestination,
                    tabs = shownTabs,
                    onSelect = { tab ->
                        navController.navigate(tab.route) {
                            popUpTo(navController.graph.findStartDestination().id)
                            launchSingleTop = true
                        }
                    },
                )
            }
        },
    ) { innerPadding ->
        NavHost(
            navController = navController,
            startDestination = startDestination,
            // consumeWindowInsets tells screens that use imePadding() the bottom bar's space is already
            // taken, so the keyboard pushes their input up by the keyboard's height and not that plus the bar.
            modifier = Modifier.fillMaxSize().padding(innerPadding).consumeWindowInsets(innerPadding),
        ) {
            // region feature:auth
            composable<SignInRoute> {
                val vm =
                    authViewModel
                        ?: run {
                            val context = LocalContext.current
                            val container =
                                remember(context) {
                                    (context.applicationContext as BiflokApp).container
                                }
                            viewModel<AuthViewModel>(
                                factory = AuthViewModel.factory(container = container),
                            )
                        }
                val state by vm.uiState.collectAsState()
                if (authViewModel == null) {
                    LaunchedEffect(state.signedIn) {
                        if (state.signedIn != null) {
                            navController.navigate(TodayRoute) {
                                popUpTo(SignInRoute) { inclusive = true }
                                launchSingleTop = true
                            }
                        }
                    }
                }
                SignInScreen(
                    state = state,
                    onServerUrlChange = vm::onServerUrlChange,
                    onUsernameChange = vm::onUsernameChange,
                    onPasswordChange = vm::onPasswordChange,
                    onTogglePasswordVisibility = vm::togglePasswordVisibility,
                    onSignIn = vm::signIn,
                )
            }
            // endregion

            // region feature:today
            composable<TodayRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        val apiClient = container.apiClientFor(serverUrl)
                        val feedRepository =
                            FeedRepository(
                                clientFor = { apiClient },
                                cursorStore = container.feedCursorStore,
                            )
                        val todayRepository =
                            TodayRepository(
                                clientFor = { apiClient },
                                feedSource = feedRepository,
                            )
                        TodayViewModel.factory(todayRepository)
                    }
                val vm: TodayViewModel = viewModel(key = "today_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                val role = effectiveAccountRole
                LaunchedEffect(vm, role) { vm.ensureLoaded(role) }
                val boardFactory =
                    remember(container, serverUrl) {
                        OverviewBoardViewModel.factory(OverviewBoardRepository(container.apiClientFor(serverUrl)))
                    }
                val boardVm: OverviewBoardViewModel = viewModel(key = "today_board_$serverUrl", factory = boardFactory)
                val board by boardVm.uiState.collectAsState()
                val lifecycleOwner = LocalLifecycleOwner.current
                LaunchedEffect(boardVm, lifecycleOwner) {
                    lifecycleOwner.repeatOnLifecycle(Lifecycle.State.RESUMED) {
                        while (true) {
                            boardVm.refresh()
                            delay(OverviewBoardViewModel.REFRESH_MILLIS)
                        }
                    }
                }
                TodayScreen(
                    state = state,
                    board = board,
                    serverOrigin = serverOrigin(serverUrl),
                    boardActions =
                        BoardActions(
                            onRetry = boardVm::refresh,
                            onOpenBee = { id -> navController.navigate(BeeDetailRoute(id)) { launchSingleTop = true } },
                            onOpenMailbox = { navController.navigate(MailboxRoute) { launchSingleTop = true } },
                            onOpenMail = { mail ->
                                val accountId = mail.accountId
                                val uid = mail.item.uid
                                val route: Any =
                                    if (accountId != null && uid != null) {
                                        MailMessageRoute(accountId, uid, mail.folder)
                                    } else {
                                        MailTriageItemRoute(mail.item.id)
                                    }
                                navController.navigate(route) { launchSingleTop = true }
                            },
                            onReviewMail = { navController.navigate(MailTriageRoute) { launchSingleTop = true } },
                            onSetUpMail = { navController.navigate(MailTriageSettingsRoute()) { launchSingleTop = true } },
                            onOpenCalendar = { day, event ->
                                pendingCalendarDay = day?.let { it to event?.let(::eventKey) }
                                navController.navigate(CalendarRoute) { launchSingleTop = true }
                            },
                            onOpenResearchList = { navController.navigate(ResearchListRoute) { launchSingleTop = true } },
                            onOpenResearch = { id ->
                                navController.navigate(ResearchReportRoute(id.toString())) { launchSingleTop = true }
                            },
                            onOpenTeams = { navController.navigate(TeamsRoute) { launchSingleTop = true } },
                            onOpenTeamRun = { id -> navController.navigate(TeamRunRoute(id.toString())) { launchSingleTop = true } },
                        ),
                    onRefresh = {
                        vm.refresh(role)
                        boardVm.refresh()
                    },
                    onRetry = {
                        vm.retry(role)
                        boardVm.refresh()
                    },
                    onOpenDeepLink = { uri ->
                        navController.navigate(deepLinkRouteFor(uri)) { launchSingleTop = true }
                    },
                    onQuickAction = { action ->
                        when (action) {
                            TodayQuickAction.Ask ->
                                navController.navigate(ChatRoute) {
                                    popUpTo(navController.graph.findStartDestination().id)
                                    launchSingleTop = true
                                }
                            TodayQuickAction.Remind -> {
                                pendingQuickAction = action
                                navController.navigate(RemindersRoute) { launchSingleTop = true }
                            }
                            TodayQuickAction.Remember -> {
                                pendingQuickAction = action
                                navController.navigate(MemoriesRoute) { launchSingleTop = true }
                            }
                            TodayQuickAction.Research -> {
                                pendingQuickAction = action
                                navController.navigate(ResearchListRoute) { launchSingleTop = true }
                            }
                        }
                    },
                    onOpenHive = {
                        navController.navigate(HiveRoute) {
                            popUpTo(navController.graph.findStartDestination().id)
                            launchSingleTop = true
                        }
                    },
                    onOpenReminders = { navController.navigate(RemindersRoute) { launchSingleTop = true } },
                    onOpenDesktop = {
                        navController.navigate(DesktopRoute) {
                            popUpTo(navController.graph.findStartDestination().id)
                            launchSingleTop = true
                        }
                    },
                )
            }
            // endregion

            // region feature:chat
            composable<ChatRoute> {
                ChatScreen()
            }
            // endregion

            // region feature:desktop
            composable<DesktopRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        val repository = DesktopRepository(container.apiClientFor(serverUrl))
                        DesktopListViewModel.factory(
                            load = repository::live,
                            link = container.remoteLinkFor(serverUrl),
                        )
                    }
                val vm: DesktopListViewModel = viewModel(key = "desktop_list_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                DesktopListScreen(
                    state = state,
                    onRefresh = vm::refresh,
                    onOpen = { id -> navController.navigate(DesktopRemoteRoute(id)) },
                )
            }
            composable<DesktopRemoteRoute> { entry ->
                val route = entry.toRoute<DesktopRemoteRoute>()
                val container = rememberAppContainer()
                val appContext = LocalContext.current.applicationContext
                val factory =
                    remember(container, serverUrl, route.session) {
                        DesktopRemoteViewModel.factory(
                            link = container.remoteLinkFor(serverUrl),
                            sessionId = route.session,
                            toggles = DesktopToggleStore.InSettings(container.appSettings),
                            onPhoneTurnStarted = { session -> RemoteTurnService.start(appContext, session) },
                        )
                    }
                val vm: DesktopRemoteViewModel =
                    viewModel(key = "desktop_remote_${route.session}_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                val frame by vm.frame.collectAsState()
                // The PC screen refreshes itself while this screen is in front, and stops behind.
                LifecycleResumeEffect(vm) {
                    vm.setLiveView(true)
                    onPauseOrDispose { vm.setLiveView(false) }
                }
                SecureWindow {
                    DesktopRemoteScreen(
                        state = state,
                        frame = frame,
                        actions =
                            DesktopRemoteActions(
                                onComposerChange = vm::onComposerChange,
                                onSend = vm::sendOrStop,
                                onStop = vm::stop,
                                onLetItDrive = vm::setLetItDrive,
                                onWatch = vm::setWatching,
                                onConfirm = vm::confirm,
                                onAnswerChange = vm::onAnswerChange,
                                onSendAnswer = vm::sendAnswer,
                                onRefreshFrame = vm::refreshFrame,
                                onReconnect = vm::reconnect,
                            ),
                    )
                }
            }
            // endregion

            // region feature:hive
            composable<HiveRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { HiveRepository(apiClient) }
                val factory =
                    remember(repository, isAdmin, effectiveAccountName) {
                        HiveViewModel.factory(repository, isAdmin, effectiveAccountName)
                    }
                val vm: HiveViewModel =
                    viewModel(
                        key = "hive_${serverUrl}_${isAdmin}_${effectiveAccountName.orEmpty()}",
                        factory = factory,
                    )
                val state by vm.uiState.collectAsState()
                val eventsClient = remember(container, serverUrl) { container.eventsClientFor(serverUrl) }
                HiveScreen(
                    state = state,
                    isAdmin = isAdmin,
                    onRefresh = vm::refresh,
                    onFilterChange = vm::selectFilter,
                    onPauseAll = vm::pauseAll,
                    onBeeClick = { id -> navController.navigate(BeeDetailRoute(id)) },
                    serverUrl = serverUrl,
                    eventsClient = eventsClient,
                    onAutomationClick = { id -> navController.navigate(AutomationDetailRoute(id.toString())) },
                )
            }
            composable<BeeDetailRoute> { entry ->
                val route = entry.toRoute<BeeDetailRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { HiveRepository(apiClient) }
                val factory =
                    remember(repository, route.id) {
                        BeeDetailViewModel.factory(repository, route.id)
                    }
                val vm: BeeDetailViewModel =
                    viewModel(key = "bee_${route.id}_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                val context = LocalContext.current
                val openConsole = onOpenConsole ?: { url -> openConsoleInBrowser(context, url) }
                BeeDetailScreen(
                    state = state,
                    onTabSelected = vm::selectTab,
                    onRetry = vm::retry,
                    onRetryTab = vm::retryTab,
                    onLoadMoreRuns = vm::loadMoreRuns,
                    onOpenRun = { runId -> navController.navigate(RunDetailRoute(runId.toString())) },
                    onEditInConsole = { openConsole(consoleUrl(serverUrl)) },
                    serverOrigin = serverOrigin(serverUrl),
                )
            }
            composable<RunDetailRoute> { entry ->
                val route = entry.toRoute<RunDetailRoute>()
                val runId = route.id.toLongOrNull()
                if (runId == null) {
                    InvalidRouteScreen(
                        message = "Run not found.",
                        onBack = { navController.popBackStack() },
                    )
                } else {
                    val container = rememberAppContainer()
                    val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                    val repository = remember(apiClient) { HiveRepository(apiClient) }
                    val factory =
                        remember(repository, runId) {
                            RunDetailViewModel.factory(repository, runId)
                        }
                    val vm: RunDetailViewModel =
                        viewModel(key = "run_${runId}_$serverUrl", factory = factory)
                    val state by vm.uiState.collectAsState()
                    RunDetailScreen(
                        state = state,
                        onRetry = vm::retry,
                    )
                }
            }
            // endregion

            // region feature:board
            composable<BoardForumsRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient, isAdmin) { BoardRepository(apiClient, isAdmin) }
                val events = remember(apiClient) { BoardEvents(apiClient) }
                val messages = remember(apiClient) { MessagesRepository(apiClient) }
                val messageEvents = remember(apiClient) { MessagesEvents(apiClient) }
                val factory =
                    remember(repository, events, messages, messageEvents) {
                        ForumsViewModel.factory(
                            repository,
                            events,
                            unreadMessages = messages::unreadCount,
                            messageEvents = messageEvents,
                        )
                    }
                val vm: ForumsViewModel =
                    viewModel(key = "board_forums_${serverUrl}_$isAdmin", factory = factory)
                ForumsRouteScreen(
                    viewModel = vm,
                    onOpenForum = { slug -> navController.navigate(BoardThreadListRoute(slug)) },
                    onOpenMessages = { navController.navigate(BoardMessagesRoute()) },
                )
            }
            composable<BoardThreadListRoute> { entry ->
                val route = entry.toRoute<BoardThreadListRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient, isAdmin) { BoardRepository(apiClient, isAdmin) }
                val events = remember(apiClient) { BoardEvents(apiClient) }
                val factory =
                    remember(route.forum, repository, events) {
                        ThreadListViewModel.factory(route.forum, repository, events)
                    }
                val vm: ThreadListViewModel =
                    viewModel(
                        key = "board_threads_${route.forum}_${serverUrl}_$isAdmin",
                        factory = factory,
                    )
                ThreadListRouteScreen(
                    viewModel = vm,
                    isAdmin = isAdmin,
                    onOpenThread = { id -> navController.navigate(BoardThreadRoute(id.toString())) },
                    onThreadCreated = { id -> navController.navigate(BoardThreadRoute(id.toString())) },
                )
            }
            composable<BoardThreadRoute> { entry ->
                val route = entry.toRoute<BoardThreadRoute>()
                val threadId = route.id.toIntOrNull()
                if (threadId == null) {
                    InvalidRouteScreen(
                        message = "Thread not found.",
                        onBack = { navController.popBackStack() },
                    )
                } else {
                    val container = rememberAppContainer()
                    val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                    val repository = remember(apiClient, isAdmin) { BoardRepository(apiClient, isAdmin) }
                    val events = remember(apiClient) { BoardEvents(apiClient) }
                    val factory =
                        remember(threadId, repository, events) {
                            ThreadViewModel.factory(threadId, repository, events)
                        }
                    val vm: ThreadViewModel =
                        viewModel(
                            key = "board_thread_${threadId}_${serverUrl}_$isAdmin",
                            factory = factory,
                        )
                    ThreadRouteScreen(
                        viewModel = vm,
                        isAdmin = isAdmin,
                    )
                }
            }
            composable<BoardMessagesRoute> { entry ->
                val route = entry.toRoute<BoardMessagesRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MessagesRepository(apiClient) }
                val events = remember(apiClient) { MessagesEvents(apiClient) }
                val factory = remember(repository, events) { InboxViewModel.factory(repository, events) }
                val vm: InboxViewModel = viewModel(key = "board_messages_$serverUrl", factory = factory)
                InboxRouteScreen(
                    viewModel = vm,
                    onOpenConversation = { id -> navController.navigate(BoardConversationRoute(id.toString())) },
                    composeTo = route.to,
                )
            }
            composable<BoardConversationRoute> { entry ->
                val route = entry.toRoute<BoardConversationRoute>()
                val conversationId = route.id.toIntOrNull()
                if (conversationId == null) {
                    InvalidRouteScreen(
                        message = "Conversation not found.",
                        onBack = { navController.popBackStack() },
                    )
                } else {
                    val container = rememberAppContainer()
                    val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                    val repository = remember(apiClient) { MessagesRepository(apiClient) }
                    val events = remember(apiClient) { MessagesEvents(apiClient) }
                    val factory =
                        remember(conversationId, repository, events) {
                            ConversationViewModel.factory(conversationId, repository, events)
                        }
                    val vm: ConversationViewModel =
                        viewModel(key = "board_conversation_${conversationId}_$serverUrl", factory = factory)
                    ConversationRouteScreen(
                        viewModel = vm,
                        onLeft = { navController.popBackStack() },
                    )
                }
            }
            // endregion

            // region feature:research
            composable<ResearchListRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient, isAdmin) { ResearchRepository(apiClient, isAdmin) }
                val events = remember(apiClient) { ResearchEvents(apiClient) }
                val factory =
                    remember(repository, events) {
                        ResearchListViewModel.factory(repository, events)
                    }
                val vm: ResearchListViewModel =
                    viewModel(key = "research_list_${serverUrl}_$isAdmin", factory = factory)
                val startNew = pendingQuickAction == TodayQuickAction.Research
                if (startNew) SideEffect { pendingQuickAction = null }
                ResearchListRouteScreen(
                    startWithNewSheet = startNew,
                    viewModel = vm,
                    onOpenReport = { id -> navController.navigate(ResearchReportRoute(id.toString())) },
                )
            }
            composable<ResearchReportRoute> { entry ->
                val route = entry.toRoute<ResearchReportRoute>()
                val reportId = route.id.toIntOrNull()
                if (reportId == null) {
                    InvalidRouteScreen(
                        message = "Report not found.",
                        onBack = { navController.popBackStack() },
                    )
                } else {
                    val container = rememberAppContainer()
                    val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                    val repository = remember(apiClient, isAdmin) { ResearchRepository(apiClient, isAdmin) }
                    val events = remember(apiClient) { ResearchEvents(apiClient) }
                    val factory =
                        remember(repository, reportId, events) {
                            ResearchReportViewModel.factory(repository, reportId, events)
                        }
                    val vm: ResearchReportViewModel =
                        viewModel(
                            key = "research_report_${reportId}_${serverUrl}_$isAdmin",
                            factory = factory,
                        )
                    ResearchReportRouteScreen(
                        viewModel = vm,
                        onDeleted = {
                            if (!navController.popBackStack()) {
                                navController.navigate(ResearchListRoute) { launchSingleTop = true }
                            }
                        },
                    )
                }
            }
            // endregion

            // region feature:teams
            composable<TeamsRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { TeamsRepository(apiClient) }
                val factory = remember(repository) { TeamsViewModel.factory(repository) }
                val vm: TeamsViewModel =
                    viewModel(key = "teams_$serverUrl", factory = factory)
                TeamsRouteScreen(
                    viewModel = vm,
                    onOpenTeam = { id -> navController.navigate(TeamDetailRoute(id)) },
                )
            }
            composable<TeamDetailRoute> { entry ->
                val route = entry.toRoute<TeamDetailRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { TeamsRepository(apiClient) }
                val factory =
                    remember(route.id, repository) {
                        TeamDetailViewModel.factory(route.id, repository)
                    }
                val vm: TeamDetailViewModel =
                    viewModel(key = "team_detail_${route.id}_$serverUrl", factory = factory)
                TeamDetailRouteScreen(
                    viewModel = vm,
                    onOpenRun = { runId -> navController.navigate(TeamRunRoute(runId.toString())) },
                )
            }
            composable<TeamRunRoute> { entry ->
                val route = entry.toRoute<TeamRunRoute>()
                val runId = route.id.toLongOrNull()
                if (runId == null) {
                    InvalidRouteScreen(
                        message = "Team run not found.",
                        onBack = { navController.popBackStack() },
                    )
                } else {
                    val container = rememberAppContainer()
                    val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                    val repository = remember(apiClient) { TeamsRepository(apiClient) }
                    val factory =
                        remember(repository, runId) {
                            TeamRunViewModel.factory(repository, runId)
                        }
                    val vm: TeamRunViewModel =
                        viewModel(key = "team_run_${runId}_$serverUrl", factory = factory)
                    TeamRunRouteScreen(viewModel = vm)
                }
            }
            // endregion

            // region feature:automations
            composable<AutomationsRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { AutomationsRepository(apiClient) }
                val factory = remember(repository) { AutomationsViewModel.factory(repository) }
                val vm: AutomationsViewModel =
                    viewModel(key = "automations_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                AutomationsScreen(
                    state = state,
                    onRefresh = vm::refresh,
                    onRetry = vm::retry,
                    onAutomationClick = { ref -> navController.navigate(AutomationDetailRoute(ref)) },
                    serverUrl = serverUrl,
                )
            }
            composable<AutomationDetailRoute> { entry ->
                val route = entry.toRoute<AutomationDetailRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { AutomationsRepository(apiClient) }
                val factory =
                    remember(repository, route.ref) {
                        AutomationDetailViewModel.factory(repository, route.ref)
                    }
                val vm: AutomationDetailViewModel =
                    viewModel(key = "automation_${route.ref}_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                val context = LocalContext.current
                val openConsole = onOpenConsole ?: { url -> openConsoleInBrowser(context, url) }
                AutomationDetailScreen(
                    state = state,
                    onRetry = vm::retry,
                    onRefresh = vm::refresh,
                    onAction = vm::perform,
                    onRunClick = { runId -> navController.navigate(RunDetailRoute(runId.toString())) },
                    onLoadMoreRuns = vm::loadMoreRuns,
                    onRetryRuns = vm::retryRuns,
                    serverUrl = serverUrl,
                    onEditInConsole = { openConsole(consoleUrl(serverUrl)) },
                )
            }
            // endregion

            // region feature:mailtriage
            composable<MailTriageRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val factory = remember(repository) { MailTriageOverviewViewModel.factory(repository) }
                val vm: MailTriageOverviewViewModel =
                    viewModel(key = "mailtriage_overview_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                MailTriageOverviewScreen(
                    state = state,
                    onSelectRange = vm::selectRange,
                    onRefresh = vm::refresh,
                    onRetry = vm::retry,
                    onOpenActivity = {
                        navController.navigate(MailTriageActivityRoute()) { launchSingleTop = true }
                    },
                    onOpenItem = { id ->
                        navController.navigate(MailTriageItemRoute(id)) { launchSingleTop = true }
                    },
                    onOpenSettings = {
                        navController.navigate(MailTriageSettingsRoute()) { launchSingleTop = true }
                    },
                    onSelectTab = { tab -> navigateToMailTab(navController, tab) },
                )
            }
            composable<MailboxRoute> { entry ->
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val factory = remember(repository, container) { MailboxViewModel.factory(repository, container.mailboxLocalCache) }
                val vm: MailboxViewModel =
                    viewModel(key = "mailbox_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                // A message the reader archived, junked, moved or deleted leaves the list here.
                val filed by entry.savedStateHandle.getStateFlow<String?>(MAIL_FILED_KEY, null).collectAsState()
                LaunchedEffect(filed) {
                    val value = filed ?: return@LaunchedEffect
                    val parts = value.split('\u0000')
                    if (parts.size == 3) vm.forgetFiled(parts[0].toLongOrNull() ?: -1L, parts[1], parts[2])
                    entry.savedStateHandle[MAIL_FILED_KEY] = null
                }
                MailboxScreen(
                    state = state,
                    notices = vm.notices,
                    onFile = vm::file,
                    onToggleRead = vm::toggleRead,
                    onConfirmDeleteForever = vm::confirmDeleteForever,
                    onCancelDeleteForever = vm::cancelDeleteForever,
                    onSelectAccount = vm::selectAccount,
                    onSelectFolder = vm::selectFolder,
                    onUnreadOnlyChange = vm::setUnreadOnly,
                    onRefresh = vm::refresh,
                    onRetry = vm::retry,
                    onLoadMore = vm::loadMore,
                    onRetryLoadMore = vm::retryLoadMore,
                    onOpenMessage = { accountId, uid, folder ->
                        navController.navigate(MailMessageRoute(accountId, uid, folder, vm.selectedFolderKind)) {
                            launchSingleTop = true
                        }
                    },
                    onSelectTab = { tab -> navigateToMailTab(navController, tab) },
                    onNewMail = { accountId ->
                        navController.navigate(MailComposeRoute(accountId, MailComposeKind.New.wire)) { launchSingleTop = true }
                    },
                    onSearchTextChange = vm::setSearchText,
                    onSubmitSearch = vm::submitSearch,
                )
            }
            composable<MailMessageRoute> { entry ->
                val route = entry.toRoute<MailMessageRoute>()
                val container = rememberAppContainer()
                val context = LocalContext.current
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val factory =
                    remember(repository, route.accountId, route.uid, route.folder) {
                        MailMessageViewModel.factory(repository, route.accountId, route.uid, route.folder, route.folderKind)
                    }
                val vm: MailMessageViewModel =
                    viewModel(
                        key = "mail_message_${route.accountId}_${route.uid}_$serverUrl",
                        factory = factory,
                    )
                val state by vm.uiState.collectAsState()
                // A fetched attachment goes to the system download manager / share sheet (04 §4.6).
                LaunchedEffect(vm) {
                    vm.downloads.collect { download -> shareMailAttachment(context, download) }
                }
                LaunchedEffect(vm) {
                    vm.filed.collect { done ->
                        navController.previousBackStackEntry?.savedStateHandle?.set(
                            MAIL_FILED_KEY,
                            "${done.uid}\u0000${done.folder}\u0000${done.notice}",
                        )
                        navController.navigateUp()
                    }
                }
                MailMessageScreen(
                    state = state,
                    onRefresh = vm::refresh,
                    onRetry = vm::retry,
                    onSetSeen = vm::setSeen,
                    onDownloadAttachment = vm::downloadAttachment,
                    onReply = {
                        navController.navigate(
                            MailComposeRoute(route.accountId, MailComposeKind.Reply.wire, route.uid, route.folder),
                        ) { launchSingleTop = true }
                    },
                    onReplyAll = {
                        navController.navigate(
                            MailComposeRoute(route.accountId, MailComposeKind.ReplyAll.wire, route.uid, route.folder),
                        ) { launchSingleTop = true }
                    },
                    onForward = {
                        navController.navigate(
                            MailComposeRoute(route.accountId, MailComposeKind.Forward.wire, route.uid, route.folder),
                        ) { launchSingleTop = true }
                    },
                    onGenerateReply = {
                        navController.navigate(
                            MailComposeRoute(route.accountId, MailComposeKind.Reply.wire, route.uid, route.folder, generate = true),
                        ) { launchSingleTop = true }
                    },
                    onFile = vm::file,
                    onMoveTo = vm::moveTo,
                    onOpenMove = vm::loadMoveTargets,
                    onConfirmDeleteForever = vm::confirmDeleteForever,
                    onCancelDeleteForever = vm::cancelDeleteForever,
                    onOpenTriageItem = { id ->
                        navController.navigate(MailTriageItemRoute(id)) { launchSingleTop = true }
                    },
                    onBack = { navController.navigateUp() },
                )
            }
            composable<MailComposeRoute> { entry ->
                val route = entry.toRoute<MailComposeRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val kind = MailComposeKind.fromWire(route.kind)
                val factory =
                    remember(repository, route) {
                        MailComposeViewModel.factory(repository, route.accountId, kind, route.uid, route.folder, route.generate)
                    }
                val vm: MailComposeViewModel =
                    viewModel(
                        key = "mail_compose_${route.accountId}_${route.kind}_${route.uid}_${route.generate}_$serverUrl",
                        factory = factory,
                    )
                val state by vm.uiState.collectAsState()
                MailComposeScreen(
                    state = state,
                    onToChange = vm::setTo,
                    onCcChange = vm::setCc,
                    onBccChange = vm::setBcc,
                    onSubjectChange = vm::setSubject,
                    onTextChange = vm::setText,
                    onSend = vm::requestSend,
                    onRetryPreview = vm::retryPreview,
                    onBack = { navController.navigateUp() },
                    onGuidanceChange = vm::setGuidance,
                    onGenerate = vm::generate,
                    onConfirmSend = vm::confirmSend,
                    onCancelConfirm = vm::cancelConfirm,
                )
            }
            composable<MailSentRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val factory = remember(repository) { MailSentViewModel.factory(repository) }
                val vm: MailSentViewModel =
                    viewModel(key = "mail_sent_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                MailSentScreen(
                    state = state,
                    onRefresh = vm::refresh,
                    onRetry = vm::retry,
                    onToggle = vm::toggle,
                    onLoadMore = vm::loadMore,
                    onRetryLoadMore = vm::retryLoadMore,
                    onSelectTab = { tab -> navigateToMailTab(navController, tab) },
                )
            }
            composable<MailTriageActivityRoute> { entry ->
                val route = entry.toRoute<MailTriageActivityRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val factory = remember(repository) { MailTriageActivityViewModel.factory(repository) }
                val vm: MailTriageActivityViewModel =
                    viewModel(key = "mailtriage_activity_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                LaunchedEffect(route.decision, route.category, route.search) {
                    vm.applyFilters(route.decision, route.category, route.search)
                }
                MailTriageActivityScreen(
                    state = state,
                    onSelectDecision = vm::selectDecision,
                    onSelectCategory = vm::selectCategory,
                    onSearchChange = vm::setSearch,
                    onRefresh = vm::refresh,
                    onRetry = vm::retry,
                    onLoadMore = vm::loadMore,
                    onRetryLoadMore = vm::retryLoadMore,
                    onOpenItem = { id ->
                        navController.navigate(MailTriageItemRoute(id)) { launchSingleTop = true }
                    },
                    onBackToOverview = { navController.navigateUp() },
                    onSelectTab = { tab -> navigateToMailTab(navController, tab) },
                )
            }
            composable<MailTriageItemRoute> { entry ->
                val route = entry.toRoute<MailTriageItemRoute>()
                val container = rememberAppContainer()
                val context = LocalContext.current
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val factory =
                    remember(repository, route.id) {
                        MailTriageItemViewModel.factory(repository, route.id)
                    }
                val vm: MailTriageItemViewModel =
                    viewModel(key = "mailtriage_item_${route.id}_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                MailTriageItemScreen(
                    state = state,
                    onRetry = vm::retry,
                    onRefresh = if (state.staleAfterAction) vm::refreshAfterAction else vm::refresh,
                    onCorrect = { verdict, note, markUnread -> vm.correct(verdict, note, markUnread) },
                    onRerun = vm::rerun,
                    onApplyRerun = vm::applyRerun,
                    onDiscardRerun = vm::discardRerun,
                    onRetryNow = vm::retryNow,
                    onMarkUnread = vm::markUnread,
                    onBack = { navController.navigateUp() },
                )
            }
            composable<MailTriageSettingsRoute> { entry ->
                val route = entry.toRoute<MailTriageSettingsRoute>()
                val container = rememberAppContainer()
                val context = LocalContext.current
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { MailTriageRepository(apiClient) }
                val factory =
                    remember(repository, route.profileId) {
                        MailTriageSettingsViewModel.factory(repository, route.profileId)
                    }
                val vm: MailTriageSettingsViewModel =
                    viewModel(key = "mailtriage_settings_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                val notificationToggles by
                    remember { container.appSettings.notificationToggles }
                        .collectAsState(initial = NotificationToggles())
                val scope = rememberCoroutineScope()
                MailTriageSettingsScreen(
                    state = state,
                    onSelectProfile = vm::selectProfile,
                    onEdit = vm::edit,
                    onRetry = vm::retry,
                    onRetryProfile = vm::retryProfile,
                    onSave = vm::save,
                    onBack = { navController.navigateUp() },
                    onChangeOnTheWeb = { openConsoleInBrowser(context, consoleUrl(serverUrl)) },
                    onSelectTab = { tab -> navigateToMailTab(navController, tab) },
                    onSelectCacheMonths = vm::setCacheMonths,
                    onSaveCache = vm::saveCache,
                    mailNotifications = notificationToggles.mail,
                    onMailNotificationsChange = { enabled ->
                        scope.launch {
                            container.appSettings.setNotificationToggles(
                                notificationToggles.copy(mail = enabled),
                            )
                        }
                    },
                )
            }
            // endregion

            // region feature:health
            composable<HealthRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { HealthRepository(apiClient) }
                val factory = remember(repository) { HealthOverviewViewModel.factory(repository) }
                val vm: HealthOverviewViewModel = viewModel(key = "health_overview_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                HealthOverviewScreen(
                    state = state,
                    onRefresh = vm::refresh,
                    onRetry = vm::refresh,
                    onOpenChat = { navController.navigate(HealthChatRoute) { launchSingleTop = true } },
                    onOpenConsole = { openConsoleInBrowser(context, consoleUrl(serverUrl)) },
                    onOpenEntries = { navController.navigate(HealthEntriesRoute) { launchSingleTop = true } },
                    onOpenData = { navController.navigate(HealthDataRoute) { launchSingleTop = true } },
                    onOpenRoutines = { navController.navigate(HealthRoutinesRoute) { launchSingleTop = true } },
                    onSetDryRun = vm::setDryRun,
                    onRunRoutine = vm::runRoutine,
                )
            }
            composable<HealthChatRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { HealthRepository(apiClient) }
                val factory = remember(repository) { HealthChatViewModel.factory(repository) }
                val vm: HealthChatViewModel = viewModel(key = "health_chat_$serverUrl", factory = factory)
                HealthChatScreen(viewModel = vm)
            }
            composable<HealthEntriesRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { HealthRepository(apiClient) }
                val factory = remember(repository) { HealthEntriesViewModel.factory(repository) }
                val vm: HealthEntriesViewModel = viewModel(key = "health_entries_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                HealthEntriesScreen(state = state, onFormChange = vm::onFormChange, onSubmit = vm::submit)
            }
            composable<HealthDataRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { HealthRepository(apiClient) }
                val factory = remember(repository) { HealthDataViewModel.factory(repository) }
                val vm: HealthDataViewModel = viewModel(key = "health_data_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                HealthDataScreen(
                    state = state,
                    onRetry = vm::retry,
                    onRefresh = vm::refresh,
                    onAdd = vm::openCreate,
                    onEdit = vm::openEdit,
                    onDraftChange = vm::onDraftChange,
                    onSave = vm::saveDraft,
                    onCancel = vm::closeDraft,
                    onDelete = vm::deleteFact,
                    onConfirm = vm::confirmFact,
                    onOpenConsole = { openConsoleInBrowser(context, consoleUrl(serverUrl)) },
                )
            }
            composable<HealthRoutinesRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { HealthRepository(apiClient) }
                val factory = remember(repository) { HealthRoutinesViewModel.factory(repository) }
                val vm: HealthRoutinesViewModel = viewModel(key = "health_routines_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                HealthRoutinesScreen(
                    state = state,
                    onRefresh = vm::refresh,
                    onRetry = vm::retry,
                    onSetDryRun = vm::setDryRun,
                    onDraftChange = vm::onDraftChange,
                    onSave = vm::save,
                    onRun = vm::run,
                )
            }
            // endregion

            // region feature:pets
            composable<PetsRoute> {
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { PetsRepository(apiClient) }
                val factory = remember(repository) { PetsViewModel.factory(repository) }
                val vm: PetsViewModel =
                    viewModel(key = "pets_$serverUrl", factory = factory)
                PetsRouteScreen(
                    viewModel = vm,
                    onOpenPet = { id -> navController.navigate(PetDetailRoute(id)) },
                )
            }
            composable<PetDetailRoute> { entry ->
                val route = entry.toRoute<PetDetailRoute>()
                val container = rememberAppContainer()
                val apiClient = remember(container, serverUrl) { container.apiClientFor(serverUrl) }
                val repository = remember(apiClient) { PetsRepository(apiClient) }
                val factory =
                    remember(repository, route.id) {
                        PetDetailViewModel.factory(repository, route.id)
                    }
                val vm: PetDetailViewModel =
                    viewModel(key = "pet_${route.id}_$serverUrl", factory = factory)
                PetDetailRouteScreen(viewModel = vm)
            }
            // endregion

            // region feature:location
            composable<FindMyRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        FindMyViewModel.factory(LocationRepository { container.apiClientFor(serverUrl) })
                    }
                val vm: FindMyViewModel = viewModel(key = "find_my_$serverUrl", factory = factory)
                FindMyRouteScreen(
                    viewModel = vm,
                    onOpenLocationSettings = { navController.navigate(LocationSharingRoute) { launchSingleTop = true } },
                )
            }
            composable<LocationSharingRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        LocationSettingsViewModel.factory(
                            repository = LocationRepository { container.apiClientFor(serverUrl) },
                            preferences = container.appSettings,
                            service = AndroidLocationServiceControl(context),
                        )
                    }
                val vm: LocationSettingsViewModel = viewModel(key = "location_$serverUrl", factory = factory)
                LocationSettingsRouteScreen(viewModel = vm)
            }
            // endregion

            // region feature:me
            composable<CalendarRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        CalendarViewModel.factory(CalendarRepository(container.apiClientFor(serverUrl)))
                    }
                val vm: CalendarViewModel = viewModel(key = "calendar_$serverUrl", factory = factory)
                LaunchedEffect(vm, pendingCalendarDay) {
                    pendingCalendarDay?.let { (day, key) ->
                        pendingCalendarDay = null
                        vm.openAt(day, key)
                    }
                }
                CalendarRouteScreen(
                    viewModel = vm,
                    onOpenSettings = { navController.navigate(CalendarSettingsRoute) { launchSingleTop = true } },
                )
            }
            composable<CalendarSettingsRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        CalendarSettingsViewModel.factory(CalendarRepository(container.apiClientFor(serverUrl)))
                    }
                val vm: CalendarSettingsViewModel = viewModel(key = "calendar_settings_$serverUrl", factory = factory)
                CalendarSettingsRouteScreen(viewModel = vm)
            }
            composable<RemindersRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        RemindersViewModel.factory(
                            MeRepository { container.apiClientFor(serverUrl) },
                        )
                    }
                val vm: RemindersViewModel =
                    viewModel(key = "reminders_$serverUrl", factory = factory)
                LaunchedEffect(pendingQuickAction) {
                    if (pendingQuickAction == TodayQuickAction.Remind) {
                        pendingQuickAction = null
                        vm.openDraft()
                    }
                }
                RemindersRouteScreen(viewModel = vm)
            }
            composable<MemoriesRoute> {
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        MemoriesViewModel.factory(
                            MeRepository { container.apiClientFor(serverUrl) },
                        )
                    }
                val vm: MemoriesViewModel =
                    viewModel(key = "memories_$serverUrl", factory = factory)
                LaunchedEffect(pendingQuickAction) {
                    if (pendingQuickAction == TodayQuickAction.Remember) {
                        pendingQuickAction = null
                        vm.openDraft()
                    }
                }
                MemoriesRouteScreen(viewModel = vm)
            }
            composable<ProfileRoute> {
                SettingsRouteContent(
                    serverUrl = serverUrl,
                    onOpenAbout = { navController.navigate(AboutRoute) { launchSingleTop = true } },
                    onOpenConsole = onOpenConsole,
                    onOpenLocationSharing = { navController.navigate(LocationSharingRoute) { launchSingleTop = true } },
                )
            }
            // endregion

            // region feature:turns
            composable<TurnsRoute> { entry ->
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl) {
                        TurnsViewModel.factory(TurnsRepository(container.apiClientFor(serverUrl)))
                    }
                val vm: TurnsViewModel = viewModel(key = "turns_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                val changed by entry.savedStateHandle.getStateFlow<Long?>(CHANGED_TURN, null).collectAsState()
                LaunchedEffect(changed) {
                    changed?.let { id ->
                        entry.savedStateHandle[CHANGED_TURN] = null
                        vm.reload(id)
                    }
                }
                TurnsScreen(
                    state = state,
                    onRefresh = vm::refresh,
                    onFilterChange = vm::selectFilter,
                    onLoadMore = vm::loadMore,
                    onOpen = { id -> navController.navigate(TurnDetailRoute(id)) { launchSingleTop = true } },
                    search =
                        TurnSearchActions(
                            onTextChange = vm::onSearchTextChange,
                            onSubmit = vm::submitSearch,
                            onClear = vm::clearSearch,
                            onScopeChange = vm::selectScope,
                        ),
                )
            }
            composable<TurnDetailRoute> { entry ->
                val route = entry.toRoute<TurnDetailRoute>()
                val container = rememberAppContainer()
                val factory =
                    remember(container, serverUrl, route.id) {
                        TurnDetailViewModel.factory(
                            repository = TurnsRepository(container.apiClientFor(serverUrl)),
                            turnId = route.id,
                        )
                    }
                val vm: TurnDetailViewModel = viewModel(key = "turn_${route.id}_$serverUrl", factory = factory)
                val state by vm.uiState.collectAsState()
                LaunchedEffect(state.changes) {
                    if (state.changes > 0) {
                        navController.previousBackStackEntry?.savedStateHandle?.set(CHANGED_TURN, route.id)
                    }
                }
                TurnDetailScreen(
                    state = state,
                    actions =
                        TurnDetailActions(
                            onRetry = vm::load,
                            onCommentChange = vm::onCommentChange,
                            onMark = vm::mark,
                            onUnmark = vm::unmark,
                            onLabel = vm::label,
                            onExplain = vm::explain,
                        ),
                )
            }
            // endregion

            // region feature:settings
            composable<SettingsRoute> {
                SettingsRouteContent(
                    serverUrl = serverUrl,
                    onOpenAbout = { navController.navigate(AboutRoute) { launchSingleTop = true } },
                    onOpenConsole = onOpenConsole,
                    onOpenLocationSharing = { navController.navigate(LocationSharingRoute) { launchSingleTop = true } },
                )
            }
            composable<AboutRoute> {
                val container = rememberAppContainer()
                val repository =
                    remember(container, serverUrl) {
                        SettingsRepository.create { container.apiClientFor(serverUrl) }
                    }
                val factory =
                    remember(repository, isAdmin) {
                        AboutViewModel.factory(repository, isAdmin)
                    }
                val vm: AboutViewModel =
                    viewModel(key = "about_${serverUrl}_$isAdmin", factory = factory)
                val state by vm.uiState.collectAsState()
                AboutScreen(
                    state = state,
                    onRetry = vm::retry,
                )
            }
            // endregion

            composable<MoreRoute> {
                MoreMenuScreen(
                    serverUrl = serverUrl,
                    onNavigate = { route -> navController.navigate(route) },
                    onOpenConsole = onOpenConsole ?: { url -> openConsoleInBrowser(context, url) },
                    items = availableTabs - shownTabs.toSet(),
                )
            }
        }
    }
}

@Preview(showBackground = true)
@Composable
private fun BiflokNavHostPreview() {
    BiflokTheme(darkTheme = true, dynamicColor = false) {
        BiflokNavHost(
            accountName = "Hugo",
            accountRole = "admin",
            startDestination = MoreRoute,
        )
    }
}

/** The saved-state key the reader uses to tell the mailbox a message left its folder. */
private const val MAIL_FILED_KEY = "mail_filed"
