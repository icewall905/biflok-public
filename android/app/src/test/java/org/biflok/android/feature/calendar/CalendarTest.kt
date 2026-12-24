package org.biflok.android.feature.calendar

import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.feature.mailtriage.MailTriageMainDispatcherRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.time.LocalDate
import java.time.LocalTime

private fun event(
    summary: String,
    start: String,
    end: String,
    allDay: Boolean = false,
    recurring: Boolean = false,
    alarm: Int? = null,
) = CalendarEventDto(
    uid = summary,
    href = "/cal/$summary.ics",
    summary = summary,
    start = start,
    end = end,
    allDay = allDay,
    recurring = recurring,
    rrule = if (recurring) "FREQ=WEEKLY" else null,
    alarmMinutes = alarm,
)

class CalendarFormatTest {
    @Test
    fun wallClockIsReadFromTheStringsOwnDigits() {
        assertEquals("2027-01-05T19:00", wallOf("2027-01-05T19:00:00+01:00").toString())
        assertEquals("2027-03-28T02:30", wallOf("2027-03-28T02:30:00-07:00").toString())
        assertEquals("2027-02-01T00:00", wallOf("2027-02-01").toString())
        assertNull(wallOf("soon"))
    }

    @Test
    fun overlappingEventsShareTheWidthAndAreMarkedAsClashes() {
        val events =
            listOf(
                event("A", "2027-01-05T09:00:00+01:00", "2027-01-05T10:00:00+01:00"),
                event("B", "2027-01-05T09:30:00+01:00", "2027-01-05T10:30:00+01:00"),
                event("C", "2027-01-05T13:00:00+01:00", "2027-01-05T14:00:00+01:00"),
            )
        val placed = layoutDay(events, LocalDate.of(2027, 1, 5)).associateBy { it.event.summary }
        assertEquals(listOf(0, 2, 1, 2), listOf(placed["A"]!!.column, placed["A"]!!.columns, placed["B"]!!.column, placed["B"]!!.columns))
        assertEquals(listOf(780, 60, 1), listOf(placed["C"]!!.top, placed["C"]!!.height, placed["C"]!!.columns))
        assertEquals(setOf("A|2027-01-05T09:00:00+01:00", "B|2027-01-05T09:30:00+01:00"), conflicting(events))
    }

    @Test
    fun anAllDayEventCoversEachOfItsDaysAndShowsItsLastDayInTheForm() {
        val trip = event("Trip", "2027-01-05", "2027-01-08", allDay = true)
        assertEquals(listOf("Trip"), eventsOn(listOf(trip), LocalDate.of(2027, 1, 7)).map { it.summary })
        assertTrue(eventsOn(listOf(trip), LocalDate.of(2027, 1, 8)).isEmpty())
        assertEquals("All day · 3 days", timeLabel(trip))
        val form = formOf(trip)
        assertEquals(LocalDate.of(2027, 1, 7), form.endDate)
        assertEquals("2027-01-05" to "2027-01-08", formSpan(form))
    }

    @Test
    fun aNewEventIsSentInWallTimeAndAnEndBeforeItsStartIsRefused() {
        val form = blankForm(LocalDate.of(2027, 1, 5).atTime(9, 0)).copy(title = " Dentist ", alarm = "15")
        assertEquals(
            NewEventRequest("Dentist", "2027-01-05T09:00", "2027-01-05T10:00", alarmMinutes = 15),
            createRequest(form),
        )
        assertNull(createRequest(form.copy(endTime = LocalTime.of(8, 0))))
        assertFalse(form.copy(title = " ").valid)
    }

