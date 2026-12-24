package org.biflok.android.feature.location

import androidx.compose.foundation.layout.Box
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class FindMyScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val find: FindDto = BiflokJson.decodeFromString(FindDto.serializer(), locationFixture("find.json"))

    @Test
    fun listsPeopleUnderTheMapAndSelectsOnTap() {
        val selected = mutableListOf<String>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                FindMyScreen(
                    state = FindMyUiState(loading = false, loaded = true, people = find.people, home = find.home),
                    onRefresh = {},
                    onSelect = { selected += it },
                    onOpenLocationSettings = {},
                    map = { modifier -> Box(modifier.testTag("map_placeholder")) },
                )
            }
        }

        composeRule.onNodeWithTag("map_placeholder").assertIsDisplayed()
        composeRule.onNodeWithText("Hugo (you)").assertIsDisplayed()
        composeRule.onNodeWithText("At home").assertIsDisplayed()
        composeRule.onNodeWithText("4.8 km from home").assertIsDisplayed()
        composeRule.onNodeWithText("81%").assertIsDisplayed()
        composeRule.onNodeWithTag("find_my_person_ava").performClick()
        assertEquals(listOf("ava"), selected)
    }

    @Test
    fun emptyStateLeadsToLocationSharing() {
        var opened = 0
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                FindMyScreen(
                    state = FindMyUiState(loading = false, loaded = true),
                    onRefresh = {},
                    onSelect = {},
                    onOpenLocationSettings = { opened++ },
                    map = { modifier -> Box(modifier.testTag("map_placeholder")) },
                )
            }
        }

        composeRule.onNodeWithTag("find_my_empty").assertIsDisplayed()
        composeRule.onNodeWithText("Location sharing").performClick()
        assertEquals(1, opened)
    }

    @Test
    fun homeStatusReadsNicely() {
        val base = find.people.first()
        assertEquals("At home", homeStatus(base))
        assertEquals("850 m from home", homeStatus(base.copy(atHome = false, distanceHomeM = 850.4)))
        assertEquals("12.3 km from home", homeStatus(base.copy(atHome = false, distanceHomeM = 12_340.0)))
        assertEquals("250 km from home", homeStatus(base.copy(atHome = false, distanceHomeM = 250_000.0)))
        assertNull(homeStatus(base.copy(atHome = null, distanceHomeM = null)))
        assertEquals("A", initialOf(" ava"))
        assertEquals("?", initialOf(""))
    }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w411dp-h891dp")
class LocationSettingsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val server: LocationStateDto =
        BiflokJson.decodeFromString(LocationStateDto.serializer(), locationFixture("location_on.json"))

    @Test
    fun switchesAndChipsCallTheirActions() {
        val calls = mutableListOf<String>()
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                LocationSettingsScreen(
                    state = LocationSettingsUiState(loading = false, localSharing = true, server = server),
                    permissions = LocationPermissions(foreground = true, background = false),
                    actions =
                        LocationSettingsActions(
                            onSharingChange = { calls += "sharing:$it" },
                            onIntervalChange = { calls += "interval:$it" },
                            onShareHaChange = { calls += "ha:$it" },
                            onToggleViewer = { calls += "viewer:$it" },
                            onAllowAllTheTime = { calls += "background" },
                        ),
                )
            }
        }

        composeRule.onNodeWithTag("location_sharing_switch").performScrollTo().performClick()
        composeRule.onNodeWithTag("location_interval_60").performScrollTo().performClick()
        composeRule.onNodeWithTag("location_share_ha").performScrollTo().performClick()
        composeRule.onNodeWithTag("location_viewer_bo").performScrollTo().performClick()
        composeRule.onNodeWithTag("location_allow_all_the_time").performScrollTo().performClick()

        assertEquals(listOf("sharing:false", "interval:60", "ha:true", "viewer:bo", "background"), calls)
    }

    @Test
    fun deniedPermissionShowsTheHint() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                LocationSettingsScreen(
                    state = LocationSettingsUiState(loading = false, server = server, permissionDenied = true),
                    permissions = LocationPermissions(foreground = false),
                    actions = LocationSettingsActions(),
                )
            }
        }

        composeRule.onNodeWithTag("location_permission_hint").assertIsDisplayed()
        composeRule.onNodeWithText("Open app settings").assertIsDisplayed()
    }
}
