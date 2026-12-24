"""Whether house events are wanted, when the database does not answer. Needs no database."""

import asyncio
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy.exc import OperationalError
from starlette.websockets import WebSocketDisconnect

from biflok.house import events

KEY = {"Authorization": "Bearer fixture-bridge-key"}


class Away:
    def __init__(self, error):
        self.error = error

    def connect(self):
        raise self.error


@pytest.mark.parametrize("error", [OperationalError("SELECT", {}, Exception("restarting")), ConnectionRefusedError()])
def test_a_database_that_is_away_is_not_a_no(error):
    with pytest.raises(events.UNREACHABLE):
        asyncio.run(events.offered(Away(error)))
    app = FastAPI()
    app.state.db = Away(error)
    app.state.settings = SimpleNamespace(api_key=SecretStr("fixture-bridge-key"))
    app.include_router(events.router)
    with TestClient(app) as client, pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/v1/bridge/events", headers=KEY):
            pass
    assert closed.value.code == 1013