    @Test
    fun aChangeSendsOnlyWhatChangedAndNamesTheOccurrenceItMovedFrom() {
        val choir = event("Choir", "2027-01-12T19:00:00+01:00", "2027-01-12T21:00:00+01:00", recurring = true, alarm = 10)
        val form = formOf(choir)
        assertFalse(changesSomething(changeBody(choir, form)!!))
        val moved = changeBody(choir, form.withStart(time = LocalTime.of(20, 0)).copy(alarm = ""))!!
        assertEquals(
            buildJsonObject {
                put("href", JsonPrimitive("/cal/Choir.ics"))
                put("uid", JsonPrimitive("Choir"))
                put("start", JsonPrimitive("2027-01-12T20:00"))
                put("end", JsonPrimitive("2027-01-12T22:00"))
                put("occurrence_start", JsonPrimitive("2027-01-12T19:00:00+01:00"))
                put("alarm_minutes", JsonNull)
            },
            moved,
        )
    }

    @Test
    fun aProposalBecomesAPutBodyOrNothing() {
        val dentist = event("Dentist", "2027-01-05T09:00:00+01:00", "2027-01-05T10:00:00+01:00")
        val body = proposalBody(dentist, EventChangesDto(start = "2027-01-05T14:00:00+01:00", end = "2027-01-05T15:00:00+01:00"))!!
        assertEquals(JsonPrimitive("2027-01-05T14:00"), body["start"])
        assertNull(proposalBody(dentist, EventChangesDto(title = "Dentist")))
    }

    @Test
    fun repetitionsAndAlertsAreSaidInWords() {
        assertEquals("Every weekday", repeatLabel("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"))
        assertEquals("Every 3 months", repeatLabel("FREQ=MONTHLY;INTERVAL=3"))
        assertEquals("Every week on Tuesday, 5 times", repeatLabel("FREQ=WEEKLY;BYDAY=TU;COUNT=5"))
        assertEquals("1 h 30 min before", alarmLabel(90))
        assertEquals(42, monthGrid(LocalDate.of(2027, 2, 14)).size)
        assertEquals(LocalDate.of(2027, 2, 1), monthGrid(LocalDate.of(2027, 2, 14)).first())
    }
}

/** A calendar that answers from memory and records every write. */
private class FakeCalendar(
    var events: List<CalendarEventDto> = emptyList(),
    var connected: Boolean = true,
) : CalendarDataSource {
    val created = mutableListOf<NewEventRequest>()
    val updated = mutableListOf<JsonObject>()
    val deleted = mutableListOf<DeleteRequest>()
    var askAnswer: AskDto = AskDto()
    var drafts: List<EventDraftDto> = emptyList()
    val ranges = mutableListOf<Pair<String, String>>()

    override suspend fun status() = Outcome.Ok(CalendarStatusDto(connected = connected, timezone = "Europe/Copenhagen"))

    override suspend fun events(
        start: String,
        end: String,
    ): Outcome<EventsPageDto> {
        ranges += start to end
        return Outcome.Ok(EventsPageDto(timezone = "Europe/Copenhagen", events = events))
    }

    override suspend fun create(request: NewEventRequest): Outcome<WrittenDto> {
        created += request
        return Outcome.Ok(WrittenDto("new", "/cal/new.ics"))
    }

    override suspend fun update(body: JsonObject): Outcome<WrittenDto> {
        updated += body
        return Outcome.Ok(WrittenDto())
    }

    override suspend fun delete(request: DeleteRequest): Outcome<JsonObject> {
        deleted += request
        return Outcome.Ok(JsonObject(emptyMap()))
    }

    override suspend fun quickAdd(text: String): Outcome<DraftsDto> =
        if (drafts.isEmpty()) Outcome.Err(ApiError.Validation("I could not find an event in that text.")) else Outcome.Ok(DraftsDto(drafts))

    override suspend fun findTime(request: FindTimeRequest) =
        Outcome.Ok(FindTimeDto(title = "Planning", slots = listOf(SlotDto("2027-01-06T13:00:00+01:00", "2027-01-06T14:30:00+01:00", 120))))

    override suspend fun briefing(request: BriefingRequest) = Outcome.Ok(BriefingDto(summary = "A light day.", model = true))

    override suspend fun ask(request: AskRequest) = Outcome.Ok(askAnswer)

    override suspend fun prep(request: PrepRequest) = Outcome.Ok(PrepDto(listOf("Bring the card"), "Ask about it", null))

    var list =
        CalendarListDto(
            default = PERSONAL,
            calendars =
                listOf(
                    CalendarInfoDto(PERSONAL, "Personal", "#0082c9", writable = true, shown = true, default = true),
                    CalendarInfoDto(WORK, "Work", "#e9322d", writable = true, shown = false),
                    CalendarInfoDto(FAMILY, "Family", null, writable = false, shown = true),
                ),
        )
    val selections = mutableListOf<CalendarSelectionRequest>()
    var bee = BeeStateDto(connected = true)
    val beeSaves = mutableListOf<BeeSettingsDto>()
    val tests = mutableListOf<String>()

    override suspend fun calendars(fresh: Boolean) = Outcome.Ok(list)

    override suspend fun saveCalendars(request: CalendarSelectionRequest): Outcome<CalendarListDto> {
        selections += request
        list =
            list.copy(
                default = request.default,
                calendars = list.calendars.map { it.copy(shown = it.url in request.shown, default = it.url == request.default) },
            )
        return Outcome.Ok(list)
    }

    override suspend fun bee() = Outcome.Ok(bee)

    override suspend fun saveBee(settings: BeeSettingsDto): Outcome<BeeStateDto> {
        beeSaves += settings
        bee = bee.copy(settings = settings)
        return Outcome.Ok(bee)
    }

    override suspend fun testBee(kind: String): Outcome<BeeTestDto> {
        tests += kind
        return Outcome.Ok(BeeTestDto(queued = true))
    }
}

