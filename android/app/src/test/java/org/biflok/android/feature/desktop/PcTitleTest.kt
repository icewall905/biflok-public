package org.biflok.android.feature.desktop

import org.junit.Assert.assertEquals
import org.junit.Test

class PcTitleTest {
    private fun item(deviceName: String?) =
        SessionItem("a", "hugo", "Hugo", "kde-wayland", "0.1.0", "2026-12-17T09:00:00Z", deviceName = deviceName)

    @Test
    fun aNamedComputerShowsItsName() {
        assertEquals("Hugo's Laptop", pcTitle(item("Laptop")))
    }

    @Test
    fun anUnnamedComputerIsTheOwnersPc() {
        assertEquals("Hugo's PC", pcTitle(item(null)))
        assertEquals("Hugo's PC", pcTitle(item("  ")))
    }

    @Test
    fun theNameIsReadFromTheSessionsList() {
        val json =
            """{"id":"a","person":"hugo","person_name":"Hugo","platform":"kde-wayland",""" +
                """"client_version":"0.1.0","started_at":"2026-12-17T09:00:00Z","device_name":"workpc"}"""
        assertEquals("workpc", RemoteJson.decodeFromString(SessionItem.serializer(), json).deviceName)
    }
}
