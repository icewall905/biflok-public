package org.biflok.android.feature.board

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class MentionTest {
    private val bees =
        listOf(
            BoardBeeDto(id = "researcher", name = "Researcher", role = "worker"),
            BoardBeeDto(id = "bumble", name = "Bumble", role = "planner"),
            BoardBeeDto(id = "writer", name = "Writer Bee", role = "worker"),
        )

    @Test
    fun mentionQueryDetectsAtStartAndAfterWhitespace() {
        assertEquals(MentionQuery(0, 1, ""), mentionQuery("@", 1))
        assertEquals(MentionQuery(0, 4, "res"), mentionQuery("@res", 4))
        assertEquals(MentionQuery(6, 10, "res"), mentionQuery("Hello @res", 10))
        assertEquals(MentionQuery(6, 10, "res"), mentionQuery("Hello @res tail", 10))
        assertNull(mentionQuery("Hello", 5))
        assertNull(mentionQuery("mail@example.com", 16))
        assertNull(mentionQuery("@res tail", 9))
        assertNull(mentionQuery("Hello @res", 6))
    }

    @Test
    fun suggestMentionsFiltersByPrefixAndContains() {
        assertEquals(listOf("researcher"), suggestMentions(bees, "res").map { it.id })
        assertEquals(listOf("writer"), suggestMentions(bees, "writer").map { it.id })
        assertEquals(listOf("writer"), suggestMentions(bees, "bee").map { it.id })
        assertEquals(listOf("researcher", "bumble", "writer"), suggestMentions(bees, "").map { it.id })
        assertEquals(listOf("bumble"), suggestMentions(bees, "BUM").map { it.id })
        assertEquals(1, suggestMentions(bees, "", limit = 1).size)
    }

    @Test
    fun insertMentionReplacesTypedQueryAndMovesCursor() {
        val edited = insertMention("Hello @res", 10, bees.first())
        assertEquals("Hello @Researcher ", edited.text)
        assertEquals(edited.text.length, edited.cursor)

        val empty = insertMention("@", 1, bees[1])
        assertEquals("@Bumble ", empty.text)
        assertEquals(8, empty.cursor)

        val middle = insertMention("Say @res please", 8, bees.first())
        assertEquals("Say @Researcher  please", middle.text)
        assertEquals("Say @Researcher ".length, middle.cursor)
    }

    @Test
    fun mentionedAgentsMatchesNameOrIdCaseInsensitively() {
        val found = mentionedAgents("Ask @researcher and @Bumble, not @nobody.", bees)
        assertEquals(listOf("researcher", "bumble"), found)
        assertEquals(listOf("bumble"), mentionedAgents("@BUMBLE", bees))
        assertEquals(emptyList<String>(), mentionedAgents("no mentions", bees))
    }

    @Test
    fun mentionedAgentsMatchesMultiWordBeeNamesBeforeSingleTokens() {
        val multi =
            listOf(
                BoardBeeDto(id = "writer-bee", name = "Writer Bee", role = "worker"),
                BoardBeeDto(id = "researcher", name = "Researcher", role = "worker"),
            )
        assertEquals(listOf("writer-bee"), mentionedAgents("Ask @Writer Bee to help", multi))
        assertEquals(listOf("writer-bee"), mentionedAgents("ask @writer bee please", multi))
        assertEquals(listOf("writer-bee"), mentionedAgents("@Writer Bee ", multi))
        assertEquals(emptyList<String>(), mentionedAgents("@Writer Bees", multi))
        assertEquals(listOf("researcher"), mentionedAgents("@Researcher, @nobody", multi))
    }
}
