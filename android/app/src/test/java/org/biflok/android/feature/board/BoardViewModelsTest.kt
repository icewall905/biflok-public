package org.biflok.android.feature.board

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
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
class BoardViewModelsTest {
    private class FakeBoardRepository : BoardDataSource {
        override val serverOrigin: String = "https://biflok.example"
        override var isAdmin: Boolean = true
        var forumsResult: Outcome<ForumIndexDto> =
            Outcome.Ok(
                ForumIndexDto(
                    categories =
                        listOf(
                            ForumCategoryDto(
                                name = "Household",
                                forums = listOf(ForumDto(id = 1, slug = "general", title = "General")),
                            ),
                        ),
                ),
            )
        var threadsResult: Outcome<BoardThreadListDto> =
            Outcome.Ok(
                BoardThreadListDto(
                    threads = listOf(BoardThreadSummaryDto(id = 10, topic = "Dinner")),
                    more = true,
                ),
            )
        var threadResults = ArrayDeque<Outcome<BoardThreadDto>>()
        var beesResult: Outcome<List<BoardBeeDto>> = Outcome.Ok(listOf(BoardBeeDto(id = "researcher", name = "Researcher")))
        var createThreadResult: Outcome<BoardWriteResponse> = Outcome.Ok(BoardWriteResponse(11, 201))
        var replyResult: Outcome<BoardWriteResponse> = Outcome.Ok(BoardWriteResponse(10, 104))
        var reactResult: Outcome<BoardOkResponse> = Outcome.Ok(BoardOkResponse(true))
        var hideResult: Outcome<BoardOkResponse> = Outcome.Ok(BoardOkResponse(true))

        var forumsCalls = 0
        var threadsCalls = 0
        var threadCalls = 0
        var beesCalls = 0
        var createCalls = 0
        var replyCalls = 0
        var reactCalls = 0
        var hideCalls = 0
        var lastThreadSinceId: Int? = null
        var lastThreadsBefore: Int? = null
        var lastCreateArgs: List<String?>? = null
        var lastReplyArgs: Pair<String, Int?>? = null
        var lastReactArgs: Pair<Int, String>? = null
        var lastHideArgs: Pair<Int, String?>? = null

        override suspend fun forums(): Outcome<ForumIndexDto> {
            forumsCalls += 1
            return forumsResult
        }

        override suspend fun threads(
            forum: String?,
            before: Int?,
        ): Outcome<BoardThreadListDto> {
            threadsCalls += 1
            lastThreadsBefore = before
            return threadsResult
        }

        override suspend fun thread(
            id: Int,
            sinceId: Int?,
        ): Outcome<BoardThreadDto> {
            threadCalls += 1
            lastThreadSinceId = sinceId
            return threadResults.removeFirstOrNull()
                ?: Outcome.Err(ApiError.Server("No thread result queued"))
        }

        override suspend fun createThread(
            topic: String,
            body: String,
            forum: String?,
            visibility: String?,
        ): Outcome<BoardWriteResponse> {
            createCalls += 1
            lastCreateArgs = listOf(topic, body, forum, visibility)
            return createThreadResult
        }

        override suspend fun reply(
            threadId: Int,
            body: String,
            replyTo: Int?,
        ): Outcome<BoardWriteResponse> {
            replyCalls += 1
            lastReplyArgs = body to replyTo
            return replyResult
        }

        override suspend fun react(
            postId: Int,
            emoji: String,
        ): Outcome<BoardOkResponse> {
            reactCalls += 1
            lastReactArgs = postId to emoji
            return reactResult
        }

        override suspend fun hidePost(
            postId: Int,
            reason: String?,
        ): Outcome<BoardOkResponse> {
            hideCalls += 1
            lastHideArgs = postId to reason
            return hideResult
        }

        override suspend fun bees(): Outcome<List<BoardBeeDto>> {
            beesCalls += 1
            return beesResult
        }
    }

    private class FakeEvents : BoardEventSource {
        var lastThreadId: Int? = null

        override fun debouncedRefresh(threadId: Int?): Flow<BoardEvent> {
            lastThreadId = threadId
            return emptyFlow()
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

    @Test
    fun forumsViewModelLoadsRefreshesAndMapsErrors() {
        val repo = FakeBoardRepository()
        val events = FakeEvents()
        val vm = ForumsViewModel(repo, events)
        assertFalse(vm.state.value.loading)
        val slug =
            vm.state.value.index
                ?.categories
                ?.first()
                ?.forums
                ?.first()
                ?.slug
        assertEquals("general", slug)
        assertEquals(1, repo.forumsCalls)

        vm.refreshEvents()
        assertNull(events.lastThreadId)
        vm.onLiveEvent()
        assertEquals(2, repo.forumsCalls)

        repo.forumsResult = Outcome.Err(ApiError.Offline)
        vm.refresh()
        assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.state.value.error)
        assertFalse(vm.state.value.refreshing)

        repo.forumsResult = Outcome.Err(ApiError.NotFound)
        vm.retry()
        assertNull(vm.state.value.error)
        assertTrue(vm.state.value.unavailable)
    }

