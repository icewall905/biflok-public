package org.biflok.android.feature.board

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

class BoardRepositoryTest {
    private lateinit var harness: BoardTestHarness
    private lateinit var repository: BoardRepository

    @Before
    fun setUp() {
        harness = BoardTestHarness()
        repository = harness.repository()
    }

    @After
    fun tearDown() {
        harness.close()
    }

    @Test
    fun forumsParsesFixtureAndUsesBoardEndpoint() =
        runBlocking {
            harness.enqueueJson(200, "forums.json")

            val result = repository.forums() as Outcome.Ok

            val index = result.value
            assertEquals(listOf("Household", "The Hive"), index.categories.map { it.name })
            val announcements =
                index.categories
                    .first()
                    .forums
                    .first()
            assertEquals("announcements", announcements.slug)
            assertEquals(2, announcements.threadCount)
            assertEquals(5, announcements.postCount)
            assertEquals("Dinner at six", announcements.lastPost?.topic)
            assertEquals("Hugo", announcements.lastPost?.author.authorDisplayName())
            assertEquals("Researcher", index.totals.newestMember.authorDisplayName())
            assertEquals(3, index.totals.threads)
            assertEquals("http://localhost:${harness.server.port}", repository.serverOrigin)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/board/forums", request.url.encodedPath)
        }

    @Test
    fun threadsParsesFixtureAndSendsForumAndBeforePaging() =
        runBlocking {
            harness.enqueueJson(200, "threads.json")

            val first = repository.threads(forum = "announcements") as Outcome.Ok
            val page = first.value
            assertEquals(1, page.threads.size)
            val thread = page.threads.single()
            assertEquals(10, thread.id)
            assertEquals("Dinner at six", thread.topic)
            assertEquals(2, thread.replyCountOrDerived())
            assertTrue(thread.pinned)
            assertEquals("Hugo", thread.startedBy.authorDisplayName())
            assertEquals("Researcher", thread.lastPost?.author.authorDisplayName())
            assertEquals("Announcements", page.forum?.title)
            assertEquals(false, page.more)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/board/threads", request.url.encodedPath)
            assertEquals("announcements", request.url.queryParameter("forum"))
            assertNull(request.url.queryParameter("before"))

            harness.enqueueJson(200, "threads.json")
            repository.threads(forum = "announcements", before = 10)
            val paged = harness.takeRequest()
            assertEquals("10", paged.url.queryParameter("before"))
            assertEquals("announcements", paged.url.queryParameter("forum"))
        }

    @Test
    fun threadParsesFixtureAndSendsLimitAndSinceId() =
        runBlocking {
            harness.enqueueJson(200, "thread.json")

            val result = repository.thread(10) as Outcome.Ok
            val data = result.value
            assertEquals("Dinner at six", data.thread.topic)
            assertEquals(2, data.posts.size)
            val firstPost = data.posts.first()
            assertEquals(101, firstPost.id)
            assertEquals("person", firstPost.author.kind)
            assertEquals("Hugo", firstPost.author.displayName())
            assertEquals("Admin", firstPost.author.rankLabel())
            assertEquals(listOf("researcher"), firstPost.mentions)
            assertEquals(2, firstPost.reactions["👍"])
            assertEquals(listOf("Hugo", "Researcher"), firstPost.reactedBy["👍"])
            assertEquals("Hugo and Researcher reacted 👍", firstPost.reactionTitle("👍"))
            val secondPost = data.posts[1]
            assertEquals("bee", secondPost.author.kind)
            assertEquals("Worker bee", secondPost.author.rankLabel())
            assertEquals(101, secondPost.replyTo)
            assertEquals("/avatars/researcher.png", secondPost.author.avatar)
            assertEquals("Announcements", data.forum?.title)

            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/board/threads/10", request.url.encodedPath)
            assertEquals("200", request.url.queryParameter("limit"))
            assertNull(request.url.queryParameter("since_id"))

            harness.enqueueJson(200, "thread_since.json")
            val newer = repository.thread(10, sinceId = 102) as Outcome.Ok
            val newerPost = newer.value.posts.single()
            assertEquals(103, newerPost.id)
            val sinceRequest = harness.takeRequest()
            assertEquals("102", sinceRequest.url.queryParameter("since_id"))
            assertEquals("200", sinceRequest.url.queryParameter("limit"))
        }

