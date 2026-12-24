package org.biflok.android.feature.hive

import org.biflok.android.core.ui.StatePillTone
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HiveFormatTest {
    @Test
    fun statePillMapsServerStatesToIdleWorkingWaitingFailed() {
        assertEquals(StateDisplay("Idle", StatePillTone.Idle), beeStateDisplay("idle"))
        assertEquals(StateDisplay("Idle", StatePillTone.Idle), beeStateDisplay("done"))
        assertEquals(StateDisplay("Working", StatePillTone.Working), beeStateDisplay("running"))
        assertEquals(StateDisplay("Working", StatePillTone.Working), beeStateDisplay("researching"))
        assertEquals(StateDisplay("Waiting", StatePillTone.Waiting), beeStateDisplay("needs_you"))
        assertEquals(StateDisplay("Failed", StatePillTone.Failed), beeStateDisplay("failed"))
        assertTrue(isWorkingState("probing"))
        assertFalse(isWorkingState("needs_you"))
    }

    @Test
    fun beeActivityLineUsesTextAndMoodFallbacks() {
        val running =
            HiveBee(
                id = "scout",
                state = "running",
                text = "Checking releases",
                mood = "curious",
                automations = 1,
            )
        assertEquals("Checking releases · feeling curious", beeActivityLine(running))

        val idle =
            HiveBee(
                id = "scout",
                state = "idle",
                text = "",
                mood = "content",
                automations = 1,
            )
        assertEquals("Resting between jobs", beeActivityLine(idle))

        val ready = HiveBee(id = "new", state = "idle", text = "", mood = null, automations = 0)
        assertEquals("Ready when you are", beeActivityLine(ready))

        val waiting = HiveBee(id = "pip", state = "needs_you", text = "Needs a nudge", mood = "sad")
        assertEquals("Needs a look: Needs a nudge", beeActivityLine(waiting))
    }

    @Test
    fun filtersAllWorkingPetsAndMine() {
        val bees =
            listOf(
                HiveBee(id = "scout", state = "running", kind = "bee", ownerPerson = "hugo"),
                HiveBee(id = "archivist", state = "idle", kind = "bee", ownerPerson = "alex"),
                HiveBee(id = "pip", state = "idle", kind = "pet", ownerPerson = "hugo"),
            )
        assertEquals(listOf("scout", "archivist", "pip"), filterBees(bees, HiveFilter.All, "hugo").map { it.id })
        assertEquals(listOf("scout"), filterBees(bees, HiveFilter.Working, "hugo").map { it.id })
        assertEquals(listOf("pip"), filterBees(bees, HiveFilter.Pets, "hugo").map { it.id })
        assertEquals(listOf("scout", "pip"), filterBees(bees, HiveFilter.Mine, "hugo").map { it.id })
        assertEquals(emptyList<HiveBee>(), filterBees(bees, HiveFilter.Mine, null))
    }

    @Test
    fun durationOutcomeAndTriggerWords() {
        assertEquals("850 ms", durationLabel(850.0))
        assertEquals("4.2 s", durationLabel(4200.5))
        assertEquals("12 s", durationLabel(12_400.0))
        assertEquals("1 min 5 s", durationLabel(65_000.0))
        assertEquals("", durationLabel(null))

        assertEquals("Finished", runOutcomeDisplay("success").label)
        assertEquals(StatePillTone.Failed, runOutcomeDisplay("failed").tone)
        assertEquals("Ran out of budget", runOutcomeDisplay("budget_exceeded").label)
        assertEquals("Needs you", automationStatusDisplay("needs_you").label)

        assertEquals("Every day at 09:00", triggerWords(AutomationTrigger(type = "schedule", rrule = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0")))
        assertEquals(
            "Mon and Thu at 18:30",
            triggerWords(AutomationTrigger(type = "schedule", rrule = "FREQ=WEEKLY;BYDAY=MO,TH;BYHOUR=18;BYMINUTE=30")),
        )
        assertEquals("Only when you run it", triggerWords(AutomationTrigger(type = "manual")))
        assertEquals("No trigger", triggerWords(null))
    }

    @Test
    fun roleNameAndServerOrigin() {
        assertEquals("Scout", roleName("scout"))
        assertEquals("", roleName(null))
        assertEquals("https://biflok.example", serverOrigin("https://biflok.example/admin/api/"))
        assertEquals("https://biflok.example", serverOrigin("https://biflok.example/"))
        assertNull(serverOrigin(""))
    }
}