    @Test
    fun threadListViewModelLoadsPagedThreadsCreatesThreadAndKeepsExtras() {
        val repo = FakeBoardRepository()
        repo.threadsResult =
            Outcome.Ok(
                BoardThreadListDto(
                    threads = listOf(BoardThreadSummaryDto(id = 10, topic = "Dinner")),
                    more = true,
                    forum = ForumDto(slug = "general", title = "General"),
                ),
            )
        val vm = ThreadListViewModel("general", repo)
        val initial = vm.state.value
        assertFalse(initial.loading)
        assertEquals(1, initial.threads.size)
        assertTrue(initial.more)
        assertEquals(listOf("general"), initial.forums.map { it.slug })
        assertEquals(listOf("researcher"), initial.bees.map { it.id })

        repo.threadsResult =
            Outcome.Ok(
                BoardThreadListDto(
                    threads =
                        listOf(
                            BoardThreadSummaryDto(id = 10, topic = "Dinner"),
                            BoardThreadSummaryDto(id = 9, topic = "Older"),
                        ),
                    more = false,
                ),
            )
        vm.loadMore()
        assertEquals(10, repo.lastThreadsBefore)
        val threads = vm.state.value.threads
        val threadIds = threads.map { it.id }
        assertEquals(listOf(10, 9), threadIds)
        assertFalse(vm.state.value.more)

        var createdId: Int? = null
        vm.createThread("general", " New topic ", " Body ", "household") { createdId = it }
        assertEquals(11, createdId)
        assertEquals(listOf("New topic", "Body", "general", "household"), repo.lastCreateArgs)
        assertFalse(vm.state.value.creating)

        repo.createThreadResult = Outcome.Err(ApiError.Validation("A post needs a body"))
        vm.createThread("general", "x", "y")
        assertEquals("A post needs a body", vm.state.value.actionError)
        vm.dismissActionError()
        assertNull(vm.state.value.actionError)
    }

