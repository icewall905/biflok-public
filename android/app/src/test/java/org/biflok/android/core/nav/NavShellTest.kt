package org.biflok.android.core.nav

import android.content.Intent
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.navigation.navDeepLink
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File

internal fun featureRegionViolations(
    source: String,
    expectedFeatures: List<String>,
): List<String> {
    val violations = mutableListOf<String>()
    val openRegions = ArrayDeque<Pair<String, Int>>()
    val counts = mutableMapOf<String, Int>()
    val closed = mutableSetOf<String>()
    val regionPattern = Regex("""^//\s*region\s+(.+)$""")
    source.lines().forEachIndexed { index, rawLine ->
        val line = rawLine.trim()
        val lineNumber = index + 1
        val region = regionPattern.find(line)
        when {
            region != null -> {
                val label = region.groupValues[1].trim()
                if (openRegions.isNotEmpty()) {
                    violations +=
                        "Nested/overlapping region '$label' at line $lineNumber inside '${openRegions.last().first}'"
                }
                openRegions.addLast(label to lineNumber)
                if (label.startsWith("feature:")) {
                    val feature = label.removePrefix("feature:").trim()
                    counts[feature] = (counts[feature] ?: 0) + 1
                }
            }
            line == "// endregion" -> {
                if (openRegions.isEmpty()) {
                    violations += "Unmatched endregion at line $lineNumber"
                } else {
                    val label = openRegions.removeLast().first
                    if (label.startsWith("feature:")) {
                        closed += label.removePrefix("feature:").trim()
                    }
                }
            }
        }
    }
    openRegions.forEach { (label, lineNumber) ->
        violations += "Unclosed region '$label' at line $lineNumber"
    }
    expectedFeatures.forEach { feature ->
        val count = counts[feature] ?: 0
        if (count != 1) {
            violations += "Feature '$feature' has $count region markers (expected exactly 1)"
        }
        if (feature !in closed) {
            violations += "Feature '$feature' has no paired endregion"
        }
    }
    counts.keys.filter { it !in expectedFeatures }.forEach { unexpected ->
        violations += "Unexpected feature region '$unexpected'"
    }
    return violations
}

private fun mockNotFoundResponse(): MockResponse =
    MockResponse
        .Builder()
        .code(404)
        .addHeader("Content-Type", "application/json")
        .body("""{"detail":"not found"}""")
        .build()

internal fun withNotFoundServer(block: (String) -> Unit) {
    val server = MockWebServer()
    server.dispatcher =
        object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = mockNotFoundResponse()
        }
    server.start()
    try {
        block("http://localhost:${server.port}")
    } finally {
        server.close()
    }
}

