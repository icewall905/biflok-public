package org.biflok.android.feature.hive

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class HiveEventsEffectTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun startsOnCompositionRefreshesDebouncedAndStopsWhenDisabled() {
        val harness = HiveTestHarness()
        try {
            harness.enqueueSse("events_stream.sse")
            val client =
                EventsClient(
                    apiClient = harness.apiClient,
                    reconnectDelayMillis = 5_000L,
                    debounceMillis = 100L,
                )
            var enabled by mutableStateOf(true)
            var refreshes = 0
            composeRule.setContent {
                BiflokTheme(dynamicColor = false) {
                    HiveEventsEffect(
                        eventsClient = client,
                        onRefresh = { refreshes += 1 },
                        enabled = enabled,
                    )
                }
            }

            composeRule.waitUntil(timeoutMillis = 20_000L) { refreshes == 1 }
            assertEquals(1, refreshes)
            assertTrue(client.isRunning())

            composeRule.runOnUiThread { enabled = false }
            composeRule.waitForIdle()
            composeRule.waitUntil(timeoutMillis = 20_000L) { !client.isRunning() }
            assertFalse(client.isRunning())
            client.close()
        } finally {
            harness.close()
        }
    }
}
