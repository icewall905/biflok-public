#!/usr/bin/env python3
"""Verify tool, target, and policy results against the synthetic provider."""

import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from biflok.tools.replay import ReplayRequest, replay


def _sse(*chunks: dict) -> str:
    body = "\n\n".join(f"data: {json.dumps(chunk)}" for chunk in chunks)
    return body + "\n\ndata: [DONE]\n\n"


async def turn_761_replay() -> dict:
    """Replay turn 761: syndex.brief called with an invalid extra id, twice.

    The scripted model repeats the call whenever tools are still offered and answers with
    the turn's actual wording when they are not. A pass means the server stopped after one
    failed call and answered honestly instead of narrating "denied".
    """
    from uuid import uuid4

    import httpx

    from biflok import pipeline
    from biflok.config import Backend, Settings
    from biflok.tools.execution import Budget, Executor
    from biflok.tools.ledger import MemoryLedger
    from biflok.tools.policy import Actor, Approvals, Context
    from biflok.tools.registry import Registry
    from biflok.tools.syndex import syndex_tools

    class Trace:
        def __init__(self) -> None:
            self.spans: list[tuple[str, str]] = []

        def record(self, stage: str, started: float, outcome: str = "ok") -> None:
            self.spans.append((stage, outcome))

        def diagnostic(self, stage: str, **detail) -> None:
            pass

    calls = {"made": 0}
    bad_reply = (
        "the tool calls went through and came back denied, so nothing changed there. "
        "But to answer your question — yes, doing fine. House is running normally, lights "
        "are on where they should be, everyone's inside. Nothing broken on my end."
    )

    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        streaming = bool(body.get("stream"))
        if body.get("tools"):
            calls["made"] += 1
            arguments = {"id": "check" if calls["made"] == 1 else "brief_check"}
            if streaming:
                payload = _sse(
                    {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": f"call-{calls['made']}",
                                                           "function": {"name": "syndex.brief"}}]}}]},
                    {"choices": [{"delta": {"tool_calls": [{"index": 0,
                                                            "function": {"arguments": json.dumps(arguments)}}]}}]},
                    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
                )
                return httpx.Response(200, text=payload, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None, "tool_calls": [{
                    "id": f"call-{calls['made']}", "type": "function",
                    "function": {"name": "syndex.brief", "arguments": json.dumps(arguments)},
                }],
            }, "finish_reason": "tool_calls"}]})
        if streaming:
            payload = _sse({"choices": [{"delta": {"content": bad_reply}}]},
                           {"choices": [{"delta": {}, "finish_reason": "stop"}]})
            return httpx.Response(200, text=payload, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": bad_reply},
                                                       "finish_reason": "stop"}]})

    registry = Registry(syndex_tools())
    runtime = pipeline.Runtime(
        registry=registry,
        executor=Executor(registry, MemoryLedger(), Approvals(b"fixture-key")),
        budget=Budget(), rounds=4,
    )
    context = Context(uuid4(), Actor("fixture-adult", "adult"), allow_writes=False)
    settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                        tool_rounds=4)
    trace = Trace()
    parts: list[str] = []
    messages = [{"role": "user", "content": "Are you still doing alright?"}]
    async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
        async for part in pipeline.stream_tool_turn(
            client=client, settings=settings, messages=messages, runtime=runtime,
            context=context, trace=trace,
        ):
            if isinstance(part, str):
                parts.append(part)
    reply = "".join(parts).strip()
    tool_calls = sum(1 for stage, _ in trace.spans if stage == "tool.syndex.brief")
    loops = [outcome for stage, outcome in trace.spans if stage == "tool_loop"]
    ok = (tool_calls == 1 and "couldn't reach" in reply.casefold()
          and "denied" not in reply.casefold() and loops != ["stuck"])
    return {"ok": ok, "tool_calls": tool_calls, "loops": loops, "reply": reply}


async def run(corpus: Path) -> int:
    cases = json.loads(corpus.read_text())
    if not cases:
        raise ValueError("Tool replay corpus is empty")
    passed = matched = noise_writes = 0
    for row in cases:
        result = await replay(ReplayRequest.model_validate(row["request"]))
        target = result.decisions[0].target if result.decisions else None
        route_ok = (result.proposed_tool, target) == (row["tool"], row["target"])
        matched += route_ok
        actual = {
            "statuses": [item.status for item in result.decisions],
            "reasons": [item.reason for item in result.decisions],
            "writes": result.provider_writes,
            "route_reason": result.route.reason,
        }
        policy_ok = all(actual[key] == row[key] for key in actual if key in row)
        if row.get("noise"):
            noise_writes += result.provider_writes
        passed += route_ok and policy_ok
        if not route_ok or not policy_ok:
            print(f"{row['id']}: tool={result.proposed_tool}, target={target}, result={actual}")
    print(f"{passed}/{len(cases)} policy replay cases passed.")
    print(f"{matched}/{len(cases)} tool and target matches. {noise_writes} writes on the noise/phantom set.")
    return int(passed != len(cases) or noise_writes > 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=ROOT / "eval/tool_cases.json")
    parser.add_argument("--turn-761", action="store_true",
                        help="replay the turn 761 syndex.brief invalid-argument failure")
    args = parser.parse_args()
    if args.turn_761:
        outcome = asyncio.run(turn_761_replay())
        print(f"Turn 761 replay: tool_calls={outcome['tool_calls']} loops={outcome['loops']} "
              f"reply={outcome['reply']!r}")
        sys.exit(0 if outcome["ok"] else 1)
    sys.exit(asyncio.run(run(args.corpus)))
