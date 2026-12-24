package org.biflok.android.feature.messages

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.biflok.android.feature.board.BoardTestHarness
import org.biflok.android.feature.today.FeedDeepLinks
import org.biflok.android.feature.today.FeedItem
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

private val HUGO = ViewerDto("person", "hugo")
private val ME = ConversationMemberDto(kind = "person", ref = "hugo", name = "Hugo")
private val SCOUT = ConversationMemberDto(kind = "bee", ref = "scout", name = "Researcher", role = "scout")
private val PLANNER = ConversationMemberDto(kind = "bee", ref = "planner", name = "Planner", left = true)

private val INBOX_JSON =
    """
    {"conversations": [{"id": 1, "subject": "Live test", "unread": 2,
      "last_message_at": "2026-12-18T15:30:00+00:00",
      "members": [{"kind": "bee", "ref": "scout", "name": "Researcher", "left": false},
                  {"kind": "person", "ref": "hugo", "name": "Hugo", "left": false}],
      "last_message": {"id": 5, "author": {"kind": "bee", "ref": "scout", "name": "Researcher"},
                       "excerpt": "Hugo, single-cell RNA."}}],
     "more": false, "unread": 2, "viewer": {"kind": "person", "ref": "hugo"}}
    """.trimIndent()

private val CONVERSATION_JSON =
    """
    {"conversation": {"id": 1, "subject": "Live test", "started_by": {"kind": "person", "ref": "hugo"},
      "members": [{"kind": "bee", "ref": "scout", "name": "Researcher", "last_read_id": 5, "left": false},
                  {"kind": "person", "ref": "hugo", "name": "Hugo", "last_read_id": 4, "left": false}]},
     "messages": [{"id": 4, "author": {"kind": "person", "ref": "hugo", "name": "Hugo"},
                   "body": "Which topic?", "created_at": "2026-12-18T15:16:00+00:00"},
                  {"id": 5, "author": {"kind": "bee", "ref": "scout", "name": "Researcher"},
                   "body": "Single-cell RNA.", "created_at": "2026-12-18T15:30:00+00:00"}],
     "member": true, "read_upto": 5, "viewer": {"kind": "person", "ref": "hugo"}}
    """.trimIndent()

class MessagesModelsTest {
    @Test
    fun recipientKeysNeverCollideBetweenPeopleAndAgents() {
        assertEquals("person:hugo", ME.recipientKey())
        assertEquals("bee:scout", SCOUT.recipientKey())
    }

    @Test
    fun othersLeaveOutTheViewerAndWhoeverLeft() {
        assertEquals("Researcher", othersIn(listOf(ME, SCOUT, PLANNER), HUGO))
        assertEquals("Only you", othersIn(listOf(ME, PLANNER), HUGO))
    }

    @Test
    fun onlyAMemberWhoStayedMayWrite() {
        val conversation = ConversationDto(id = 1, members = listOf(ME, SCOUT))
        assertTrue(canWrite(ConversationDetailDto(conversation, member = true, viewer = HUGO)))
        assertFalse(canWrite(ConversationDetailDto(conversation, member = false, viewer = HUGO)))
        val left = conversation.copy(members = listOf(ME.copy(left = true), SCOUT))
        assertFalse(canWrite(ConversationDetailDto(left, member = true, viewer = HUGO)))
        assertFalse(canWrite(null))
    }

    @Test
    fun parsesTheServersShapes() {
        val inbox = BiflokJson.decodeFromString(ConversationListDto.serializer(), INBOX_JSON)
        assertEquals(2, inbox.unread)
        assertEquals("Researcher", othersIn(inbox.conversations[0].members, inbox.viewer))
        val detail = BiflokJson.decodeFromString(ConversationDetailDto.serializer(), CONVERSATION_JSON)
        assertEquals(listOf(4, 5), detail.messages.map { it.id })
        assertTrue(canWrite(detail))
    }