private const val PERSONAL = "https://cloud.example/dav/calendars/me/personal/"
private const val WORK = "https://cloud.example/dav/calendars/me/work/"
private const val FAMILY = "https://cloud.example/dav/calendars/me/family/"

class CalendarPickerTest {
    @Test
    fun calendarHelpersKeepTheDefaultShownAndWritable() {
        val list = runBlocking { (FakeCalendar().calendars() as Outcome.Ok).value }
        assertEquals(0xFF0082C9L, colorOf("#0082c9"))
        assertEquals(null, colorOf("red"))
        assertTrue(toggleShown(list, PERSONAL).calendars.first().shown)
        assertTrue(toggleShown(list, WORK).calendars[1].shown)
        assertEquals(list, chooseDefault(list, FAMILY))
        val moved = chooseDefault(list, WORK)
        assertEquals(CalendarSelectionRequest(listOf(PERSONAL, WORK, FAMILY), WORK), selectionOf(moved))
        assertEquals(listOf("Personal"), writableCalendars(list.calendars, PERSONAL).map { it.name })
        assertEquals("1 hour before", leadLabel(60))
        assertEquals("15 minutes before", leadLabel(15))
        assertTrue(validClock("07:30"))
        assertFalse(validClock("7:30"))
    }

    @Test
    fun aNewEventCarriesItsCalendar() {
        val form = EventForm(title = "Review", calendar = WORK)
        assertEquals(WORK, createRequest(form)?.calendar)
        assertEquals(null, createRequest(form.copy(calendar = ""))?.calendar)
    }
}

class CalendarSettingsViewModelTest {
    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    @After
    fun drain() = runBlocking { delay(200L) }

    private suspend fun waitUntil(condition: () -> Boolean) {
        withTimeout(5_000L) { while (!condition()) delay(10L) }
    }

