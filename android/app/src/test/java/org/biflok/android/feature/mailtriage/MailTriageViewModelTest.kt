package org.biflok.android.feature.mailtriage

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.TimeUnit

private fun awaitUntil(
    timeoutMillis: Long = 5_000,
    condition: () -> Boolean,
) {
    val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMillis)
    while (!condition()) {
        check(System.nanoTime() < deadline) { "condition not met within $timeoutMillis ms" }
        Thread.sleep(10)
    }
}

private fun MailTriageOverviewViewModel.awaitOverviewReady() =
    awaitUntil {
        val state = uiState.value
        !state.loading && !state.refreshing
    }

private fun MailTriageActivityViewModel.awaitActivityReady() =
    awaitUntil {
        val state = uiState.value
        !state.loading && !state.refreshing && !state.loadingMore
    }

/** A second page that must never show: its own row and its own cursor. */
private fun stalePageJson(): String {
    val base =
        checkNotNull(MailTriageViewModelTest::class.java.classLoader?.getResource("fixtures/mailtriage/items_page.json")) {
            "Missing mailtriage fixture: items_page.json"
        }.readText()
    return base
        .replace("\"id\": 9001", "\"id\": 5000")
        .replace("\"id\": 9000", "\"id\": 4999")
        .replace("\"id\": 8999", "\"id\": 4998")
        .replace("MjAyNi0xMi0xOVQwODozMDowMFp8ODk5OQ", "stale-cursor")
}

/** Waits for a query's answer; the fake server only counts a request once it has arrived. */
private fun MailTriageTestHarness.awaitRequests(count: Int) = awaitUntil { server.requestCount >= count }

@OptIn(ExperimentalCoroutinesApi::class)
class MailTriageViewModelTest {
    private lateinit var harness: MailTriageTestHarness

    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    @Before
    fun setUp() {
        harness = MailTriageTestHarness()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun overviewLoadsAndSelectsRange() =
        runBlocking {
            harness.enqueueFixture("overview.json")
            harness.enqueueFixture("overview.json")
            val vm = MailTriageOverviewViewModel(harness.repository())
            vm.awaitOverviewReady()

            val first = vm.uiState.value
            assertFalse(first.loading)
            assertEquals("7d", first.range)
            assertEquals(2, first.overview?.profiles?.size)
            assertNull(first.error)
            harness.takeRequest()
            vm.selectRange("30d")
            awaitUntil { !vm.uiState.value.refreshing && !vm.uiState.value.loading }
            val url = harness.takeRequest().url
            assertEquals("/admin/api/mail-triage/overview", url.encodedPath)
            assertEquals("30d", url.queryParameter("range"))
        }

    @Test
    fun overviewForbiddenShowsOwnMailboxesMessage() =
        runBlocking {
            harness.enqueueJson(403, mailTriageFixture("error_403.json"))
            val vm = MailTriageOverviewViewModel(harness.repository())
            vm.awaitOverviewReady()

            val state = vm.uiState.value
            assertFalse(state.loading)
            assertNull(state.overview)
            assertEquals(MAIL_TRIAGE_FORBIDDEN_MESSAGE, state.error)
        }

    @Test
    fun overviewOfflineShowsOfflineMessage() =
        runBlocking {
            harness.server.close()
            val repository = harness.repository()
            val vm = MailTriageOverviewViewModel(repository)
            vm.awaitOverviewReady()
            assertEquals(MAIL_TRIAGE_OFFLINE_MESSAGE, vm.uiState.value.error)
        }

    @Test
    fun overviewStaleRefreshKeepsDataWithInlineError() =
        runBlocking {
            harness.enqueueFixture("overview.json")
            harness.enqueueJson(500, """{"detail":"boom"}""")
            val vm = MailTriageOverviewViewModel(harness.repository())
            vm.awaitOverviewReady()
            assertEquals(
                2,
                vm.uiState.value.overview
                    ?.profiles
                    ?.size,
            )

            vm.refresh()
            awaitUntil { !vm.uiState.value.refreshing }
            val state = vm.uiState.value
            assertEquals(2, state.overview?.profiles?.size)
            assertTrue(state.stale)
            assertEquals("boom", state.error)
        }

    @Test
    fun activityLoadsListAndPager() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            harness.enqueueFixture("items_page_last.json")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()

            val first = vm.uiState.value
            assertFalse(first.loading)
            assertEquals(3, first.items.size)
            assertEquals("MjAyNi0xMi0xOVQwODozMDowMFp8ODk5OQ", first.nextCursor)
            assertTrue(MAIL_TRIAGE_CATEGORIES.contains("marketing"))

            vm.loadMore()
            awaitUntil { !vm.uiState.value.loadingMore }
            val after = vm.uiState.value
            // The last-page fixture repeats one item; the list never shows a row twice.
            assertEquals(3, after.items.size)
            assertNull(after.nextCursor)
            assertFalse(after.loadingMore)
        }

    @Test
    fun activityFiltersGoToTheRequest() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            harness.enqueueFixture("items_page.json")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()

