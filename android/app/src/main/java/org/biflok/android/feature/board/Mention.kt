package org.biflok.android.feature.board

data class MentionQuery(
    val start: Int,
    val end: Int,
    val query: String,
)

/** Finds the `@query` being typed at [cursor], if the cursor is inside a mention token. */
fun mentionQuery(
    text: String,
    cursor: Int,
): MentionQuery? {
    val position = cursor.coerceIn(0, text.length)
    var index = position - 1
    while (index >= 0) {
        val char = text[index]
        if (char == '@') {
            if (index > 0) {
                val before = text[index - 1]
                if (before.isLetterOrDigit() || before == '_' || before == '-') return null
            }
            val fragment = text.substring(index + 1, position)
            if (fragment.any { it.isWhitespace() }) return null
            return MentionQuery(start = index, end = position, query = fragment)
        }
        if (char.isWhitespace()) return null
        index -= 1
    }
    return null
}

/** Suggestions for the mention fragment, prefix matches first (all bees for an empty query). */
fun suggestMentions(
    bees: List<BoardBeeDto>,
    query: String,
    limit: Int = 6,
): List<BoardBeeDto> {
    val needle = query.trim().lowercase()
    if (needle.isEmpty()) return bees.take(limit)
    val prefix =
        bees.filter { bee ->
            bee.name.lowercase().startsWith(needle) || bee.id.lowercase().startsWith(needle)
        }
    val contains =
        bees.filter { bee ->
            bee !in prefix &&
                (bee.name.lowercase().contains(needle) || bee.id.lowercase().contains(needle))
        }
    return (prefix + contains).take(limit)
}

/** Replaces the mention token under the cursor with `@Name ` and returns the cursor after it. */
fun insertMention(
    text: String,
    cursor: Int,
    bee: BoardBeeDto,
): MentionInsert {
    val position = cursor.coerceIn(0, text.length)
    val query = mentionQuery(text, position)
    val replacement = "@${bee.name.ifBlank { bee.id }} "
    return if (query != null) {
        val updated = text.replaceRange(query.start, query.end, replacement)
        MentionInsert(text = updated, cursor = query.start + replacement.length)
    } else {
        val updated = text.substring(0, position) + replacement + text.substring(position)
        MentionInsert(text = updated, cursor = position + replacement.length)
    }
}

/**
 * Mirrors server hive/board.py parse_mentions: bee ids mentioned by `@Name` or `@id`, matching
 * full (possibly multi-word) bee names before shorter names or ids, longest needle first.
 */
fun mentionedAgents(
    text: String,
    bees: List<BoardBeeDto>,
): List<String> {
    if (bees.isEmpty() || text.isEmpty()) return emptyList()
    val candidates = mutableListOf<Pair<String, String>>()
    bees.forEach { bee ->
        val name = bee.name.trim()
        val id = bee.id.trim()
        listOf(name, id).filter { it.isNotEmpty() }.forEach { needle ->
            candidates += needle.lowercase() to id
        }
    }
    if (candidates.isEmpty()) return emptyList()
    val mapping = linkedMapOf<String, String>()
    candidates
        .sortedByDescending { it.first.length }
        .forEach { (needle, id) -> mapping.putIfAbsent(needle, id) }
    val pattern =
        Regex(
            "(?<![A-Za-z0-9_])@(" +
                mapping.keys.joinToString("|") { Regex.escape(it) } +
                ")(?![A-Za-z0-9_-])",
            RegexOption.IGNORE_CASE,
        )
    val found = mutableListOf<String>()
    pattern.findAll(text).forEach { match ->
        val beeId = mapping[match.groupValues[1].lowercase()] ?: return@forEach
        if (beeId !in found) found += beeId
    }
    return found
}
