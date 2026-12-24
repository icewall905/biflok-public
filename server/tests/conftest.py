"""Shared test setup."""

import pytest

from biflok import llm


@pytest.fixture(autouse=True)
def no_resting_backends():
    # A backend that failed in one test must not be passed over in the next.
    llm.resting.clear()
    # Nor may the stall it reported keep the next test's background work waiting.
    llm.interactive_gate.linger_until = 0.0
    yield
    llm.resting.clear()
