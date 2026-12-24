package org.biflok.android.feature.pets

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.coroutines.withTimeout
import org.biflok.android.core.json.BiflokJson
import org.biflok.android.core.net.ApiError
import org.biflok.android.core.net.Outcome
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class PetsViewModelsTest {
    private class FakePetsRepository : PetsDataSource {
        override val serverOrigin: String = "https://biflok.example"
        var listResult: Outcome<List<PetSummaryDto>> = Outcome.Ok(emptyList())
        var petResult: Outcome<PetDto> = Outcome.Ok(PetDto(id = "pip", name = "Pip"))
        val chatResults = ArrayDeque<Outcome<PetChatResponse>>()
        var chatGate: CompletableDeferred<Unit>? = null
        var listCalls = 0
        var getPetCalls = 0
        var chatCalls = 0
        var lastPetId: String? = null
        var lastChatId: String? = null
        var lastChatText: String? = null
        var lastConversationId: String? = null
        var lastGetPetId: String? = null

        override suspend fun listPets(): Outcome<List<PetSummaryDto>> {
            listCalls += 1
            return listResult
        }

        override suspend fun getPet(id: String): Outcome<PetDto> {
            getPetCalls += 1
            lastGetPetId = id
            return petResult
        }

        override suspend fun chat(
            id: String,
            text: String,
            conversationId: String?,
        ): Outcome<PetChatResponse> {
            chatCalls += 1
            lastChatId = id
            lastChatText = text
            lastConversationId = conversationId
            chatGate?.await()
            return chatResults.removeFirstOrNull()
                ?: Outcome.Err(ApiError.Server("No chat result queued"))
        }
    }

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private fun fixturePets(): List<PetSummaryDto> {
        val dto = BiflokJson.decodeFromString(PetListDto.serializer(), petFixture("pets_list.json"))
        return dto.pets
    }

    private fun fixturePet(): PetDto = BiflokJson.decodeFromString(PetDto.serializer(), petFixture("pet_detail.json"))

    private suspend fun waitUntil(
        timeoutMillis: Long = 5_000L,
        condition: () -> Boolean,
    ) {
        withTimeout(timeoutMillis) {
            while (!condition()) delay(10L)
        }
    }

    @Test
    fun petsViewModelLoadsRefreshesAndMapsErrors() {
        val repo = FakePetsRepository()
        repo.listResult = Outcome.Ok(fixturePets())
        val vm = PetsViewModel(repo)

        assertFalse(vm.uiState.value.loading)
        assertEquals(2, vm.uiState.value.pets.size)
        assertNull(vm.uiState.value.error)
        assertEquals(1, repo.listCalls)
        assertEquals("https://biflok.example", vm.serverOrigin)

        repo.listResult = Outcome.Err(ApiError.Offline)
        vm.refresh()
        assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.uiState.value.error)
        assertFalse(vm.uiState.value.refreshing)
        assertEquals(2, vm.uiState.value.pets.size)

        val failingRepo = FakePetsRepository()
        failingRepo.listResult = Outcome.Err(ApiError.Forbidden("You cannot read this pet"))
        val failingVm = PetsViewModel(failingRepo)
        assertFalse(failingVm.uiState.value.loading)
        assertEquals("You cannot read this pet", failingVm.uiState.value.error)
        val failingPets = failingVm.uiState.value.pets
        assertTrue(failingPets.isEmpty())

        failingRepo.listResult = Outcome.Ok(fixturePets())
        failingVm.retry()
        assertNull(failingVm.uiState.value.error)
        assertEquals(2, failingVm.uiState.value.pets.size)
        assertEquals(2, failingRepo.listCalls)
    }

    @Test
    fun detailViewModelLoadsPetAndHandlesErrorRetry() {
        val repo = FakePetsRepository()
        val pet = fixturePet()
        repo.petResult = Outcome.Ok(pet)
        val vm = PetDetailViewModel(repo, "pip")

        val loaded = vm.uiState.value
        assertFalse(loaded.loading)
        assertEquals("pip", loaded.pet?.id)
        assertEquals(2, loaded.pet?.journal?.size)
        assertNull(loaded.error)
        assertEquals(1, repo.getPetCalls)
        assertEquals("pip", repo.lastGetPetId)

        val failingRepo = FakePetsRepository()
        failingRepo.petResult = Outcome.Err(ApiError.Forbidden("You cannot read this pet"))
        val failingVm = PetDetailViewModel(failingRepo, "pip")
        assertFalse(failingVm.uiState.value.loading)
        assertEquals("You cannot read this pet", failingVm.uiState.value.error)
        assertNull(failingVm.uiState.value.pet)

        failingRepo.petResult = Outcome.Ok(pet)
        failingVm.retry()
        val retried = failingVm.uiState.value
        assertNull(retried.error)
        assertEquals("pip", retried.pet?.id)
        assertEquals(2, failingRepo.getPetCalls)
    }

    @Test
    fun sendingChatAppendsUserAndAssistantAndKeepsConversationInMemory() {
        val repo = FakePetsRepository()
        repo.petResult = Outcome.Ok(fixturePet())
        repo.chatResults += Outcome.Ok(PetChatResponse("**Ooh!** I like lavender.", "conv-pip-1"))
        repo.chatResults += Outcome.Ok(PetChatResponse("Lavender is purple.", "conv-pip-1"))
        val vm = PetDetailViewModel(repo, "pip")

        vm.onComposerChange("What flower do you like?")
        vm.send()

        val afterFirst = vm.uiState.value
        assertEquals(2, afterFirst.messages.size)
        assertTrue(afterFirst.messages[0].fromUser)
        assertEquals("What flower do you like?", afterFirst.messages[0].text)
        assertFalse(afterFirst.messages[1].fromUser)
        assertEquals("**Ooh!** I like lavender.", afterFirst.messages[1].text)
        assertEquals("conv-pip-1", afterFirst.conversationId)
        assertEquals("", afterFirst.composerText)
        assertFalse(afterFirst.sending)
        assertNull(afterFirst.chatError)
        assertEquals(1, repo.chatCalls)
        assertEquals("pip", repo.lastChatId)
        assertEquals("What flower do you like?", repo.lastChatText)
        assertNull(repo.lastConversationId)

        vm.onComposerChange("Tell me more")
        vm.send()

        val afterSecond = vm.uiState.value
        assertEquals(4, afterSecond.messages.size)
        assertEquals("Tell me more", afterSecond.messages[2].text)
        assertEquals("Lavender is purple.", afterSecond.messages[3].text)
        assertEquals(2, repo.chatCalls)
        assertEquals("conv-pip-1", repo.lastConversationId)
        assertEquals("Tell me more", repo.lastChatText)
    }

    @Test
    fun sendErrorPreservesInputAndRetrySendsAgain() {
        val repo = FakePetsRepository()
        repo.petResult = Outcome.Ok(fixturePet())
        repo.chatResults += Outcome.Err(ApiError.Validation("A chat message must be at most 4000 characters"))
        val vm = PetDetailViewModel(repo, "pip")

        vm.onComposerChange("Hello there")
        vm.send()

        val failed = vm.uiState.value
        assertTrue(failed.messages.isEmpty())
        assertEquals("Hello there", failed.composerText)
        assertEquals("A chat message must be at most 4000 characters", failed.chatError)
        assertTrue(failed.canRetryChat)
        assertFalse(failed.sending)
        assertEquals(1, repo.chatCalls)

        repo.chatResults += Outcome.Ok(PetChatResponse("Hi!", "conv-retry"))
        vm.retryChat()

        val recovered = vm.uiState.value
        assertEquals(2, repo.chatCalls)
        assertEquals("Hello there", repo.lastChatText)
        assertEquals(2, recovered.messages.size)
        assertTrue(recovered.messages[0].fromUser)
        assertEquals("Hello there", recovered.messages[0].text)
        assertEquals("Hi!", recovered.messages[1].text)
        assertEquals("", recovered.composerText)
        assertNull(recovered.chatError)
        assertFalse(recovered.canRetryChat)
        assertEquals("conv-retry", recovered.conversationId)
    }

    @Test
    fun sendIsIgnoredWhilePendingAndComposerChangeIsLocked() =
        runBlocking {
            val repo = FakePetsRepository()
            repo.petResult = Outcome.Ok(fixturePet())
            val gate = CompletableDeferred<Unit>()
            repo.chatGate = gate
            repo.chatResults += Outcome.Ok(PetChatResponse("Hello!", "conv-pending"))
            val vm = PetDetailViewModel(repo, "pip")

            vm.onComposerChange("First message")
            vm.send()
            assertTrue(vm.uiState.value.sending)
            assertEquals(1, repo.chatCalls)

            vm.onComposerChange("Second message")
            assertEquals("", vm.uiState.value.composerText)
            vm.send()
            assertEquals(1, repo.chatCalls)

            gate.complete(Unit)
            waitUntil { !vm.uiState.value.sending }
            val done = vm.uiState.value
            assertEquals(2, done.messages.size)
            assertEquals("First message", done.messages[0].text)
            assertEquals("Hello!", done.messages[1].text)
            assertEquals("conv-pending", done.conversationId)
        }

    @Test
    fun emptyReplyIsHandledWithoutBlankAssistantBubble() {
        val repo = FakePetsRepository()
        repo.petResult = Outcome.Ok(fixturePet())
        repo.chatResults += Outcome.Ok(PetChatResponse("   ", "conv-empty"))
        val vm = PetDetailViewModel(repo, "pip")

        vm.onComposerChange("Hello")
        vm.send()

        val state = vm.uiState.value
        assertEquals(1, state.messages.size)
        assertTrue(state.messages.single().fromUser)
        assertEquals("Hello", state.messages.single().text)
        assertEquals("conv-empty", state.conversationId)
        assertEquals(EMPTY_PET_REPLY_MESSAGE, state.chatError)
        assertFalse(state.canRetryChat)
        assertFalse(state.sending)
    }

    @Test
    fun composerCapsLengthAndIgnoresBlankSend() {
        val repo = FakePetsRepository()
        repo.petResult = Outcome.Ok(PetDto(id = "pip", name = "Pip"))
        val vm = PetDetailViewModel(repo, "pip")

        vm.onComposerChange("   ")
        vm.send()
        assertEquals(0, repo.chatCalls)

        vm.onComposerChange("x".repeat(MAX_PET_CHAT_CHARS + 25))
        assertEquals(MAX_PET_CHAT_CHARS, vm.uiState.value.composerText.length)
    }
}
