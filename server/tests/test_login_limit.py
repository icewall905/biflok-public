"""Guessing passwords gets slow: ten wrong ones make a name wait."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from biflok import auth


def test_ten_wrong_passwords_make_the_name_wait_and_others_not():
    state = SimpleNamespace()

    async def check(request, response, username, password):
        if password != "right":
            raise HTTPException(401, "Invalid username or password")
        return {"username": username}

    async def attempt(username, password, address="192.0.2.1"):
        request = SimpleNamespace(app=SimpleNamespace(state=state), client=SimpleNamespace(host=address))
        try:
            await auth.login(request, None, username, password)
        except HTTPException as error:
            return error.status_code
        return 200

    async def exercise():
        with patch.object(auth, "check_login", check), patch.object(auth, "monotonic", lambda: now):
            now = 1000.0
            for _ in range(9):
                assert await attempt("hugo", "wrong") == 401
            assert await attempt("hugo", "right") == 200, "a right one starts the count again"
            for _ in range(10):
                assert await attempt("Hugo", "wrong") == 401
            assert await attempt("hugo", "right") == 429
            assert await attempt("mila", "right") == 200
            assert await attempt("hugo", "right", "192.0.2.2") == 200
            now += auth.FAILURE_WINDOW_SECONDS + 1
            assert await attempt("hugo", "right") == 200
    asyncio.run(exercise())


@pytest.mark.parametrize("tries", [auth.MAX_TRACKED + 5])
def test_made_up_names_do_not_fill_the_memory(tries):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    for number in range(tries):
        auth.recent_failures(request, (f"name-{number}", ""))
    assert len(request.app.state.login_failures) == auth.MAX_TRACKED