            vm.selectDecision("important")
            harness.awaitRequests(2)
            vm.awaitActivityReady()
            // The first page's request, then the filtered query's.
            harness.takeRequest()
            val url = harness.takeRequest().url
            assertEquals("important", url.queryParameter("decision"))
            assertNull(url.queryParameter("category"))
            assertEquals(3, vm.uiState.value.items.size)
        }

    @Test
    fun activityForbiddenShowsOwnMailboxesMessage() =
        runBlocking {
            harness.enqueueJson(403, mailTriageFixture("error_403.json"))
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()

            val state = vm.uiState.value
            assertTrue(state.items.isEmpty())
            assertEquals(MAIL_TRIAGE_FORBIDDEN_MESSAGE, state.error)
        }

    @Test
    fun overviewRangeFailureDropsTheOldRangeData() =
        runBlocking {
            harness.enqueueFixture("overview.json")
            harness.enqueueJson(500, """{"detail":"boom"}""")
            val vm = MailTriageOverviewViewModel(harness.repository())
            vm.awaitOverviewReady()
            assertEquals(
                2,
                vm.uiState.value.overview
                    ?.profiles
                    ?.size,
            )

            vm.selectRange("24h")
            // The previous range's numbers never sit under the new range's label.
            assertNull(vm.uiState.value.overview)
            assertTrue(vm.uiState.value.loading)
            vm.awaitOverviewReady()

            val state = vm.uiState.value
            assertEquals("24h", state.range)
            assertNull(state.overview)
            assertFalse(state.loading)
            assertEquals("boom", state.error)
        }

    @Test
    fun activityFilterFailureShowsLoadingThenErrorWithoutOldRows() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            harness.enqueueJson(500, """{"detail":"boom"}""")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()
            assertEquals(3, vm.uiState.value.items.size)

            vm.selectDecision("deferred")
            assertTrue(
                vm.uiState.value.items
                    .isEmpty(),
            )
            assertTrue(vm.uiState.value.loading)
            vm.awaitActivityReady()

            val state = vm.uiState.value
            assertEquals("deferred", state.decision)
            assertTrue(state.items.isEmpty())
            assertFalse(state.stale)
            assertEquals("boom", state.error)
        }

    @Test
    fun activitySearchFailureClearsTheListInsteadOfShowingOldResults() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            harness.enqueueJson(503, """{"detail":"down"}""")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()

            vm.setSearch("ada")
            harness.awaitRequests(2)
            awaitUntil { vm.uiState.value.search == "ada" && vm.uiState.value.error != null }
            val state = vm.uiState.value
            assertTrue(state.items.isEmpty())
            assertEquals("ada", state.search)
            assertEquals("down", state.error)
        }

    @Test
    fun activityCategoryChangeDuringLoadMoreDropsTheStalePage() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            // The page for the old query is held until the category has changed; one page is
            // enough for the new query.
            harness.enqueueDelayedJson(200, stalePageJson(), delayMillis = 1_500)
            harness.enqueueFixture("items_page.json")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()
            harness.takeRequest()

            vm.loadMore()
            harness.awaitRequests(2)
            vm.selectCategory("marketing")

            // The stale page lands well after the change; wait past its delay.
            Thread.sleep(2_000)
            harness.awaitRequests(3)
            awaitUntil { !vm.uiState.value.loading && !vm.uiState.value.loadingMore && !vm.uiState.value.refreshing }

            val state = vm.uiState.value
            assertEquals("marketing", state.category)
            // Neither the stale row (5000) nor its cursor may land.
            assertEquals(listOf<Long>(9001L, 9000L, 8999L), state.items.map { it.id })
            assertEquals("MjAyNi0xMi0xOVQwODozMDowMFp8ODk5OQ", state.nextCursor)
            assertFalse(state.loadingMore)
            assertNull(state.loadMoreError)

            harness.takeRequest()
            val last = harness.takeRequest().url
            assertEquals("marketing", last.queryParameter("category"))
            assertNull(last.queryParameter("cursor"))
        }

    @Test
    fun activityDoesNotPageWhileRefreshing() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            harness.enqueueFixture("items_page.json")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()
            harness.takeRequest()

            vm.refresh()
            vm.loadMore()
            harness.awaitRequests(2)
            vm.awaitActivityReady()
            // Only the refresh went out; loadMore was refused while it ran.
            checkNotNull(harness.server.takeRequest(2, java.util.concurrent.TimeUnit.SECONDS))
            assertNull(harness.server.takeRequest(200, java.util.concurrent.TimeUnit.MILLISECONDS))
        }

    @Test
    fun activityOpensWithTheGivenFiltersOnce() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            harness.enqueueFixture("items_page.json")
            harness.enqueueFixture("items_page.json")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()
            harness.takeRequest()

            vm.applyFilters(decision = "important", category = null, search = " ")
            harness.awaitRequests(2)
            awaitUntil { vm.uiState.value.decision == "important" && !vm.uiState.value.loading && !vm.uiState.value.refreshing }
            val url = harness.takeRequest().url
            assertEquals("important", url.queryParameter("decision"))
            assertNull(url.queryParameter("q"))

            vm.applyFilters(decision = "important", category = "marketing", search = "ada")
            harness.awaitRequests(3)
            awaitUntil { vm.uiState.value.category == "marketing" && vm.uiState.value.search == "ada" && !vm.uiState.value.loading }
            harness.takeRequest()

            // A recomposition with the same route filters asks for nothing.
            vm.applyFilters(decision = "important", category = "marketing", search = "ada")
            assertNull(harness.server.takeRequest(500, java.util.concurrent.TimeUnit.MILLISECONDS))
        }

    @Test
    fun activityLoadMoreFailureShowsRetry() =
        runBlocking {
            harness.enqueueFixture("items_page.json")
            harness.enqueueJson(500, """{"detail":"boom"}""")
            val vm = MailTriageActivityViewModel(harness.repository())
            vm.awaitActivityReady()

            vm.loadMore()
            awaitUntil { !vm.uiState.value.loadingMore }
            val state = vm.uiState.value
            assertEquals(3, state.items.size)
            assertEquals("boom", state.loadMoreError)
        }
}
