import unittest

import httpx

from biflok import speaker_feedback


class AffirmativeTest(unittest.TestCase):
    def test_natural_confirmations(self):
        for reply in ("Yep", "Yes I heard it", "I got you!", "Got it, thanks", "Okay, coming",
                      "Roger that", "Thank you", "Uh-huh", "Sure thing", "Alright, no problem",
                      "Mm-hmm", "I'm on it", "Ja tak", "Modtaget", "Jeg har hørt den", "Yeah yeah I’m on it"):
            with self.subTest(reply=reply):
                self.assertTrue(speaker_feedback.affirmative(reply))

    def test_denials_noise_and_long_speech(self):
        for reply in (None, "", "No", "Nope", "I didn’t hear it", "I can't hear you", "Uh-uh",
                      "What?", "Nej", "Jeg hørte det ikke",
                      "and then she told me the whole story about the car and it was good really good"):
            with self.subTest(reply=reply):
                self.assertFalse(speaker_feedback.affirmative(reply))


class AskTest(unittest.IsolatedAsyncioTestCase):
    async def outcome(self, answer):
        satellite = "assist_satellite.office"

        def handler(request):
            return httpx.Response(200, json={"service_response": {satellite: answer}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://ha") as client:
            return await speaker_feedback.ask(client, satellite, "Your timer is up. Please confirm.")

    async def test_unmatched_sentence_is_classified(self):
        self.assertEqual(await self.outcome({"id": None, "sentence": "Yes I heard it"}), "received")
        self.assertEqual(await self.outcome({"id": None, "sentence": "I got you!"}), "received")
        self.assertEqual(await self.outcome({"id": None, "sentence": "No"}), "missed")
        self.assertEqual(await self.outcome({"id": None, "sentence": ""}), "missed")
        self.assertEqual(await self.outcome({"id": "received", "sentence": "yep"}), "received")
