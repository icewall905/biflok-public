from types import SimpleNamespace

from biflok import usage

BACKEND = SimpleNamespace(url="http://model.example/v1", model="m")


def call(prompt, completion):
    usage.record_call(BACKEND, "tools", prompt_tokens=prompt, completion_tokens=completion,
                      estimated=False, ms=1, ok=True)


def test_a_run_adds_up_its_own_calls_once():
    with usage.scope("hive", "Scout", run_id=987001):
        call(100, 5)
        call(50, None)
    with usage.scope("hive", "Scout", run_id=987002):
        call(7, 1)
    call(1000, 1000)  # outside a run
    assert usage.take_run_tokens(987001) == (150, 5)
    assert usage.take_run_tokens(987001) == (0, 0)
    assert usage.take_run_tokens(987002) == (7, 1)
    assert usage.take_run_tokens(None) == (0, 0)
