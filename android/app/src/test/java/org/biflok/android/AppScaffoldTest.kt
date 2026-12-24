package org.biflok.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

class AppScaffoldTest {
    @Test
    fun buildConfigMatchesPlan() {
        assertEquals("org.biflok.android", BuildConfig.APPLICATION_ID)
        // The version comes from android/version.properties; the code is major*10000+minor*100+patch.
        val name =
            File("../version.properties")
                .readLines()
                .first { it.startsWith("VERSION_NAME=") }
                .substringAfter('=')
                .trim()
        assertEquals(name, BuildConfig.VERSION_NAME)
        val (major, minor, patch) = name.split('.').map(String::toInt)
        assertEquals(major * 10_000 + minor * 100 + patch, BuildConfig.VERSION_CODE)
    }

    @Test
    fun manifestDisallowsBackupAndPointsAtSecurityConfig() {
        val manifest = File("src/main/AndroidManifest.xml").readText()

        assertTrue(manifest.contains("android:allowBackup=\"false\""))
        assertTrue(manifest.contains("android:dataExtractionRules=\"@xml/data_extraction_rules\""))
        assertTrue(manifest.contains("android:networkSecurityConfig=\"@xml/network_security_config\""))
    }

    @Test
    fun manifestDeclaresNetworkPermissionsAndWireGuardVisibility() {
        val document =
            DocumentBuilderFactory
                .newInstance()
                .newDocumentBuilder()
                .parse(File("src/main/AndroidManifest.xml"))

        val permissions = document.getElementsByTagName("uses-permission")
        val permissionNames =
            (0 until permissions.length)
                .map { (permissions.item(it) as Element).getAttribute("android:name") }
                .toSet()
        assertTrue(permissionNames.contains("android.permission.INTERNET"))
        assertTrue(permissionNames.contains("android.permission.ACCESS_NETWORK_STATE"))
        assertTrue(permissionNames.contains("android.permission.POST_NOTIFICATIONS"))
        assertTrue(permissionNames.contains("android.permission.RECORD_AUDIO"))

        val queriedPackages = document.getElementsByTagName("package")
        val packageNames =
            (0 until queriedPackages.length)
                .map { (queriedPackages.item(it) as Element).getAttribute("android:name") }
                .toSet()
        assertTrue(packageNames.contains("com.wireguard.android"))
    }

    @Test
    fun manifestDeclaresBiflokDeepLinkFilterOnMainActivity() {
        val document =
            DocumentBuilderFactory
                .newInstance()
                .newDocumentBuilder()
                .parse(File("src/main/AndroidManifest.xml"))
        val activities = document.getElementsByTagName("activity")
        val mainActivity =
            (0 until activities.length)
                .map { activities.item(it) as Element }
                .first { it.getAttribute("android:name") == ".MainActivity" }
        val filters = mainActivity.getElementsByTagName("intent-filter")
        val hasBiflokView =
            (0 until filters.length).any { index ->
                val filter = filters.item(index) as Element
                val actions =
                    (0 until filter.getElementsByTagName("action").length)
                        .map { filter.getElementsByTagName("action").item(it) as Element }
                        .map { it.getAttribute("android:name") }
                        .toSet()
                val categories =
                    (0 until filter.getElementsByTagName("category").length)
                        .map { filter.getElementsByTagName("category").item(it) as Element }
                        .map { it.getAttribute("android:name") }
                        .toSet()
                val schemes =
                    (0 until filter.getElementsByTagName("data").length)
                        .map { filter.getElementsByTagName("data").item(it) as Element }
                        .map { it.getAttribute("android:scheme") }
                        .toSet()
                "android.intent.action.VIEW" in actions &&
                    "android.intent.category.DEFAULT" in categories &&
                    "android.intent.category.BROWSABLE" in categories &&
                    "biflok" in schemes
            }
        assertTrue(hasBiflokView)
    }

    @Test
    fun networkSecurityConfigAllowsCleartextOnlyForLocalHosts() {
        val document =
            DocumentBuilderFactory
                .newInstance()
                .newDocumentBuilder()
                .parse(File("src/main/res/xml/network_security_config.xml"))
        val baseConfig = document.getElementsByTagName("base-config").item(0) as Element
        assertEquals("false", baseConfig.getAttribute("cleartextTrafficPermitted"))

        val domainConfigs = document.getElementsByTagName("domain-config")
        assertEquals(1, domainConfigs.length)
        val domainConfig = domainConfigs.item(0) as Element
        assertEquals("true", domainConfig.getAttribute("cleartextTrafficPermitted"))

        val domains = domainConfig.getElementsByTagName("domain")
        val hostnames =
            (0 until domains.length)
                .map {
                    (domains.item(it) as Element).textContent.trim()
                }.toSet()
        assertEquals(setOf("192.0.2.166", "localhost", "10.0.2.2"), hostnames)
    }
}
