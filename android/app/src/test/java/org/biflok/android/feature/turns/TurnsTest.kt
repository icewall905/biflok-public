package org.biflok.android.feature.turns

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.CookieJar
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
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class TurnsTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val server = MockWebServer()

    @Before
    fun setUp() = server.start()

    @After
    fun tearDown() = server.close()

    private fun viewModel(): TurnsViewModel =
        TurnsViewModel(
            TurnsRepository(
                ApiClient(
                    serverUrl = "http://localhost:${server.port}",
                    cookieJar = CookieJar.NO_COOKIES,
                    enableLogging = false,
                    retryDelayMillis = 1,
                ),
            ),
        )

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

    /** A row as `GET /admin/api/traces` sends it, with fields the app does not use. */
    private fun row(id: Int) =
        """{"id":$id,"turn_id":"t$id","created_at":"2026-12-17T17:50:13.820090+00:00","source":"stream","outcome":"ok",
        "duration_ms":2400.5,"revision":2,"spans":[],"silent":null,"route_reason":null,"voice":true,"followup":null,
        "input":"said $id","output":"answered $id","origin":{"area":"office","person":"hugo","trust":"known"}}"""

    private fun page(ids: IntProgression) = ids.joinToString(",", "[", "]") { row(it) }

    private fun query(name: String): String? = server.takeRequest(5, TimeUnit.SECONDS)!!.url.queryParameter(name)

    @Test
    fun loadsPagesAndFiltersBySource() {
        reply(page(60 downTo 36))
        val vm = viewModel()
        composeRule.awaitMain { !vm.uiState.value.loading }
        assertEquals(25, vm.uiState.value.turns.size)
        assertTrue(vm.uiState.value.hasMore)
        server.takeRequest().url.let { url ->
            assertEquals("/admin/api/traces", url.encodedPath)
            assertNull(url.queryParameter("source"))
        }

        reply(page(35 downTo 30))
        vm.loadMore()
        composeRule.awaitMain { !vm.uiState.value.loadingMore }
        assertEquals(
            (60L downTo 30L).toList(),
            vm.uiState.value.turns
                .map { it.id },
        )
        assertTrue(!vm.uiState.value.hasMore)
        assertEquals("36", query("before"))

        reply("[]")
        vm.selectFilter(TurnFilter.Desktop)
        composeRule.awaitMain { !vm.uiState.value.loading }
        assertTrue(
            vm.uiState.value.turns
                .isEmpty(),
        )
        assertEquals("desktop", query("source"))
    }

    @Test
    fun searchesOnlyWhenSubmittedAndInTheChosenText() {
        reply(page(3 downTo 1))
        val vm = viewModel()
        composeRule.awaitMain { !vm.uiState.value.loading }
        server.takeRequest()

        vm.onSearchTextChange("  office lamp ")
        assertEquals(1, server.requestCount)
        reply("[]")
        vm.submitSearch()
        composeRule.awaitMain { !vm.uiState.value.loading }
        server.takeRequest().url.let { url ->
            assertEquals("office lamp", url.queryParameter("search"))
            assertEquals("input", url.queryParameter("scope"))
        }
        reply("[]")
        vm.selectScope(TurnSearchScope.Output)
        composeRule.awaitMain { !vm.uiState.value.loading }
        assertEquals("output", query("scope"))

        reply(page(3 downTo 1))
        vm.clearSearch()
        composeRule.awaitMain { !vm.uiState.value.loading }
        server.takeRequest().url.let { url ->
            assertNull(url.queryParameter("search"))
            assertNull(url.queryParameter("scope"))
        }
    }

    @Test
    fun markedTurnsComeFromTheFollowupList() {
        reply("[]")
        val vm = viewModel()
        composeRule.awaitMain { !vm.uiState.value.loading }
        server.takeRequest()
        reply(
            """[{"id":7,"created_at":"2026-12-17T17:50:13+00:00","source":"stream","outcome":"ok","duration_ms":10.0,
            "comment":"Wrong room","marked_by":"hugo","marked_at":"2026-12-17T18:00:00+00:00",
            "updated_at":"2026-12-17T18:00:00+00:00","input":"Lamp on","output":"Done"},
            {"id":6,"created_at":"2026-12-17T17:50:13+00:00","source":"stream","outcome":"ok","duration_ms":10.0,
            "comment":null,"marked_by":"hugo","marked_at":"2026-12-17T18:00:00+00:00",
            "updated_at":"2026-12-17T18:00:00+00:00","input":null,"output":null}]""",
        )
        vm.selectFilter(TurnFilter.Marked)
        composeRule.awaitMain { !vm.uiState.value.loading }
        assertEquals("/admin/api/followups", server.takeRequest().url.encodedPath)
        assertEquals(
            listOf(7L, 6L),
            vm.uiState.value.turns
                .map { it.id },
        )
        assertEquals(
            "Wrong room",
            vm.uiState.value.turns[0]
                .followup
                ?.comment,
        )
        assertTrue(!vm.uiState.value.hasMore)
    }

    @Test
    fun aMarkMadeOnTheTurnsPageShowsInTheList() {
        reply(page(3 downTo 1))
        val vm = viewModel()
        composeRule.awaitMain { !vm.uiState.value.loading }
        reply(row(2).replace("\"followup\":null", "\"label\":\"overheard\",\"followup\":{\"turn_id\":2,\"comment\":\"Odd\"}"))
        vm.reload(2)
        composeRule.awaitMain {
            vm.uiState.value.turns[1]
                .followup != null
        }
        assertEquals(
            "overheard",
            vm.uiState.value.turns[1]
                .label,
        )
        assertEquals(
            "said 2",
            vm.uiState.value.turns[1]
                .input,
        )
        assertNull(
            vm.uiState.value.turns[0]
                .followup,
        )
    }

    @Test
    fun aRefusalIsShown() {
        reply("""{"detail":"Admins only"}""", code = 403)
        val vm = viewModel()
        composeRule.awaitMain { !vm.uiState.value.loading }
        assertEquals("Admins only", vm.uiState.value.error)
    }

    @Test
    fun screenShowsWhatWasSaidAndHowItEnded() {
        var older = 0
        val opened = mutableListOf<Long>()
        val long = List(20) { "line $it" }.joinToString("\n")
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                TurnsScreen(
                    state =
                        TurnsUiState(
                            loading = false,
                            hasMore = true,
                            turns =
                                listOf(
                                    TurnDto(id = 2, createdAt = "2026-12-17T18:05:00Z", source = "desktop", outcome = "step_cap"),
                                    TurnDto(
                                        id = 1,
                                        createdAt = "2026-12-17T18:00:00Z",
                                        source = "stream",
                                        outcome = "ok",
                                        durationMs = 2400.0,
                                        input = "Turn off the light",
                                        output = long,
                                        origin = TurnOrigin(satellite = "assist_satellite.office_assist_satellite", person = "hugo"),
                                    ),
                                ),
                        ),
                    onRefresh = {},
                    onFilterChange = {},
                    onLoadMore = { older += 1 },
                    onOpen = { opened += it },
                    search = TurnSearchActions(),
                )
            }
        }
        composeRule.onNodeWithText("Ran out of steps").assertExists()
        composeRule.onNodeWithText("No message saved for this turn.").assertExists()
        composeRule.onNodeWithText("Turn off the light").assertExists()
        composeRule.onNodeWithText("Office · Hugo · 2.4 s").assertExists()
        composeRule.onNodeWithText("Turn off the light").performClick()
        assertEquals(listOf(1L), opened)
        composeRule.onNodeWithTag("turns_more").performScrollTo().performClick()
        assertEquals(1, older)
        assertTrue(composeRule.onAllNodesWithText("No turns").fetchSemanticsNodes().isEmpty())
    }
}
