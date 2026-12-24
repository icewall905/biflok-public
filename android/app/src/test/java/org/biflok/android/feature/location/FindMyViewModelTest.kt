package org.biflok.android.feature.location

import kotlinx.coroutines.runBlocking
import org.biflok.android.feature.me.MeMainDispatcherRule
import org.biflok.android.feature.me.MeTestHarness
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test

class FindMyViewModelTest {
    @get:Rule
    val mainDispatcherRule = MeMainDispatcherRule()

    private lateinit var harness: MeTestHarness

    @Before
    fun setUp() {
        harness = MeTestHarness()
    }

    private val created = mutableListOf<FindMyViewModel>()

    @After
    fun tearDown() {
        runBlocking { created.forEach { it.awaitIdle() } }
        harness.close()
    }

    private suspend fun loaded(fixture: String): FindMyViewModel {
        harness.enqueueLocation(fixture)
        val viewModel = FindMyViewModel(harness.locationRepository())
        created += viewModel
        waitUntil { viewModel.uiState.value.loaded }
        harness.takeRequest()
        return viewModel
    }

    @Test
    fun loadsPeopleAndHome() =
        runBlocking {
            val viewModel = loaded("find.json")

            val state = viewModel.uiState.value
            assertEquals(listOf("Hugo", "Ava"), state.people.map { it.name })
            assertEquals(48.85, state.home?.lat)
            assertNull(state.error)
        }

    @Test
    fun selectingCentresAndBumpsTheFocus() =
        runBlocking {
            val viewModel = loaded("find.json")

            viewModel.select("ava")
            viewModel.select("ava")

            assertEquals("ava", viewModel.uiState.value.selectedKey)
            assertEquals(2, viewModel.uiState.value.focusVersion)
        }

    @Test
    fun failedRefreshKeepsWhatWasShown() =
        runBlocking {
            val viewModel = loaded("find.json")

            harness.enqueueRaw(500, """{"detail": "Biflok is unavailable."}""")
            viewModel.refresh()
            waitUntil { !viewModel.uiState.value.refreshing }
            harness.takeRequest()

            val state = viewModel.uiState.value
            assertEquals(2, state.people.size)
            assertEquals("Biflok is unavailable.", state.error)
        }

    @Test
    fun refreshDropsASelectionWhoStoppedSharing() =
        runBlocking {
            val viewModel = loaded("find.json")
            viewModel.select("ava")

            harness.enqueueLocation("find_empty.json")
            viewModel.refresh()
            waitUntil { !viewModel.uiState.value.refreshing }
            harness.takeRequest()

            assertTrue(
                viewModel.uiState.value.people
                    .isEmpty(),
            )
            assertNull(viewModel.uiState.value.selectedKey)
        }
}
