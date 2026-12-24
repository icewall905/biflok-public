package org.biflok.android.feature.hive

import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test
import java.time.Instant
import java.time.ZoneOffset

class HiveStageTest {
    private val now = Instant.parse("2026-12-23T12:00:00Z").toEpochMilli()

    private fun at(offset: Long) = Instant.ofEpochMilli(now + offset).toString()

    private fun bee(
        id: String,
        state: String,
        updated: Long = -60_000,
        next: Long? = null,
    ) = HiveBee(id = id, state = state, updatedAt = at(updated), nextRunAt = next?.let(::at))

    private fun event(
        kind: String,
        bee: String,
        run: Int,
        outcome: String? = null,
    ) = HiveEvent(
        kind = kind,
        data =
            buildJsonObject {
                put("bee_id", JsonPrimitive(bee))
                put("run_id", JsonPrimitive(run))
                if (outcome != null) put("outcome", JsonPrimitive(outcome))
            },
    )

    private fun place(
        bee: HiveBee,
        flights: Map<String, Flight> = emptyMap(),
        time: Long = now,
    ) = placeOf(bee, flights, time).place

    @Test
    fun everyStateHasOnePlace() {
        assertEquals(HivePlace.Out, place(bee("a", "running")))
        assertEquals(HivePlace.Door, place(bee("a", "needs_you")))
        assertEquals(HivePlace.Back, place(bee("a", "done")))
        assertEquals(HivePlace.Comb, place(bee("a", "done", updated = -BACK_FOR_MILLIS)))
        assertEquals(HivePlace.Comb, place(bee("a", "idle")))
        assertEquals(HivePlace.Comb, place(bee("a", "bogus")))
    }

    @Test
    fun restingBeesAreOrderedByWhoLeavesNextAndReturnedOnesByNewest() {
        val stage =
            hiveStage(
                listOf(
                    bee("never", "idle"),
                    bee("late", "idle", next = 9_000_000),
                    bee("soon", "idle", next = 90_000),
                    bee("old", "done", updated = -900_000),
                    bee("new", "done"),
                ),
                emptyMap(),
                now,
            )
        assertEquals(listOf("soon", "late", "never"), stage[HivePlace.Comb]?.map { it.bee.id })
        assertEquals(listOf("new", "old"), stage[HivePlace.Back]?.map { it.bee.id })
    }

    @Test
    fun theNextToLeaveCanBeJustBackOrNeedYou() {
        val rested = bee("rested", "idle", next = 9_000_000)
        val back = bee("back", "done", next = 240_000)
        val door = bee("door", "needs_you", next = 120_000)
        val out = bee("out", "running", next = 1_000)
        assertEquals("back", nextOut(hiveStage(listOf(rested, back, out), emptyMap(), now))?.id)
        assertEquals("door", nextOut(hiveStage(listOf(rested, back, door), emptyMap(), now))?.id)
        assertNull(nextOut(hiveStage(listOf(out, bee("never", "idle")), emptyMap(), now)))
    }

    @Test
    fun aShortRunStaysInSightThenTheBeeComesHome() {
        val left = applyRunEvent(emptyMap(), event("run.started", "a", 1), now)
        val home = applyRunEvent(left, event("run.finished", "a", 1, "success"), now + 500)
        assertEquals(HivePlace.Out, place(bee("a", "done"), home, now + 1_000))
        assertEquals(HivePlace.Back, place(bee("a", "done"), home, now + MIN_OUT_MILLIS))
        assertEquals(HivePlace.Comb, place(bee("a", "idle"), left, now + 60_000))
        assertSame(left, applyRunEvent(left, event("run.finished", "a", 2, "success"), now))
        assertEquals(emptyMap<String, Flight>(), applyRunEvent(left, event("run.finished", "a", 1, "skipped"), now))
        assertEquals(emptyMap<String, Flight>(), applyRunEvent(left, HiveEvent(HIVE_RESET_EVENT), now))
    }

    @Test
    fun aRunningBeeNamesItsJobNotItsLastResult() {
        val running = bee("a", "running").copy(text = "Old result", automationTitle = "Car search")
        assertEquals("Car search", doingLine(running))
        assertEquals("Car search", beeActivityLine(running))
        assertEquals("Old result", doingLine(running.copy(automationTitle = null)))
        assertEquals("Working on it", doingLine(bee("a", "running")))
        assertEquals("Backup failed", resultLine(bee("a", "needs_you").copy(automationTitle = "Backup")))
    }

    @Test
    fun wordsForJobNextRunAndClock() {
        assertEquals("Reads new mail", jobLine(HiveBee(id = "a", tagline = "Reads new mail.")))
        assertEquals("Finds things out", jobLine(HiveBee(id = "a", description = "Finds things out. More.")))
        assertEquals("Helps where it can", jobLine(HiveBee(id = "a")))
        assertEquals("in 25 min", nextLine(bee("a", "idle", next = 25 * 60_000), now))
        assertEquals("15:00", nextLine(bee("a", "idle", next = 3 * 3_600_000), now, ZoneOffset.UTC))
        assertEquals("Thu 12:00", nextLine(bee("a", "idle", next = 24 * 3_600_000), now, ZoneOffset.UTC))
        assertEquals("Ready when you ask", nextLine(bee("a", "idle"), now))
        assertEquals("0:42", stopwatch(now - 42_000, now))
        assertEquals("1:02:05", stopwatch(now - 3_725_000, now))
        assertEquals("0:00", stopwatch(now + 5_000, now))
    }

    @Test
    fun builtInBeesHaveAPortrait() {
        assertEquals("s2-01", beePortrait("scout", null))
        assertEquals("s6-54", beePortrait("scout", "s6-54"))
        assertNull(beePortrait("mine", " "))
    }
}
