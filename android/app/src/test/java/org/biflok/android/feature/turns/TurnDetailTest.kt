package org.biflok.android.feature.turns

import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.CookieJar
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiClient
import org.biflok.android.core.testing.awaitMain
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class TurnDetailTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val server = MockWebServer()

    @Before
    fun setUp() = server.start()

    @After
    fun tearDown() = server.close()

    private fun reply(
        body: String,
        code: Int = 200,
    ) = server.enqueue(
        MockResponse
            .Builder()
            .code(code)
            .addHeader("Content-Type", "application/json")
            .body(body)
            .build(),
    )

    private fun show(): TurnDetailViewModel {
        reply(DETAIL)
        val vm =
            TurnDetailViewModel(
                TurnsRepository(
                    ApiClient(
                        serverUrl = "http://localhost:${server.port}",
                        cookieJar = CookieJar.NO_COOKIES,
                        enableLogging = false,
                        retryDelayMillis = 1,
                    ),
                ),
                turnId = 1167,
            )
        composeRule.setContent {
            val state by vm.uiState.collectAsState()
            BiflokTheme(dynamicColor = false) {
                TurnDetailScreen(
                    state = state,
                    actions =
                        TurnDetailActions(
                            onCommentChange = vm::onCommentChange,
                            onMark = vm::mark,
                            onUnmark = vm::unmark,
                            onLabel = vm::label,
                            onExplain = vm::explain,
                        ),
                )
            }
        }
        composeRule.awaitMain { vm.uiState.value.turn != null }
        assertRequest("GET", "/admin/api/traces/1167")
        return vm
    }

    private fun assertRequest(
        method: String,
        path: String,
    ): RecordedRequest =
        server.takeRequest().also {
            assertEquals(method, it.method)
            assertEquals(path, it.url.encodedPath)
        }

    private fun tap(tag: String) = composeRule.onNodeWithTag(tag).performScrollTo().performClick()

    @Test
    fun marksWithACommentAndRemovesTheMark() {
        val vm = show()
        composeRule.onNodeWithTag("turn_comment").performScrollTo().performTextInput("Too quiet")
        reply("""{"turn_id":1167,"comment":"Too quiet","created_by":"hugo","created_at":"2026-12-17T18:00:00+00:00"}""")
        tap("turn_mark")
        composeRule.awaitMain { vm.uiState.value.changes == 1 && !vm.uiState.value.saving }
        assertEquals("""{"comment":"Too quiet"}""", assertRequest("PUT", "/admin/api/traces/1167/followup").body?.utf8())
        composeRule.onNodeWithText("Comment saved.").assertExists()
        composeRule.onNodeWithText("Marked").assertExists()

        server.enqueue(MockResponse.Builder().code(204).build())
        tap("turn_unmark")
        composeRule.awaitMain { vm.uiState.value.changes == 2 && !vm.uiState.value.saving }
        assertRequest("DELETE", "/admin/api/traces/1167/followup")
        assertNull(
            vm.uiState.value.turn
                ?.followup,
        )
        assertEquals("", vm.uiState.value.comment)
    }

    @Test
    fun aFailedMarkKeepsTheComment() {
        val vm = show()
        vm.onCommentChange("Too quiet")
        reply("""{"detail":"Turn not found"}""", code = 404)
        tap("turn_mark")
        composeRule.awaitMain { vm.uiState.value.followupError != null && !vm.uiState.value.saving }
        assertEquals("Too quiet", vm.uiState.value.comment)
        assertNull(
            vm.uiState.value.turn
                ?.followup,
        )
        assertEquals(0, vm.uiState.value.changes)
    }

    @Test
    fun labelsTheTurnAndExplainsIt() {
        val vm = show()
        reply("""{"turn_id":1167,"label":"overheard","labelled_by":"hugo"}""")
        tap("turn_label_overheard")
        composeRule.awaitMain {
            !vm.uiState.value.labelling &&
                vm.uiState.value.turn
                    ?.label != null
        }
        assertEquals("""{"label":"overheard"}""", assertRequest("PUT", "/admin/api/turns/1167/label").body?.utf8())
        composeRule.onNodeWithTag("turn_label_overheard").assertIsSelected()

        reply("""{"detail":"The configured model could not explain this turn."}""", code = 502)
        tap("turn_explain_button")
        composeRule.awaitMain { vm.uiState.value.explainError != null }
        assertRequest("POST", "/admin/api/traces/1167/explain")
        reply("""{"explanation":"It stayed quiet on purpose.","model":"small-model"}""")
        tap("turn_explain_button")
        composeRule.awaitMain { vm.uiState.value.explanation != null }
        composeRule.onNodeWithText("It stayed quiet on purpose.").assertExists()
        composeRule.onNodeWithText("Explained by small-model").assertExists()
        assertNull(vm.uiState.value.explainError)
    }

    @Test
    fun showsWhyAndHowTheTurnRan() {
        show()
        composeRule.onNodeWithText("Why it stayed quiet").performScrollTo().assertExists()
        composeRule.onNodeWithText("Probably wasn't for Mycroft").assertExists()
        composeRule.onNodeWithText("Opened like a request · Spoke to “you”").assertExists()
        composeRule.onNodeWithText("Not recognised").assertExists()
        composeRule.onNodeWithText("Primary model (round 2) · timeout").assertExists()
        composeRule.onNodeWithText("Resolve speaker").assertExists()
        tap("turn_technical_toggle")
        composeRule.onNodeWithText("Request context").assertExists()
    }

    @Test
    fun aTurnWithoutSavedTextOrRoutingStillReads() {
        val turn = BiflokJson.decodeFromString<TurnDetailDto>("""{"id":1,"created_at":"2026-12-17T18:00:00Z","messages":null}""")
        assertTrue(noiseGateFacts(turn).isEmpty())
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TurnDetailScreen(state = TurnDetailUiState(loading = false, turn = turn), actions = TurnDetailActions())
            }
        }
        composeRule.onNodeWithText("No message saved for this turn.").assertExists()
        composeRule.onNodeWithTag("turn_label").assertDoesNotExist()
    }

    private companion object {
        /** A silent voice turn as `GET /admin/api/traces/{id}` sends it. */
        const val DETAIL =
            """{"id":1167,"turn_id":"t","created_at":"2026-12-17T17:55:23+00:00","source":"stream","outcome":"ok",
            "duration_ms":2055.5,"revision":2,"silent":true,"route_reason":"classifier_ignore_low","voice":true,
            "label":null,"labelled_by":null,"labelled_at":null,"followup":null,
            "spans":[{"stage":"identity.resolve","outcome":"household","offset_ms":5.5,"duration_ms":5.5},
            {"stage":"model.primary.2","outcome":"timeout","offset_ms":20.0,"duration_ms":2000.0},
            {"stage":"turn","outcome":"ok","offset_ms":0.0,"duration_ms":2055.5}],
            "messages":{"input":"could you maybe not","output":"","progress":[],"silent":true,"models":null,
            "context":{"satellite_id":"assist_satellite.office"},"diagnostics":[{"stage":"assistant"},
            {"stage":"route.signals","request_opening":true,"second_person":true,"decisive":false,
            "speaker_status":"unknown","word_count":4},
            {"stage":"route.conversation","lane":"silent","reason":"classifier_ignore_low",
            "classifier_reason":"fragment","addressed_to_assistant":null}]}}"""
    }
}
