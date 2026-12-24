package org.biflok.android.feature.auth

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ServerUrlValidatorTest {
    private fun valid(raw: String): String =
        when (val result = ServerUrlValidator.validate(raw)) {
            is ServerUrlValidation.Valid -> result.normalized
            is ServerUrlValidation.Invalid -> error("Expected valid URL for $raw, got: ${result.message}")
        }

    private fun invalid(raw: String): String =
        when (val result = ServerUrlValidator.validate(raw)) {
            is ServerUrlValidation.Invalid -> result.message
            is ServerUrlValidation.Valid -> error("Expected invalid URL for $raw, got: ${result.normalized}")
        }

    @Test
    fun acceptsHttpsAndNormalizesTrailingSlash() {
        assertEquals("https://biflok.example", valid("  https://biflok.example/  "))
        assertEquals("https://biflok.example/admin/api", valid("https://biflok.example/admin/api/"))
        assertEquals("https://example.com:8443", valid("HTTPS://Example.COM:8443"))
    }

    @Test
    fun acceptsCleartextOnlyForConfigHosts() {
        assertEquals("http://192.0.2.166:5992", valid("http://192.0.2.166:5992"))
        assertEquals("http://localhost:5992", valid("http://localhost:5992"))
        assertEquals("http://10.0.2.2:5992", valid("http://10.0.2.2:5992/"))
        assertEquals("http://localhost:5992", valid("http://LOCALHOST:5992"))
    }

    @Test
    fun rejectsPlainHttpForOtherHosts() {
        val message = invalid("http://example.com")
        assertTrue(message.contains("http://"))
        assertTrue(message.contains("192.0.2.166"))
        invalid("http://192.168.1.50:5992")
        invalid("http://127.0.0.1:5992")
        invalid("http://biflok.example")
    }

    @Test
    fun rejectsMalformedAndUnsafeUrls() {
        assertTrue(invalid("").contains("Enter"))
        assertTrue(invalid("   ").contains("Enter"))
        assertTrue(invalid("not a url").contains("valid server URL"))
        assertTrue(invalid("ftp://biflok.example").contains("valid server URL"))
        invalid("http://")
        invalid("https://")
        assertTrue(invalid("https://user:pass@biflok.example").contains("username and password"))
        assertTrue(invalid("https://biflok.example/?x=1").contains("query or fragment"))
        assertTrue(invalid("https://biflok.example/#frag").contains("query or fragment"))
    }
}