private fun ComposeContentTestRule.waitForAnyTag(vararg tags: String) {
    waitUntil(timeoutMillis = 20_000) {
        tags.any { tag -> onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty() }
    }
    waitForIdle()
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class NavShellTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun bottomBarHasFiveTabsInOrder() {
        assertEquals(
            listOf("Today", "Chat", "Desktop", "Hive", "More"),
            (BottomTab.DEFAULT + BottomTab.More).map { it.label },
        )
    }

    @Test
    fun savedTabsSkipUnknownNamesAndFallBackToTheDefault() {
        assertEquals(listOf(BottomTab.Turns, BottomTab.Chat), BottomTab.fromNames(listOf("Turns", "Gone", "More", "Chat", "Chat")))
        assertEquals(BottomTab.DEFAULT, BottomTab.fromNames(null))
        assertEquals(BottomTab.DEFAULT, BottomTab.fromNames(listOf("")))
        assertEquals(BottomTab.MAX_CHOSEN, BottomTab.fromNames(BottomTab.entries.map { it.name }).size)
    }

    private fun showTabs(
        url: String,
        role: String,
    ) {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BiflokNavHost(
                    serverUrl = url,
                    accountRole = role,
                    startDestination = MoreRoute,
                    bottomTabs = listOf(BottomTab.Turns, BottomTab.Pets),
                )
            }
        }
        composeRule.waitForIdle()
    }

    @Test
    fun customBarShowsTheChosenScreensAndMoreListsTheRest() {
        withNotFoundServer { url ->
            showTabs(url, role = "admin")
            composeRule.onAllNodesWithText("Pets").assertCountEquals(1)
            composeRule.onNodeWithText("Hive").performScrollTo().assertExists()
            composeRule.onNodeWithText("Turns").performClick()
            composeRule.waitForAnyTag("turns_error")
        }
    }

    @Test
    fun turnsAreHiddenFromNonAdmins() {
        withNotFoundServer { url ->
            showTabs(url, role = "member")
            composeRule.onAllNodesWithText("Turns").assertCountEquals(0)
            composeRule.onAllNodesWithText("Pets").assertCountEquals(1)
        }
    }

    @Test
    fun deepLinkPatternsMatchNotificationUris() {
        assertEquals(
            DeepLinkPatterns.DESKTOP_SESSION,
            navDeepLink<DesktopRemoteRoute>(basePath = "biflok://desktop").uriPattern,
        )
        assertEquals(
            DeepLinkPatterns.BOARD_THREAD,
            navDeepLink<BoardThreadRoute>(basePath = "biflok://board/thread").uriPattern,
        )
        assertEquals(
            DeepLinkPatterns.RESEARCH_REPORT,
            navDeepLink<ResearchReportRoute>(basePath = "biflok://research").uriPattern,
        )
        assertEquals(
            DeepLinkPatterns.RUN_DETAIL,
            navDeepLink<RunDetailRoute>(basePath = "biflok://run").uriPattern,
        )
        assertEquals(
            DeepLinkPatterns.TEAM_RUN,
            navDeepLink<TeamRunRoute>(basePath = "biflok://team-run").uriPattern,
        )
    }

    @Test
    fun authGatedRoutesDoNotDeclareNavControllerDeepLinks() {
        val source = File("src/main/java/org/biflok/android/core/nav/BiflokNavHost.kt").readText()
        val gatedRoutes =
            listOf("DesktopRemoteRoute", "RunDetailRoute", "BoardThreadRoute", "ResearchReportRoute")
        gatedRoutes.forEach { route ->
            assertTrue(
                "$route must not rely on NavController deepLinks",
                !source.contains("navDeepLink<$route>"),
            )
        }
        assertTrue("NavHost must not declare deepLinks", !source.contains("deepLinks ="))
    }

    @Test
    fun navHostHasRegionForEveryFeature() {
        val source = File("src/main/java/org/biflok/android/core/nav/BiflokNavHost.kt").readText()
        val features =
            listOf(
                "auth",
                "today",
                "chat",
                "desktop",
                "hive",
                "board",
                "research",
                "teams",
                "automations",
                "mailtriage",
                "health",
                "pets",
                "location",
                "me",
                "turns",
                "settings",
            )
        val violations = featureRegionViolations(source, features)
        assertTrue("Invalid feature regions: $violations", violations.isEmpty())
    }

    @Test
    fun featureRegionCheckRejectsMalformedRegions() {
        val features = listOf("auth", "today")
        val valid =
            features.joinToString("\n") { feature ->
                "// region feature:$feature\ncomposable<$feature> { }\n// endregion"
            }
        assertTrue(featureRegionViolations(valid, features).isEmpty())

        val missingEnd = "// region feature:auth\ncomposable {}"
        assertTrue(featureRegionViolations(missingEnd, features).isNotEmpty())

        val duplicate =
            "// region feature:auth\n// endregion\n// region feature:auth\n// endregion\n" +
                "// region feature:today\n// endregion"
        assertTrue(featureRegionViolations(duplicate, features).any { it.contains("2 region markers") })

        val nested =
            "// region feature:auth\n// region feature:today\n// endregion\n// endregion"
        assertTrue(featureRegionViolations(nested, features).any { it.contains("Nested/overlapping") })

        val extraEnd = "$valid\n// endregion"
        assertTrue(featureRegionViolations(extraEnd, features).any { it.contains("Unmatched endregion") })

        val unexpected = "$valid\n// region feature:extra\n// endregion"
        assertTrue(featureRegionViolations(unexpected, features).any { it.contains("Unexpected feature region") })
    }

    @Test
    fun bottomTabsNavigateBetweenRealScreens() {
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(serverUrl = url)
                }
            }
            composeRule.waitForAnyTag("today_skeleton", "today_error", "today_screen")
            composeRule.onAllNodesWithText("Today placeholder").fetchSemanticsNodes().let {
                assertTrue("Today placeholder should be replaced", it.isEmpty())
            }
            composeRule.onNodeWithText("Chat").performClick()
            composeRule.waitForIdle()
            composeRule.onNodeWithTag("chat_screen").assertExists()
            composeRule.onNodeWithText("Desktop").performClick()
            composeRule.waitForIdle()
            composeRule.waitForAnyTag("desktop_loading", "desktop_error", "desktop_empty", "desktop_list_screen")
            composeRule.onNodeWithText("Hive").performClick()
            composeRule.waitForIdle()
            composeRule.onNodeWithTag("hive_screen").assertExists()
            composeRule.onNodeWithText("Today").performClick()
            composeRule.waitForIdle()
            composeRule.waitForAnyTag("today_skeleton", "today_error", "today_screen")
        }
    }

    @Test
    fun bottomMailTabLandsOnTheMailboxScreen() {
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(serverUrl = url, bottomTabs = listOf(BottomTab.MailTriage))
                }
            }
            composeRule.waitForAnyTag("today_skeleton", "today_error", "today_screen")
            composeRule.onNodeWithText("Mail").performClick()
            composeRule.waitForAnyTag("mailbox_screen")
            // Mailbox is Mail's default view (04 §4.1), not the Postmaster overview.
            composeRule.onNodeWithTag("mailtriage_overview_screen").assertDoesNotExist()
        }
    }

    private fun assertMailBottomTabSelected() {
        composeRule.onNode(hasText("Mail") and isSelectable()).assertIsSelected()
    }

    @Test
    fun mailPostmasterTopTabTapsThroughToTheOverview() {
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(serverUrl = url, startDestination = MailboxRoute, bottomTabs = listOf(BottomTab.MailTriage))
                }
            }
            composeRule.waitForAnyTag("mail_tab_postmaster")
            composeRule.onNodeWithTag("mail_tab_postmaster").performClick()
            composeRule.waitForAnyTag("mailtriage_overview_screen")
            composeRule.onNodeWithTag("mailbox_screen").assertDoesNotExist()
            // The bottom Mail tab stays selected on the Postmaster overview.
            assertMailBottomTabSelected()
        }
    }

    @Test
    fun mailSentActivityAndSettingsTopTabsTapThroughAndKeepMailSelected() {
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(serverUrl = url, startDestination = MailboxRoute, bottomTabs = listOf(BottomTab.MailTriage))
                }
            }
            composeRule.waitForAnyTag("mail_tab_sent")
            composeRule.onNodeWithTag("mail_tab_sent").performClick()
            composeRule.waitForAnyTag("mail_sent_screen")
            assertMailBottomTabSelected()

            composeRule.onNodeWithTag("mail_tab_activity").performClick()
            composeRule.waitForAnyTag("mailtriage_activity_screen")
            assertMailBottomTabSelected()

            composeRule.onNodeWithTag("mail_tab_settings").performClick()
            composeRule.waitForAnyTag("mailtriage_settings_loading", "mailtriage_settings_error", "mailtriage_settings_empty")
            assertMailBottomTabSelected()
        }
    }

    @Test
    fun moreMenuLinksToEveryRealFeatureScreen() {
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(serverUrl = url)
                }
            }
            val destinations =
                listOf(
                    "Board" to listOf("forums_screen"),
                    "Research" to listOf("research_loading", "research_error", "research_list_screen"),
                    "Teams" to listOf("teams_loading", "teams_error", "teams_screen"),
                    "Automations" to listOf("automations_loading", "automations_error", "automations_screen"),
                    "Pets" to listOf("pets_loading", "pets_error", "pets_screen"),
                    "Reminders" to listOf("reminders_loading", "reminders_error", "reminders_screen"),
                    "Memories" to listOf("memories_screen"),
                    "Settings" to listOf("settings_screen"),
                )
            destinations.forEach { (label, tags) ->
                composeRule.onNodeWithText("More").performClick()
                composeRule.waitForIdle()
                composeRule
                    .onNodeWithText(label)
                    .performScrollTo()
                    .assertExists()
                    .performClick()
                composeRule.waitForIdle()
                if (label == "Board") {
                    composeRule.waitUntil(timeoutMillis = 20_000) {
                        composeRule.onAllNodesWithText("Board not available").fetchSemanticsNodes().isNotEmpty() ||
                            composeRule.onAllNodesWithTag("forums_screen").fetchSemanticsNodes().isNotEmpty()
                    }
                } else {
                    composeRule.waitForAnyTag(*tags.toTypedArray())
                }
                composeRule.onAllNodesWithText("$label placeholder").fetchSemanticsNodes().let {
                    assertTrue("$label placeholder should be replaced", it.isEmpty())
                }
            }
            composeRule.onNodeWithText("More").performClick()
            composeRule.waitForIdle()
            composeRule.onNodeWithText("Open console in browser").assertExists()
        }
    }

    @Test
    fun moreMenuOpensConsoleWithActionViewIntent() {
        var openedUrl: String? = null
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(
                        serverUrl = url,
                        startDestination = MoreRoute,
                        onOpenConsole = { consoleUrl -> openedUrl = consoleUrl },
                    )
                }
            }
            composeRule.onNodeWithText("Open console in browser").performScrollTo().performClick()
            composeRule.waitForIdle()
            assertEquals("$url/", openedUrl)
        }

        val intent = consoleIntent("https://biflok.example/")
        assertEquals(Intent.ACTION_VIEW, intent.action)
        assertEquals("https://biflok.example/", intent.dataString)
    }

    @Test
    fun topBarOpensPrivateMessages() {
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(serverUrl = url, startDestination = MoreRoute)
                }
            }
            composeRule.onNodeWithTag("open_messages").performClick()
            composeRule.waitForAnyTag("inbox_screen")
            composeRule.onAllNodesWithTag("open_messages").assertCountEquals(0)
        }
    }

    @Test
    fun accountMenuShowsAccountDetailsSettingsAndSignOut() {
        var signedOut = false
        withNotFoundServer { url ->
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(
                        serverUrl = url,
                        accountName = "Hugo",
                        accountRole = "admin",
                        onSignOut = { signedOut = true },
                    )
                }
            }
            composeRule.onNodeWithContentDescription("Account menu").performClick()
            composeRule.waitForIdle()
            composeRule.onNodeWithText("Hugo").assertExists()
            composeRule.onNodeWithText("admin").assertExists()
            composeRule.onNodeWithText("Sign out").performClick()
            composeRule.waitForIdle()
            assertTrue(signedOut)

            composeRule.onNodeWithContentDescription("Account menu").performClick()
            composeRule.waitForIdle()
            composeRule.onNodeWithText("Settings").performClick()
            composeRule.waitForIdle()
            composeRule.waitForAnyTag("settings_screen")
            composeRule.onNodeWithTag("settings_screen").assertExists()
        }
    }

    @Test
    fun notificationDeepLinkNavigatesToMappedFeatureScreen() {
        withNotFoundServer { url ->
            var consumed = 0
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(
                        serverUrl = url,
                        startDestination = ChatRoute,
                        deepLink = "biflok://research/42",
                        onDeepLinkConsumed = { consumed += 1 },
                    )
                }
            }
            composeRule.waitForAnyTag("report_loading", "report_error", "report_screen")
            assertTrue(consumed >= 1)
        }
    }

    @Test
    fun sameDeepLinkNavigatesAgainAfterPendingLinkClears() {
        withNotFoundServer { url ->
            val deepLink = mutableStateOf<String?>("biflok://research/42")
            var consumed = 0
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    BiflokNavHost(
                        serverUrl = url,
                        startDestination = ChatRoute,
                        deepLink = deepLink.value,
                        onDeepLinkConsumed = {
                            consumed += 1
                            deepLink.value = null
                        },
                    )
                }
            }
            composeRule.waitForAnyTag("report_loading", "report_error", "report_screen")
            composeRule.runOnIdle { assertEquals(1, consumed) }

            composeRule.onNodeWithText("Chat").performClick()
            composeRule.waitForIdle()
            composeRule.onNodeWithTag("chat_screen").assertExists()

            composeRule.runOnUiThread { deepLink.value = "biflok://research/42" }
            composeRule.waitForAnyTag("report_loading", "report_error", "report_screen")
            composeRule.runOnIdle { assertEquals(2, consumed) }
        }
    }

    @Test
    fun consoleUrlNormalizesServerRoots() {
        assertEquals("https://biflok.example/", consoleUrl("https://biflok.example"))
        assertEquals("https://biflok.example/", consoleUrl("https://biflok.example/admin/api"))
        assertEquals("http://192.0.2.166:5992/", consoleUrl("http://192.0.2.166:5992/"))
    }
}
