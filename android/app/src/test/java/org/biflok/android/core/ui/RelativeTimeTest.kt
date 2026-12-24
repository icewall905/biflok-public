package org.biflok.android.core.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.time.Instant
import java.time.ZoneId
import java.util.Locale

class RelativeTimeTest {
    private val now = Instant.parse("2026-12-16T14:32:00Z")

    @Test
    fun parsesUtcAndOffsetIsoInstants() {
        assertEquals(Instant.parse("2026-12-16T14:29:00Z"), parseServerInstant("2026-12-16T14:29:00Z"))
        assertEquals(Instant.parse("2026-12-16T14:29:00Z"), parseServerInstant("2026-12-16T14:29:00+00:00"))
        assertNull(parseServerInstant("not-a-time"))
        assertNull(parseServerInstant(""))
    }

    @Test
    fun relativeTimeUsesMinuteHoursDays() {
        assertEquals("just now", relativeTime("2026-12-16T14:31:40Z", now))
        assertEquals("3 min ago", relativeTime("2026-12-16T14:29:00Z", now))
        assertEquals("2 hr ago", relativeTime("2026-12-16T12:30:00Z", now))
        assertEquals("4 d ago", relativeTime("2026-12-12T14:30:00Z", now))
        assertEquals("2 wk ago", relativeTime("2026-12-02T14:30:00Z", now))
        assertEquals("2 mo ago", relativeTime("2026-10-16T14:30:00Z", now))
    }

    @Test
    fun relativeTimeThresholdsAroundOneMinute() {
        assertEquals("just now", relativeTime("2026-12-16T14:31:16Z", now))
        assertEquals("just now", relativeTime("2026-12-16T14:31:15Z", now))
        assertEquals("just now", relativeTime("2026-12-16T14:31:01Z", now))
        assertEquals("1 min ago", relativeTime("2026-12-16T14:31:00Z", now))
        assertEquals("in a moment", relativeTime("2026-12-16T14:32:44Z", now))
        assertEquals("in a moment", relativeTime("2026-12-16T14:32:45Z", now))
        assertEquals("in a moment", relativeTime("2026-12-16T14:32:59Z", now))
        assertEquals("in 1 min", relativeTime("2026-12-16T14:33:00Z", now))
    }

    @Test
    fun relativeTimeHandlesFutureAndInvalidInput() {
        assertEquals("in a moment", relativeTime("2026-12-16T14:32:10Z", now))
        assertEquals("in 10 min", relativeTime("2026-12-16T14:42:00Z", now))
        assertEquals("in 2 hr", relativeTime("2026-12-16T16:32:00Z", now))
        assertEquals("bad timestamp", relativeTime("bad timestamp", now))
    }

    @Test
    fun absoluteTimeFormatsInRequestedZone() {
        assertEquals(
            "16 Dec 2026, 14:29 UTC",
            absoluteTime("2026-12-16T14:29:00Z", ZoneId.of("UTC"), Locale.ENGLISH),
        )
    }
}