    @Test
    fun aMessageEventCarriesItsConversation() {
        assertEquals(MessageEvent.Arrived(3), parseMessageEvent("board.message", """{"conversation_id": 3, "message_id": 9}"""))
        assertEquals(
            MessageEvent.Arrived(3),
            parseMessageEvent("board.message", """{"kind": "board.message", "data": {"conversation_id": 3}}"""),
        )
        assertEquals(MessageEvent.Reset, parseMessageEvent("reset", null))
        assertNull(parseMessageEvent("board.posted", """{"thread_id": 1}"""))
    }

    @Test
    fun aMessageNotificationOpensItsConversationOrTheInbox() {
        val linked =
            FeedItem("message:5", "board_message", "Researcher: Live test", "Hi", "2026-12-18T15:30:00Z", "biflok://board/messages/1")
        assertEquals("biflok://board/messages/1", FeedDeepLinks.uriFor(linked))
        assertEquals("biflok://board/messages", FeedDeepLinks.uriFor(linked.copy(link = null)))
    }
}

class MessagesRepositoryTest {
    @Test
    fun readsSendsAndLeavesOnTheBoardMessageRoutes() {
        BoardTestHarness().use { harness ->
            val repository = MessagesRepository(harness.apiClient())
            harness.enqueueBody(200, INBOX_JSON)
            harness.enqueueBody(200, CONVERSATION_JSON)
            harness.enqueueBody(200, """{"conversation_id": 2, "message_id": 6}""")
            harness.enqueueBody(200, """{"conversation_id": 1, "message_id": 7}""")
            harness.enqueueBody(200, """{"left": true}""")
            harness.enqueueBody(200, INBOX_JSON)
            runBlocking {
                assertEquals(
                    1,
                    (repository.conversations() as Outcome.Ok)
                        .value.conversations
                        .single()
                        .id,
                )
                assertEquals(5, (repository.conversation(1) as Outcome.Ok).value.readUpto)
                val started = repository.start(listOf("bee:scout", "person:lena"), "  ", "Hello")
                assertEquals(2, (started as Outcome.Ok).value.conversationId)
                assertEquals(7, (repository.send(1, "Thanks") as Outcome.Ok).value.messageId)
                assertTrue(repository.leave(1) is Outcome.Ok)
                assertEquals(2, (repository.unreadCount() as Outcome.Ok).value)
            }
            assertEquals("/admin/api/hive/board/messages", harness.takeRequest().url.encodedPath)
            assertEquals("/admin/api/hive/board/messages/1", harness.takeRequest().url.encodedPath)
            val start = harness.takeRequest()
            assertEquals("POST", start.method)
            assertEquals("/admin/api/hive/board/messages", start.url.encodedPath)
            val sent = BiflokJson.parseToJsonElement(start.body!!.utf8()).jsonObject
            assertEquals(listOf("bee:scout", "person:lena"), sent["to"]!!.jsonArray.map { it.jsonPrimitive.content })
            assertEquals("Hello", sent["body"]!!.jsonPrimitive.content)
            assertNull("a blank subject is left for the server to fill", sent["subject"])
            val reply = harness.takeRequest()
            assertEquals("/admin/api/hive/board/messages/1", reply.url.encodedPath)
            assertNull(BiflokJson.parseToJsonElement(reply.body!!.utf8()).jsonObject["to"])
            val leave = harness.takeRequest()
            assertEquals("DELETE", leave.method)
            assertEquals("/admin/api/hive/board/messages/1/membership", leave.url.encodedPath)
            val unread = harness.takeRequest()
            assertEquals("/admin/api/hive/board/messages", unread.url.encodedPath)
            assertEquals("true", unread.url.queryParameter("unread_only"))
        }
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class MessagesViewModelsTest {
    private class FakeMessages : MessagesDataSource {
        override val serverOrigin = "https://biflok.example"
        var list: Outcome<ConversationListDto> =
            Outcome.Ok(ConversationListDto(conversations = listOf(ConversationSummaryDto(id = 1, subject = "Hi")), viewer = HUGO))
        var detail: Outcome<ConversationDetailDto> =
            Outcome.Ok(
                ConversationDetailDto(
                    ConversationDto(id = 1, subject = "Hi", members = listOf(ME, SCOUT)),
                    messages = listOf(MessageDto(id = 1, body = "Hello")),
                    member = true,
                    viewer = HUGO,
                ),
            )
        var sendResult: Outcome<MessageSendResponse> = Outcome.Ok(MessageSendResponse(1, 2))
        val started = mutableListOf<Triple<List<String>, String?, String>>()
        val sent = mutableListOf<String>()
        var detailCalls = 0
        var left = false

        override suspend fun conversations(before: Int?) = list

        var unread: Outcome<Int> = Outcome.Ok(0)

        override suspend fun unreadCount(): Outcome<Int> = unread

        override suspend fun conversation(id: Int): Outcome<ConversationDetailDto> {
            detailCalls += 1
            return detail
        }

        override suspend fun start(
            to: List<String>,
            subject: String?,
            body: String,
        ): Outcome<MessageSendResponse> {
            started += Triple(to, subject, body)
            return Outcome.Ok(MessageSendResponse(9, 1))
        }

        override suspend fun send(
            conversationId: Int,
            body: String,
        ): Outcome<MessageSendResponse> {
            sent += body
            return sendResult
        }

        override suspend fun leave(conversationId: Int): Outcome<Unit> {
            left = true
            return Outcome.Ok(Unit)
        }

        override suspend fun members(): Outcome<List<ConversationMemberDto>> = Outcome.Ok(listOf(ME, SCOUT))
    }

    @Before
    fun setUp() = Dispatchers.setMain(UnconfinedTestDispatcher())

    @After
    fun tearDown() = Dispatchers.resetMain()

    @Test
    fun theInboxStartsAConversationWithTheChosenMembersAndOpensIt() {
        val fake = FakeMessages()
        val vm = InboxViewModel(fake)
        assertEquals(
            listOf(1),
            vm.state.value.conversations
                .map { it.id },
        )
        vm.loadMembers()
        assertEquals(2, vm.state.value.members.size)
        var opened: Int? = null
        vm.start(emptyList(), "", "Hello") { opened = it }
        assertEquals("Choose who to write to.", vm.state.value.actionError)
        vm.start(listOf(SCOUT), " Milk ", "  Is there milk?  ") { opened = it }
        assertEquals(9, opened)
        assertEquals(Triple(listOf("bee:scout"), "Milk", "Is there milk?"), fake.started.single())
    }

    @Test
    fun aConversationSendsReloadsAndLeaves() {
        val fake = FakeMessages()
        val vm = ConversationViewModel(1, fake)
        assertTrue(vm.state.value.canWrite)
        var cleared = false
        vm.send("  Thanks  ") { cleared = true }
        assertTrue(cleared)
        assertEquals(listOf("Thanks"), fake.sent)
        assertEquals(2, fake.detailCalls)
        fake.sendResult = Outcome.Err(ApiError.Validation("Too many messages today."))
        vm.send("Again") { cleared = false }
        assertTrue(cleared)
        assertTrue(
            vm.state.value.actionError!!
                .isNotBlank(),
        )
        var gone = false
        vm.leave { gone = true }
        assertTrue(gone && fake.left && !vm.state.value.canWrite)
    }

    @Test
    fun aConversationOneIsNotInShowsAsNotFound() {
        val fake = FakeMessages()
        fake.detail = Outcome.Err(ApiError.NotFound)
        val vm = ConversationViewModel(5, fake)
        assertTrue(vm.state.value.notFound)
        assertFalse(vm.state.value.canWrite)
    }

    @Test
    fun theUnreadCountFollowsTheServerAndSurvivesAFailedRead() {
        val fake = FakeMessages()
        fake.unread = Outcome.Ok(3)
        val vm = UnreadMessagesViewModel(fake)
        vm.refresh()
        assertEquals(3, vm.unread.value)
        fake.unread = Outcome.Err(ApiError.NotFound)
        vm.refresh()
        assertEquals(3, vm.unread.value)
        fake.unread = Outcome.Ok(0)
        vm.refresh()
        assertEquals(0, vm.unread.value)
    }
}
