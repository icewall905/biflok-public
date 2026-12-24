"""An agent clears a follow-up mark through /agent/api once it has dealt with the turn."""

from datetime import UTC, datetime
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from biflok import agent_api
from biflok.api import create_app
from biflok.config import Backend, Settings


class AgentFollowupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.app.state.db = object()
        self.app.state.settings = Settings(api_key="service-key",
                                           primary=Backend(url="http://model.test/v1", model="fixture"))
        self.access = agent_api.Access("full", None, 7, True)
        self.app.dependency_overrides[agent_api.agent_token] = lambda: self.access
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test"))
        self.audit = AsyncMock(return_value=1)
        patcher = patch("biflok.agent_api.api_tokens.record_audit", self.audit)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_a_writing_full_token_clears_a_mark_and_is_audited(self):
        with patch("biflok.agent_api.followups.unmark", AsyncMock(return_value=True)) as unmark:
            reply = await self.api.delete("/agent/api/turns/1290/followup")
        self.assertEqual(reply.status_code, 204)
        unmark.assert_awaited_once_with(self.app.state.db, 1290)
        self.audit.assert_awaited_once()
        self.assertEqual(self.audit.await_args.args[1:4], (7, "agent_api.followup.clear", {"turn_id": 1290}))

    async def test_a_turn_without_a_mark_is_404(self):
        with patch("biflok.agent_api.followups.unmark", AsyncMock(return_value=False)):
            reply = await self.api.delete("/agent/api/turns/5/followup")
        self.assertEqual(reply.status_code, 404)
        self.assertFalse(self.audit.await_args.kwargs["ok"])

    async def test_tokens_that_may_not_write_are_refused(self):
        for access in (agent_api.Access("full", None),                     # the deployment token
                       agent_api.Access("full", None, 7, False),           # no Allow writes
                       agent_api.Access("limited", "hugo", 8, True)):     # limited never writes
            self.access = access
            with self.subTest(access=access), \
                    patch("biflok.agent_api.followups.unmark", AsyncMock()) as unmark:
                reply = await self.api.delete("/agent/api/turns/1290/followup")
                self.assertEqual(reply.status_code, 403)
                unmark.assert_not_awaited()

    async def test_the_marks_are_listed_for_a_full_token(self):
        row = {"id": 1290, "created_at": datetime(2026, 12, 18, tzinfo=UTC), "used_mail": False, "comment": None,
               "marked_by": "hugo", "input": "Vacuum the living room."}
        with patch("biflok.agent_api.followups.listing", AsyncMock(return_value=[row])):
            reply = await self.api.get("/agent/api/followups", params={"format": "text"})
        self.assertEqual(reply.status_code, 200)
        self.assertIn("1290", reply.text)
        self.assertIn("Vacuum the living room.", reply.text)
        self.access = agent_api.Access("limited", "hugo", 8, False)
        self.assertEqual((await self.api.get("/agent/api/followups")).status_code, 403)


if __name__ == "__main__":
    unittest.main()