    @Test
    fun savesTheMorningNoteAndTheChosenCalendars() =
        runBlocking {
            val fake = FakeCalendar()
            val vm = CalendarSettingsViewModel(fake)
            waitUntil { !vm.uiState.value.loading && vm.uiState.value.calendars != null }
            assertFalse(vm.uiState.value.dirty)
            vm.edit { it.copy(morning = it.morning.copy(enabled = true, time = "06:45")) }
            assertTrue(vm.uiState.value.dirty)
            vm.save()
            waitUntil { fake.beeSaves.isNotEmpty() && !vm.uiState.value.saving }
            assertEquals(
                "06:45",
                fake.beeSaves
                    .single()
                    .morning.time,
            )
            assertFalse(vm.uiState.value.dirty)

            vm.toggleCalendar(WORK)
            vm.makeDefault(WORK)
            assertTrue(vm.uiState.value.calendarsDirty)
            vm.saveCalendars()
            waitUntil { fake.selections.isNotEmpty() && !vm.uiState.value.calendarsBusy }
            assertEquals(WORK, fake.selections.single().default)
            assertFalse(vm.uiState.value.calendarsDirty)
        }

    @Test
    fun aBadTimeIsNotSaved() =
        runBlocking {
            val fake = FakeCalendar()
            val vm = CalendarSettingsViewModel(fake)
            waitUntil { !vm.uiState.value.loading }
            vm.edit { it.copy(morning = it.morning.copy(enabled = true, time = "25:00")) }
            assertFalse(vm.uiState.value.timeValid)
            vm.save()
            delay(100L)
            assertTrue(fake.beeSaves.isEmpty())
            vm.sendTest("event")
            waitUntil { fake.tests.isNotEmpty() }
            assertEquals("event", fake.tests.single())
        }
}

class CalendarViewModelTest {
    @get:Rule
    val dispatcherRule = MailTriageMainDispatcherRule()

    /** Lets a reload a write started finish while the test Main dispatcher is still set. */
    @After
    fun drain() = runBlocking { delay(300L) }

    private suspend fun waitUntil(condition: () -> Boolean) {
        withTimeout(5_000L) { while (!condition()) delay(10L) }
    }

    @Test
    fun loadsTheAgendaForThirtyDaysFromTodayInThePersonsZone() =
        runBlocking {
            val fake = FakeCalendar(listOf(event("Dentist", "2027-01-05T09:00:00+01:00", "2027-01-05T10:00:00+01:00")))
            val vm = CalendarViewModel(fake)
            waitUntil { !vm.uiState.value.loading }
            val (start, end) = fake.ranges.single()
            assertEquals(todayIn("Europe/Copenhagen").toString(), start)
            assertEquals(LocalDate.parse(start).plusDays(30).toString(), end)
            assertEquals(1, vm.uiState.value.events.size)
            assertTrue(vm.uiState.value.editable)
        }

    @Test
    fun aDayPickedOnTodayIsShownAndItsEventOpensOnce() =
        runBlocking {
            val dentist = event("Dentist", "2027-01-05T09:00:00+01:00", "2027-01-05T10:00:00+01:00")
            val fake = FakeCalendar(listOf(dentist))
            val vm = CalendarViewModel(fake)
            vm.openAt(LocalDate.of(2027, 1, 5), eventKey(dentist))
            waitUntil { vm.uiState.value.opened != null }
            assertEquals(LocalDate.of(2027, 1, 5), vm.uiState.value.selected)
            assertEquals("2027-01-05", fake.ranges.last().first)

            vm.open(null)
            vm.refresh()
            waitUntil { !vm.uiState.value.refreshing && !vm.uiState.value.loading }
            assertEquals(null, vm.uiState.value.opened)
        }

    @Test
    fun withoutACalendarNothingIsLoaded() =
        runBlocking {
            val fake = FakeCalendar(connected = false)
            val vm = CalendarViewModel(fake)
            waitUntil { vm.uiState.value.status != null && !vm.uiState.value.loading }
            assertFalse(vm.uiState.value.connected)
            assertTrue(fake.ranges.isEmpty())
        }

