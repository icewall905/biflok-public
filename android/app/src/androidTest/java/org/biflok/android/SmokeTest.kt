package org.biflok.android

import androidx.activity.ComponentActivity
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import org.biflok.android.core.nav.BiflokNavHost
import org.biflok.android.core.nav.SignInRoute
import org.biflok.android.core.ui.theme.BiflokTheme
import org.biflok.android.feature.desktop.DesktopRemoteActions
import org.biflok.android.feature.desktop.DesktopRemoteScreen
import org.biflok.android.feature.desktop.DesktopRemoteUiState
import org.biflok.android.feature.desktop.RemoteConnection
import org.biflok.android.feature.desktop.RemoteState
import org.biflok.android.feature.desktop.SecureWindow
import org.biflok.android.feature.desktop.decodeServerMessage
import org.biflok.android.feature.desktop.reduceConnection
import org.biflok.android.feature.desktop.reduceRemote
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** A-90 smoke tests: sign-in against MockWebServer, every tab opens, the desktop screen renders fixtures. */
@RunWith(AndroidJUnit4::class)
class SmokeTest {
    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private lateinit var server: MockWebServer

    @Before
    fun setUp() {
        server = MockWebServer()
        server.dispatcher =
            object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse =
                    when (request.url.encodedPath) {
                        "/admin/api/login" ->
                            json(ADMIN_SESSION)
                                .newBuilder()
                                .addHeader("Set-Cookie", "biflok_session=test-token; Path=/admin/api; HttpOnly; SameSite=Strict")
                                .build()
                        "/admin/api/session" -> json(ADMIN_SESSION)
                        "/admin/api/desktop/live" -> json("""{"items":[]}""")
                        else -> json("""{"detail":"not found"}""", code = 404)
                    }
            }
        server.start()
    }

    @After
    fun tearDown() {
        server.close()
    }

    private fun serverUrl(): String = server.url("/").toString().trimEnd('/')

    private fun json(
        body: String,
        code: Int = 200,
    ): MockResponse =
        MockResponse
            .Builder()
            .code(code)
            .addHeader("Content-Type", "application/json")
            .body(body)
            .build()

    private fun ComposeContentTestRule.awaitAnyTag(vararg tags: String) {
        waitUntil(timeoutMillis = 15_000) {
            tags.any { onAllNodesWithTag(it).fetchSemanticsNodes().isNotEmpty() }
        }
    }

    @Test
    fun signInAgainstMockServerOpensToday() {
        val url = serverUrl()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BiflokNavHost(serverUrl = url, startDestination = SignInRoute)
            }
        }
        composeRule.awaitAnyTag("sign_in_screen")
        composeRule.onNodeWithTag("server_url_field").performTextReplacement(url)
        composeRule.onNodeWithTag("username_field").performTextReplacement("hugo")
        composeRule.onNodeWithTag("password_field").performTextReplacement("mock-server-test-password")
        composeRule.onNodeWithTag("sign_in_button").performClick()
        composeRule.awaitAnyTag("today_skeleton", "today_error", "today_screen")
        val paths = (0 until server.requestCount).map { server.takeRequest().url.encodedPath }
        assertTrue(paths.toString(), "/admin/api/login" in paths)
    }

    @Test
    fun everyTabOpens() {
        val url = serverUrl()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                BiflokNavHost(serverUrl = url)
            }
        }
        composeRule.awaitAnyTag("today_skeleton", "today_error", "today_screen")
        composeRule.onNodeWithText("Chat").performClick()
        composeRule.awaitAnyTag("chat_screen")
        composeRule.onNodeWithText("Desktop").performClick()
        composeRule.awaitAnyTag("desktop_loading", "desktop_error", "desktop_empty", "desktop_list_screen")
        composeRule.onNodeWithText("Hive").performClick()
        composeRule.awaitAnyTag("hive_screen")
        composeRule.onNodeWithText("More").performClick()
        composeRule.awaitAnyTag("more_menu")
        composeRule.onNodeWithText("Today").performClick()
        composeRule.awaitAnyTag("today_skeleton", "today_error", "today_screen")
    }

    @Test
    fun desktopScreenRendersAFixtureDrivenSession() {
        val assets = InstrumentationRegistry.getInstrumentation().context.assets

        fun fixture(type: String) =
            requireNotNull(decodeServerMessage(assets.open("remote/server/$type.json").bufferedReader().use { it.readText() }))
        var remote = reduceConnection(RemoteState(attachedSessionId = "3f2b9c4e-1a7d-4c3e-9b8a-5d6e7f8a9b0c"), RemoteConnection.Connected)
        listOf("welcome", "sessions", "attached", "turn.started", "turn.status", "action", "confirm.request")
            .forEach { remote = reduceRemote(remote, fixture(it)) }
        val state = DesktopRemoteUiState(remote = remote, sessionId = "3f2b9c4e-1a7d-4c3e-9b8a-5d6e7f8a9b0c")
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                SecureWindow {
                    DesktopRemoteScreen(state = state, frame = null, actions = DesktopRemoteActions())
                }
            }
        }
        composeRule.onNodeWithText("Hugo's PC · kde-wayland").assertExists()
        composeRule.onNodeWithTag("remote_confirm").assertExists()
        composeRule.onNodeWithTag("remote_stop").assertExists()
        composeRule.onNodeWithText("Acting · step 3").assertExists()
        val flags = composeRule.activity.window.attributes.flags
        assertTrue(flags and android.view.WindowManager.LayoutParams.FLAG_SECURE != 0)
    }

    private companion object {
        const val ADMIN_SESSION = """{"username":"hugo","role":"admin"}"""
    }
}
