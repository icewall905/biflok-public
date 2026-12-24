package org.biflok.android.feature.pets

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class PetsRepositoryTest {
    private lateinit var harness: PetsTestHarness
    private lateinit var repository: PetsRepository

    @Before
    fun setUp() {
        harness = PetsTestHarness()
        repository = harness.repository()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun listParsesFixtureAndUsesPetsEndpoint() =
        runBlocking {
            harness.enqueueJson(200, "pets_list.json")

            val result = repository.listPets() as Outcome.Ok

            val pets = result.value
            assertEquals(listOf("pip", "honey"), pets.map { it.id })
            val pip = pets.first()
            assertEquals("Pip", pip.name)
            assertEquals("bumblebee", pip.species)
            assertEquals("/avatars/pip.png", pip.avatar)
            assertEquals("curious", pip.mood)
            assertTrue(pip.enabled)
            assertEquals("noticed", pip.lastActivity?.kind)
            assertEquals("Noticed a flower by the shed.", pip.lastActivity?.text)
            assertEquals("2026-12-16T17:05:03Z", pip.lastActivity?.at)
            val honey = pets[1]
            assertEquals("honeybee", honey.species)
            assertNull(honey.avatar)
            assertEquals(false, honey.enabled)
            assertNull(honey.lastActivity)
            assertEquals("Bumblebee", speciesLabel(pip.species))
            assertEquals("Honeybee", speciesLabel(honey.species))
            assertEquals("http://localhost:${harness.server.port}", repository.serverOrigin)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/pets", request.url.encodedPath)
        }

    @Test
    fun detailParsesFullFixtureAndUsesPetEndpoint() =
        runBlocking {
            harness.enqueueJson(200, "pet_detail.json")

            val result = repository.getPet("pip") as Outcome.Ok

            val pet = result.value
            assertEquals("pip", pet.id)
            assertEquals("Pip", pet.name)
            assertEquals("bumblebee", pet.species)
            assertEquals("/avatars/pip.png", pet.avatar)
            assertEquals("curious", pet.mood)
            assertTrue(pet.enabled)
            assertEquals(2, pet.rev)
            assertEquals("hugo", pet.ownerPerson)
            assertEquals(2, pet.selfRev)
            assertEquals(false, pet.frozen)
            assertEquals(
                "Pip is a small, curious bumblebee who loves flowers, weather and odd facts.",
                pet.seed.summary,
            )
            assertEquals(listOf("curious", "cheerful", "easily distracted", "patient"), pet.self.traits)
            val opinion = pet.self.opinions.single()
            assertEquals("lavender", opinion.topic)
            assertEquals("the best flower in the garden", opinion.view)
            val relationship = pet.self.relationships.single()
            assertEquals("owner", relationship.who)
            assertEquals("likes chatting in the afternoon", relationship.feeling)
            assertEquals("day", pet.cadence.per)
            assertEquals(2, pet.cadence.turns)
            assertEquals("22:00", pet.quietHours?.from)
            assertEquals("07:00", pet.quietHours?.to)
            assertEquals("Europe/Copenhagen", pet.quietHours?.timezone)
            assertEquals(2, pet.journal.size)
            val first = pet.journal.first()
            assertEquals("noticed", first.kind)
            assertEquals("Noticed a flower by the shed.", first.text)
            assertEquals("2026-12-16T17:05:03Z", first.createdAt)
            assertEquals(501L, first.runId)
            assertEquals(2, first.importance)
            assertEquals("Pip pottered about the garden and learned about lavender.", pet.story)
            assertEquals("Why do bees like lavender so much?", pet.threads.single().text)
            assertEquals("Noticed a flower by the shed.", pet.lastActivity?.text)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/pets/pip", request.url.encodedPath)
        }

    @Test
    fun chatUsesExactPathAndBodyWithConversationIdOnlyWhenPresent() =
        runBlocking {
            harness.enqueueJson(200, "pet_chat_response.json")

            val first = repository.chat("pip", "What flower do you like?", conversationId = null) as Outcome.Ok
            assertEquals("**Ooh!** I like lavender.", first.value.reply)
            assertEquals("conv-pip-1", first.value.conversationId)

            val firstRequest = harness.takeRequest()
            assertEquals("POST", firstRequest.method)
            assertEquals("/admin/api/hive/pets/pip/chat", firstRequest.url.encodedPath)
            val firstBody = parseBody(firstRequest)
            assertEquals(setOf("text"), firstBody.keys)
            assertEquals(JsonPrimitive("What flower do you like?"), firstBody["text"])

            harness.enqueueJson(200, "pet_chat_response.json")
            val second = repository.chat("pip", "Tell me more", conversationId = "conv-pip-1") as Outcome.Ok
            assertEquals("conv-pip-1", second.value.conversationId)
            val secondRequest = harness.takeRequest()
            assertEquals("POST", secondRequest.method)
            assertEquals("/admin/api/hive/pets/pip/chat", secondRequest.url.encodedPath)
            val secondBody = parseBody(secondRequest)
            assertEquals(setOf("text", "conversation_id"), secondBody.keys)
            assertEquals(JsonPrimitive("Tell me more"), secondBody["text"])
            assertEquals(JsonPrimitive("conv-pip-1"), secondBody["conversation_id"])
        }

    @Test
    fun emptyReplyFixtureParsesWithConversationId() =
        runBlocking {
            harness.enqueueJson(200, "pet_chat_empty_response.json")

            val result = repository.chat("pip", "Hello") as Outcome.Ok

            assertEquals("", result.value.reply)
            assertEquals("conv-pip-2", result.value.conversationId)
            assertEquals("/admin/api/hive/pets/pip/chat", harness.takeRequest().url.encodedPath)
        }

    @Test
    fun errorResponsesMapToApiErrors() =
        runBlocking {
            harness.enqueueJson(403, "error_403.json")
            assertEquals(
                Outcome.Err(ApiError.Forbidden("You cannot read this pet")),
                repository.listPets(),
            )

            harness.enqueueJson(404, "error_404.json")
            assertEquals(
                Outcome.Err(ApiError.NotFound),
                repository.getPet("missing"),
            )

            harness.enqueueJson(409, "error_409.json")
            val conflict = repository.chat("pip", "Hi") as Outcome.Err
            val conflictError = conflict.error as ApiError.Conflict
            assertEquals(
                "Someone changed this pet since the page loaded. Reload and try again.",
                conflictError.message,
            )
            assertTrue(conflictError.detail != null)

            harness.enqueueJson(422, "error_422.json")
            assertEquals(
                Outcome.Err(ApiError.Validation("A chat message must be at most 4000 characters")),
                repository.chat("pip", "Hi"),
            )

            harness.enqueueJson(500, "error_500.json")
            assertEquals(
                Outcome.Err(ApiError.Server("The pet could not answer right now", traceId = "7")),
                repository.getPet("pip"),
            )
        }

    @Test
    fun offlineFailureMapsToOffline() =
        runBlocking {
            val offlineRepository = PetsRepository(harness.apiClient(serverUrl = "http://127.0.0.1:1"))

            assertEquals(
                Outcome.Err(ApiError.Offline),
                offlineRepository.listPets(),
            )
            assertEquals(
                Outcome.Err(ApiError.Offline),
                offlineRepository.getPet("pip"),
            )
        }

    private fun parseBody(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()) as JsonObject
}
