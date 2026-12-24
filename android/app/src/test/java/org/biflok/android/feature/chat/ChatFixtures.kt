package org.biflok.android.feature.chat

object ChatFixtures {
    fun text(name: String): String =
        checkNotNull(ChatFixtures::class.java.classLoader?.getResource("fixtures/chat/$name")) {
            "Missing chat fixture: $name"
        }.readText()
}
