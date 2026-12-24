package org.biflok.android.core.ui

import androidx.biometric.BiometricManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
class BiometricPromptInfoTest {
    @Test
    @Config(sdk = [29])
    fun api29UsesWeakBiometricsWithNegativeButton() {
        val info = buildBiometricPromptInfo("Unlock Biflok", "Subtitle")
        assertEquals(
            BiometricManager.Authenticators.BIOMETRIC_WEAK,
            info.allowedAuthenticators,
        )
        assertEquals("Cancel", info.negativeButtonText.toString())
    }

    @Test
    @Config(sdk = [30])
    fun api30UsesDeviceCredentialWithoutNegativeButton() {
        val info = buildBiometricPromptInfo("Unlock Biflok", "Subtitle")
        assertEquals(
            BiometricManager.Authenticators.BIOMETRIC_WEAK or
                BiometricManager.Authenticators.DEVICE_CREDENTIAL,
            info.allowedAuthenticators,
        )
        assertTrue(info.negativeButtonText.isNullOrEmpty())
    }
}