    @Test
    fun savingANewEventCreatesItAndClosesTheEditor() =
        runBlocking {
            val fake = FakeCalendar()
            val vm = CalendarViewModel(fake)
            waitUntil { !vm.uiState.value.loading }
            vm.newEvent(
                vm.uiState.value.selected
                    .atTime(10, 0),
            )
            vm.updateForm(
                vm.uiState.value.editor!!
                    .form
                    .copy(title = "Gym"),
            )
            vm.save()
            waitUntil { vm.uiState.value.editor == null }
            assertEquals("Gym", fake.created.single().title)
            assertEquals("${vm.uiState.value.selected}T10:00", fake.created.single().start)
        }

    @Test
    fun skippingOneOccurrenceSendsItsStart() =
        runBlocking {
            val choir = event("Choir", "2027-01-12T19:00:00+01:00", "2027-01-12T21:00:00+01:00", recurring = true)
            val fake = FakeCalendar(listOf(choir))
            val vm = CalendarViewModel(fake)
            waitUntil { !vm.uiState.value.loading }
            vm.delete(choir, onlyThisOne = true)
            waitUntil { fake.deleted.isNotEmpty() }
            assertEquals(DeleteRequest("/cal/Choir.ics", "Choir", "occurrence", "2027-01-12T19:00:00+01:00"), fake.deleted.single())
        }

    @Test
    fun aProposalWritesOnlyWhenApplied() =
        runBlocking {
            val dentist = event("Dentist", "2027-01-05T09:00:00+01:00", "2027-01-05T10:00:00+01:00")
            val fake = FakeCalendar(listOf(dentist))
            fake.askAnswer =
                AskDto(
                    "Here is a suggestion.",
                    listOf(ProposalDto("update", event = dentist, changes = EventChangesDto(start = "2027-01-05T14:00:00+01:00"))),
                )
            val vm = CalendarViewModel(fake)
            waitUntil { !vm.uiState.value.loading }
            vm.ask("move the dentist to the afternoon")
            waitUntil { vm.uiState.value.chat.size == 2 }
            assertTrue(fake.updated.isEmpty())
            vm.applyProposal(1, 0)
            waitUntil {
                vm.uiState.value.chat[1]
                    .proposals[0]
                    .state == "applied"
            }
            assertEquals(JsonPrimitive("2027-01-05T14:00"), fake.updated.single()["start"])
            assertEquals(JsonPrimitive("2027-01-05T15:00"), fake.updated.single()["end"])
        }

    @Test
    fun quickAddWithOneDraftOpensTheEditorAndAFailureIsSaid() =
        runBlocking {
            val fake = FakeCalendar()
            val vm = CalendarViewModel(fake)
            waitUntil { !vm.uiState.value.loading }
            vm.setQuickText("hello")
            vm.quickAdd()
            assertEquals("I could not find an event in that text.", withTimeout(5_000L) { vm.notices.first() })
            fake.drafts = listOf(EventDraftDto("Lunch with Anna", "2027-01-08T12:30:00+01:00", "2027-01-08T13:30:00+01:00"))
            vm.setQuickText("lunch with Anna friday 12:30")
            vm.quickAdd()
            waitUntil { vm.uiState.value.editor != null }
            val form =
                vm.uiState.value.editor!!
                    .form
            assertEquals("Lunch with Anna", form.title)
            assertEquals(LocalTime.of(12, 30), form.startTime)
            assertNull(
                vm.uiState.value.editor!!
                    .event,
            )
            assertNotNull(fake.drafts)
        }

    @Test
    fun aFoundSlotOpensTheEditorWithItsTimeAndTitle() =
        runBlocking {
            val fake = FakeCalendar()
            val vm = CalendarViewModel(fake)
            waitUntil { !vm.uiState.value.loading }
            vm.findTime(useWords = false)
            waitUntil { vm.uiState.value.findTime.result != null }
            vm.useSlot(
                vm.uiState.value.findTime.result!!
                    .slots
                    .first(),
            )
            val form =
                vm.uiState.value.editor!!
                    .form
            assertEquals("Planning", form.title)
            assertEquals(LocalTime.of(13, 0), form.startTime)
            assertEquals(LocalTime.of(14, 30), form.endTime)
        }
}
