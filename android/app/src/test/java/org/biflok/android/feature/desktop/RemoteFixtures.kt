package org.biflok.android.feature.desktop

import java.io.File

/** Reads desktop/protocol-fixtures/remote/<side>/<type>.json from the test classpath. */
internal object RemoteFixtures {
    private fun directory(side: String): File {
        val url =
            requireNotNull(RemoteFixtures::class.java.classLoader?.getResource("remote/$side")) {
                "remote/$side fixtures are not on the test classpath"
            }
        return File(url.toURI())
    }

    /** File stem (= message `type`) to JSON text. */
    fun all(side: String): Map<String, String> =
        directory(side)
            .listFiles { file -> file.extension == "json" }
            .orEmpty()
            .sortedBy { it.name }
            .associate { it.nameWithoutExtension to it.readText() }

    fun server(type: String): String = requireNotNull(all("server")[type]) { "No server fixture $type" }

    fun phone(type: String): String = requireNotNull(all("phone")[type]) { "No phone fixture $type" }

    fun serverMessage(type: String): ServerMessage = requireNotNull(decodeServerMessage(server(type)))
}