    @Test
    fun threadViewModelLoadsNewerPostsAndRunsReplyReactHide() {
        val repo = FakeBoardRepository()
        val first = boardThread(posts = listOf(boardPost(101, "First")))
        val newer = boardThread(posts = listOf(boardPost(102, "Second")))
        val refreshed = boardThread(posts = listOf(boardPost(101, "First"), boardPost(102, "Second")))
        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(first), Outcome.Ok(refreshed), Outcome.Ok(refreshed)))
        val events = FakeEvents()
        val vm = ThreadViewModel(10, repo, events)
        assertEquals(1, vm.state.value.posts.size)
        val bees = vm.state.value.bees
        val firstBee = bees.first()
        assertEquals("researcher", firstBee.id)

        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(newer)))
        vm.onLiveEvent(BoardEvent.Posted(threadId = 10, postId = 102))
        assertEquals(101, repo.lastThreadSinceId)
        val posts = vm.state.value.posts
        val postIds = posts.map { it.id }
        assertEquals(listOf(101, 102), postIds)

        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(refreshed)))
        var sent = false
        vm.reply(" Hello ", replyTo = 101) { sent = true }
        assertTrue(sent)
        assertEquals("Hello" to 101, repo.lastReplyArgs)
        assertFalse(vm.state.value.sending)

        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(refreshed)))
        var reacted = false
        vm.react(101, "👍") { reacted = true }
        assertTrue(reacted)
        assertEquals(101 to "👍", repo.lastReactArgs)

        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(refreshed)))
        vm.hidePost(101, "Off topic")
        assertEquals(101 to "Off topic", repo.lastHideArgs)

        vm.refreshEvents()
        assertEquals(10, events.lastThreadId)
    }

    @Test
    fun threadListReloadsExtrasOnRefreshAndRetryAfterTransientFailure() {
        val repo = FakeBoardRepository()
        repo.forumsResult = Outcome.Err(ApiError.Offline)
        repo.beesResult = Outcome.Err(ApiError.Offline)
        val vm = ThreadListViewModel("general", repo)

        assertEquals(1, repo.forumsCalls)
        assertEquals(1, repo.beesCalls)
        assertEquals(ApiError.UNREACHABLE_MESSAGE, vm.state.value.forumsError)
        assertTrue(vm.state.value.beesUnavailable)
        val state = vm.state.value
        val beesNotice = state.beesError ?: ""
        assertTrue(beesNotice.contains("@Name"))

        repo.forumsResult =
            Outcome.Ok(
                ForumIndexDto(
                    categories =
                        listOf(
                            ForumCategoryDto(
                                name = "Household",
                                forums = listOf(ForumDto(id = 1, slug = "general", title = "General")),
                            ),
                        ),
                ),
            )
        repo.beesResult = Outcome.Ok(listOf(BoardBeeDto(id = "researcher", name = "Researcher")))
        vm.retry()
        assertEquals(2, repo.forumsCalls)
        assertEquals(2, repo.beesCalls)
        val forums = vm.state.value.forums
        val bees = vm.state.value.bees
        assertEquals(listOf("general"), forums.map { it.slug })
        assertEquals(listOf("researcher"), bees.map { it.id })
        assertNull(vm.state.value.forumsError)
        assertNull(vm.state.value.beesError)
        assertFalse(vm.state.value.beesUnavailable)

        vm.refresh()
        assertEquals(3, repo.forumsCalls)
        assertEquals(3, repo.beesCalls)
    }

    @Test
    fun nonAdminGetsUnavailableSuggestionsWithoutCallingAdminBeesEndpoint() {
        val repo = FakeBoardRepository()
        repo.isAdmin = false
        repo.beesResult = Outcome.Err(ApiError.Forbidden("Administrator access required"))
        val listVm = ThreadListViewModel("general", repo)

        assertEquals(0, repo.beesCalls)
        val listBees = listVm.state.value.bees
        assertTrue(listBees.isEmpty())
        assertTrue(listVm.state.value.beesUnavailable)
        assertEquals(BEES_FORBIDDEN_NOTICE, listVm.state.value.beesError)

        val threadRepo = FakeBoardRepository()
        threadRepo.isAdmin = false
        threadRepo.threadResults = ArrayDeque(listOf(Outcome.Ok(boardThread(posts = listOf(boardPost(101, "First"))))))
        val threadVm = ThreadViewModel(10, threadRepo)
        assertEquals(0, threadRepo.beesCalls)
        assertTrue(threadVm.state.value.beesUnavailable)
        assertEquals(BEES_FORBIDDEN_NOTICE, threadVm.state.value.beesError)
    }

    @Test
    fun forbiddenAdminBeesResponseSurfacesGracefully() {
        val repo = FakeBoardRepository()
        repo.beesResult = Outcome.Err(ApiError.Forbidden("Administrator access required"))
        val listVm = ThreadListViewModel("general", repo)
        assertEquals(1, repo.beesCalls)
        assertEquals(1, listVm.state.value.threads.size)
        assertTrue(listVm.state.value.beesUnavailable)
        assertEquals(BEES_FORBIDDEN_NOTICE, listVm.state.value.beesError)

        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(boardThread(posts = listOf(boardPost(101, "First"))))))
        val threadVm = ThreadViewModel(10, repo)
        assertEquals(1, threadVm.state.value.posts.size)
        assertEquals(BEES_FORBIDDEN_NOTICE, threadVm.state.value.beesError)
    }

    @Test
    fun threadReloadsBeesOnRetryAndRefreshAfterTransientFailure() {
        val repo = FakeBoardRepository()
        repo.beesResult = Outcome.Err(ApiError.Offline)
        val first = boardThread(posts = listOf(boardPost(101, "First")))
        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(first), Outcome.Ok(first), Outcome.Ok(first)))
        val vm = ThreadViewModel(10, repo)

        assertEquals(1, repo.beesCalls)
        assertTrue(vm.state.value.beesUnavailable)

        repo.beesResult = Outcome.Ok(listOf(BoardBeeDto(id = "bumble", name = "Bumble")))
        vm.retry()
        assertEquals(2, repo.beesCalls)
        val bees = vm.state.value.bees
        assertEquals(listOf("bumble"), bees.map { it.id })
        assertNull(vm.state.value.beesError)

        vm.refresh()
        assertEquals(3, repo.beesCalls)
    }

    @Test
    fun writesRejectBodiesOverMaxBoardPostLength() {
        val repo = FakeBoardRepository()
        val vm = ThreadListViewModel("general", repo)
        vm.createThread("general", "Topic", "x".repeat(MAX_BOARD_POST + 1))
        assertEquals(0, repo.createCalls)
        val listState = vm.state.value
        val createError = listState.actionError ?: ""
        assertTrue(createError.contains("$MAX_BOARD_POST"))

        repo.threadResults = ArrayDeque(listOf(Outcome.Ok(boardThread(posts = listOf(boardPost(101, "First"))))))
        val threadVm = ThreadViewModel(10, repo)
        threadVm.reply("x".repeat(MAX_BOARD_POST + 1))
        assertEquals(0, repo.replyCalls)
        val threadState = threadVm.state.value
        val replyError = threadState.actionError ?: ""
        assertTrue(replyError.contains("$MAX_BOARD_POST"))
    }

    private fun boardThread(posts: List<BoardPostDto>): BoardThreadDto =
        BoardThreadDto(
            thread = BoardThreadSummaryDto(id = 10, topic = "Dinner"),
            posts = posts,
            forum = ForumDto(slug = "general", title = "General"),
        )

    private fun boardPost(
        id: Int,
        body: String,
    ): BoardPostDto =
        BoardPostDto(
            id = id,
            author = BoardAuthorDto(kind = "person", ref = "hugo", name = "Hugo"),
            body = body,
            createdAt = "2026-12-16T10:00:00Z",
        )
}