    @Test
    fun writesUseExactPathsAndBodies() =
        runBlocking {
            harness.enqueueJson(200, "create_thread.json")
            val created =
                repository.createThread(
                    topic = "New topic",
                    body = "Hello @Researcher",
                    forum = "general",
                    visibility = "household",
                ) as Outcome.Ok
            assertEquals(11, created.value.threadId)
            assertEquals(201, created.value.postId)
            val createRequest = harness.takeRequest()
            assertEquals("POST", createRequest.method)
            assertEquals("/admin/api/hive/board/threads", createRequest.url.encodedPath)
            val createBody = parseBody(createRequest)
            assertEquals(JsonPrimitive("New topic"), createBody["topic"])
            assertEquals(JsonPrimitive("Hello @Researcher"), createBody["body"])
            assertEquals(JsonPrimitive("general"), createBody["forum"])
            assertEquals(JsonPrimitive("household"), createBody["visibility"])

            harness.enqueueJson(200, "create_post.json")
            val reply = repository.reply(10, "A reply", replyTo = 101) as Outcome.Ok
            assertEquals(104, reply.value.postId)
            val replyRequest = harness.takeRequest()
            assertEquals("POST", replyRequest.method)
            assertEquals("/admin/api/hive/board/threads/10/posts", replyRequest.url.encodedPath)
            val replyBody = parseBody(replyRequest)
            assertEquals(JsonPrimitive("A reply"), replyBody["body"])
            assertEquals(JsonPrimitive(101), replyBody["reply_to"])

            harness.enqueueJson(200, "reaction.json")
            val reaction = repository.react(101, "👍") as Outcome.Ok
            assertTrue(reaction.value.ok)
            val reactRequest = harness.takeRequest()
            assertEquals("POST", reactRequest.method)
            assertEquals("/admin/api/hive/board/posts/101/reactions", reactRequest.url.encodedPath)
            assertEquals(JsonPrimitive("👍"), parseBody(reactRequest)["emoji"])

            harness.enqueueJson(200, "hide.json")
            val hidden = repository.hidePost(101, "Off topic") as Outcome.Ok
            assertTrue(hidden.value.ok)
            val hideRequest = harness.takeRequest()
            assertEquals("POST", hideRequest.method)
            assertEquals("/admin/api/hive/board/posts/101/hide", hideRequest.url.encodedPath)
            assertEquals(JsonPrimitive("Off topic"), parseBody(hideRequest)["reason"])
        }

    @Test
    fun beesParsesFixture() =
        runBlocking {
            harness.enqueueJson(200, "bees.json")

            val result = repository.bees() as Outcome.Ok

            assertEquals(listOf("researcher", "bumble"), result.value.map { it.id })
            assertEquals("Researcher", result.value.first().name)
            assertEquals("teal", result.value.first().accent)
            val request = harness.takeRequest()
            assertEquals("GET", request.method)
            assertEquals("/admin/api/hive/bees", request.url.encodedPath)
        }

    @Test
    fun beesForbiddenIsSurfacedAsOutcomeError() =
        runBlocking {
            harness.enqueueJson(403, "error_bees_403.json")
            val result = repository.bees()
            assertTrue(result is Outcome.Err)
            assertEquals(
                ApiError.Forbidden("Administrator access required"),
                (result as Outcome.Err).error,
            )
            val request = harness.takeRequest()
            assertEquals("/admin/api/hive/bees", request.url.encodedPath)
        }

    @Test
    fun errorResponsesMapToApiErrors() =
        runBlocking {
            harness.enqueueJson(403, "error_403.json")
            val forbidden = repository.hidePost(101, "x")
            assertEquals(
                Outcome.Err(ApiError.Forbidden("Only an administrator can hide board posts")),
                forbidden,
            )

            harness.enqueueJson(422, "error_422.json")
            val invalid = repository.reply(10, "x")
            assertEquals(
                Outcome.Err(ApiError.Validation("A post may be at most 2000 characters")),
                invalid,
            )
        }

    private fun parseBody(request: mockwebserver3.RecordedRequest): JsonObject =
        BiflokJson.parseToJsonElement(checkNotNull(request.body).utf8()) as JsonObject
}
