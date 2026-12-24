package org.biflok.android.feature.auth

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTextReplacement
import org.biflok.android.core.ui.theme.BiflokTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class SignInScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun showsFieldsPasswordToggleErrorAndSignInAction() {
        var state by
            mutableStateOf(
                SignInUiState(
                    serverUrl = "https://biflok.example",
                    username = "hugo",
                    password = "s3cret-pass",
                    showPassword = false,
                    error = "Invalid username or password.",
                ),
            )
        var signInClicks = 0
        var passwordEdits = ""
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                SignInScreen(
                    state = state,
                    onServerUrlChange = { state = state.copy(serverUrl = it) },
                    onUsernameChange = { state = state.copy(username = it) },
                    onPasswordChange = {
                        passwordEdits = it
                        state = state.copy(password = it)
                    },
                    onTogglePasswordVisibility = { state = state.copy(showPassword = !state.showPassword) },
                    onSignIn = { signInClicks += 1 },
                )
            }
        }

        composeRule.onNodeWithText("Server URL").assertExists()
        composeRule.onNodeWithText("https://biflok.example").assertExists()
        composeRule.onNodeWithText("Username").assertExists()
        composeRule.onNodeWithText("hugo").assertExists()
        composeRule.onNodeWithText("Password").assertExists()
        composeRule.onNodeWithText("Invalid username or password.").assertExists()
        composeRule.onNodeWithTag("sign_in_error").assertExists()

        composeRule.onNodeWithContentDescription("Show password", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithTag("password_toggle", useUnmergedTree = true).performSemanticsAction(SemanticsActions.OnClick)
        composeRule.waitForIdle()
        composeRule.onNodeWithContentDescription("Hide password", useUnmergedTree = true).assertExists()
        composeRule.onNodeWithContentDescription("Show password", useUnmergedTree = true).assertDoesNotExist()
        assertTrue(state.showPassword)

        composeRule.onNodeWithTag("password_field").performTextReplacement("new-pass")
        composeRule.waitForIdle()
        assertEquals("new-pass", passwordEdits)

        composeRule.onNodeWithTag("sign_in_button").performScrollTo().performClick()
        composeRule.waitForIdle()
        assertEquals(1, signInClicks)
    }

    @Test
    fun submittingDisablesButtonAndShowsProgressLabel() {
        composeRule.setContent {
            BiflokTheme(dynamicColor = false) {
                SignInScreen(
                    state = SignInUiState(submitting = true),
                    onServerUrlChange = {},
                    onUsernameChange = {},
                    onPasswordChange = {},
                    onTogglePasswordVisibility = {},
                    onSignIn = {},
                )
            }
        }

        composeRule.onNodeWithText("Signing in…").assertExists()
        composeRule.onNodeWithTag("sign_in_button").assertIsNotEnabled()
    }
}
