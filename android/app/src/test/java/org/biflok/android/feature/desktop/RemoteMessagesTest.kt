package org.biflok.android.feature.desktop

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RemoteMessagesTest {
    private fun parse(text: String) = Json.parseToJsonElement(text)

    @Test
    fun everyPhoneFixtureParsesAndRoundTrips() {
        val fixtures = RemoteFixtures.all("phone")
        assertEquals(PHONE_MESSAGE_TYPES, fixtures.keys)
        fixtures.forEach { (type, text) ->
            val message = decodePhoneMessage(text)
            val encoded = encodePhoneMessage(message)
            assertEquals("phone $type", parse(text), parse(encoded))
            assertEquals(type, (parse(encoded).jsonObject["type"] as JsonPrimitive).content)
        }
    }

    @Test
    fun everyServerFixtureParsesAndRoundTrips() {
        val fixtures = RemoteFixtures.all("server")
        assertEquals(SERVER_TO_PHONE_TYPES, fixtures.keys)
        fixtures.forEach { (type, text) ->
            val message = decodeServerMessage(text)
            assertTrue("server $type decoded to $message", message != null && message !is ServerUnknown)
            val encoded = encodeServerMessage(message!!)
            assertEquals("server $type", parse(text), parse(encoded))
        }
    }

    @Test
    fun helpersBuildTheDocumentedPhoneShapes() {
        assertEquals(
            parse("""{"type":"hello","client":"biflok-android","version":"0.1.0","protocol":1}"""),
            parse(encodePhoneMessage(PhoneHello(client = "biflok-android", version = "0.1.0"))),
        )
        assertEquals(parse("""{"type":"detach"}"""), parse(encodePhoneMessage(PhoneDetach)))
        assertEquals(parse("""{"type":"ping"}"""), parse(encodePhoneMessage(PhonePing)))
        assertEquals(
            parse("""{"type":"turn","id":"t","text":"hi","allow_actions":false,"speak":false}"""),
            parse(encodePhoneMessage(PhoneTurn(id = "t", text = "hi"))),
        )
    }

    @Test
    fun unknownTypesAndBadInputDoNotThrow() {
        assertEquals(ServerUnknown("session.future"), decodeServerMessage("""{"type":"session.future","x":1}"""))
        assertNull(decodeServerMessage("not json"))
        assertNull(decodeServerMessage("[]"))
        assertNull(decodeServerMessage("""{"no":"type"}"""))
        assertNull(decodeServerMessage("""{"type":"welcome"}"""))
    }

    @Test
    fun additiveServerFieldsAreTolerated() {
        val message = decodeServerMessage("""{"type":"pong","extra":true}""")
        assertEquals(ServerPong, message)
        val welcome = decodeServerMessage("""{"type":"welcome","person":"p","role":"user","new_field":[1]}""")
        assertEquals(ServerWelcome(person = "p", role = "user"), welcome)
    }

    @Test
    fun frameToStringNeverIncludesImageData() {
        val frame = RemoteFixtures.serverMessage("frame") as ServerFrame
        assertTrue(frame.data!!.startsWith("data:image/jpeg;base64,"))
        assertFalse(frame.toString().contains("base64"))
        val state = reduceRemote(RemoteState(), frame)
        assertFalse(state.toString().contains("base64"))
    }

    @Test
    fun actionArgsKeepArbitraryJson() {
        val action = RemoteFixtures.serverMessage("action") as ServerAction
        assertEquals(JsonObject(mapOf("x" to JsonPrimitive(640), "y" to JsonPrimitive(360))), action.args)
    }

    @Test
    fun liveSessionsParsesSessionItems() {
        val sessions = RemoteFixtures.serverMessage("sessions") as ServerSessions
        val items = Json.parseToJsonElement(RemoteFixtures.server("sessions")).jsonObject["items"]
        val body = """{"items":$items}"""
        assertEquals(sessions.items, decodeLiveSessions(body).items)
    }
}
