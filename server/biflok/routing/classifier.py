"""Schema-constrained model fallback for ambiguous routing previews."""

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
import json
import logging
from math import exp
from time import monotonic

import httpx
from pydantic import ValidationError

from ..config import Backend
from ..llm import endpoint_slots, endpoint_url, rests
from .catalog import RoutingConfig, defaults
from .engine import CLASSIFIER_SECONDS, CLASSIFIER_SLOT_SECONDS, SPARE_SECONDS, ClassifierContext, ModelRoute

logger = logging.getLogger("biflok.routing")

ROUTING_INSTRUCTIONS = (
    "Classify the utterance. Do not answer it. "
    "First decide whether the speaker is talking to the assistant at all. "
    "A microphone hears the television, the radio, song lyrics, people talking to each other, "
    "third-person narration and reactions to the room; none of that is a request, and naming a topic, "
    "a person or a device does not make it one. "
    "A question mark comes from transcription and is not evidence of a question to you. "
    "When unsure between ignore and chat, prefer ignore. "
    "Set ignore=true with no capabilities for overheard speech, standalone reactions and clipped "
    "fragments with no question or command. "
    "Examples of ignore=true: 'under or they're gonna get healed?', 'how'd you get rid of them? i didn't.', "
    "'oh, there's a guy on the stairs.', 'so i'm using my time to portion and buy a great material.', "
    "'pete, where the fuck is your belt?', 'when it comes up, it's.'. "
    "Keep clear commands, questions aimed at you, greetings and replies to your own question. "
    "Also keep what people say to a voice assistant: a sum, a general-knowledge question, a word's meaning, "
    "thanks, good night, how they feel ('i'm cold', 'i'm bored'), and a short follow-up to your previous_reply "
    "when seconds_since_last_reply is under 60 ('and the kitchen?', 'another one', 'how long does that take?'). "
    "Speech recognition mishears words, so judge the likely meaning. "
    "A wake word is not required. "
    "Put how sure you are that the speech was meant for the assistant in addressed_to_assistant, "
    "and why in reason. "
    # Spaces and line breaks were a third of the verdict, written while the room waits.
    "Answer as one line of JSON with no spaces or line breaks. "
    "Choose only the capabilities needed to answer, using keyword hints as clues. "
)
# How many of a capability's own examples the prompt shows.
PROMPT_EXAMPLES = 2


def catalogue(config: RoutingConfig) -> str:
    """The capabilities and experts by name. The output schema alone is not enough: a model that
    is never told the names writes a word of its own, and the schema bends it into the nearest
    one ("turn on the kitchen lights" came out as home_status three times)."""
    names = "; ".join(f"{key} ({', '.join(item.examples[:PROMPT_EXAMPLES])})" if item.examples else key
                      for key, item in config.capabilities.items())
    experts = json.dumps({key: expert.description for key, expert in config.experts.items()})
    return f"Capabilities, each named at most once: {names}. Experts: {experts}"


# Asked beside the routing question when the microphone was still open after an answer. The
# long routing prompt could not tell a follow-up from talk in the room; this one kept 48 of 50
# follow-ups and let 1 of 64 remarks through, in a quarter of a second (22 Dec 2026).
OPEN_MICROPHONE = (
    "A voice assistant in a home has just answered somebody. Its microphone stays open for a few seconds, so it "
    "also hears people talking to each other, on the phone, or to themselves. You get the assistant's last answer "
    "and the next words the microphone heard. Decide who the words were said to.\n"
    "A = the assistant: a question about facts, weather, time or the answer it gave (even a short one like 'and "
    "tomorrow?'), a command for the house, a timer, a list or a reminder, or a correction of what it just did.\n"
    "B = a person, or nobody: remarks and reactions, stories, news from someone's life, half of a phone call or a "
    "meeting, questions about what a person did, wants, feels or has, where someone put something, and requests "
    "only a human can carry out.\n"
    "Reply with the single letter A or B."
)


# What gives way when the classifier needs the model: the turn's own prompt read-ahead. The
# turn sets it while it reads ahead, and the classifier calls it before it asks for a slot,
# so the verdict never queues behind a prompt that is only being warmed (turns 1436, 1545,
# 2169, 2170: the classifier gave up at 1.9 s right after the read-ahead hit its 1.5 s).
make_way: ContextVar[Callable[[], None] | None] = ContextVar("classifier_make_way", default=None)


# A verdict is kept for a minute: a television repeats its lines, and one transcript
# sometimes reaches the router twice.
VERDICT_TTL_SECONDS = 60.0
VERDICT_CACHE_SIZE = 512


class VerdictCache:
    """The verdicts already given, so a repeated line costs no model call."""

    def __init__(self, ttl: float = VERDICT_TTL_SECONDS, size: int = VERDICT_CACHE_SIZE) -> None:
        self.ttl = ttl
        self.size = size
        self.verdicts: dict[str, tuple[float, ModelRoute]] = {}

    def get(self, key: str) -> ModelRoute | None:
        item = self.verdicts.get(key)
        if item is None:
            return None
        if monotonic() - item[0] > self.ttl:
            del self.verdicts[key]
            return None
        return item[1]

    def put(self, key: str, verdict: ModelRoute) -> None:
        self.verdicts[key] = (monotonic(), verdict)
        while len(self.verdicts) > self.size:
            del self.verdicts[next(iter(self.verdicts))]


# Why the classifier reached its verdict, which the diagnostics then show.
ROUTE_REASONS = ("request", "greeting", "followup", "overheard_media", "overheard_people", "reaction", "fragment")
# The verdict is seven short fields, but the model pretty-prints it and a filled-in verdict
# runs 55-90 tokens. At 60 nearly every verdict was cut off mid-JSON (finish_reason=length)
# and the router treated the classifier as unavailable.
MAX_VERDICT_TOKENS = 160
# A room can only be named for a capability that changes a device somewhere.
DEVICE_CAPABILITIES = frozenset({"lights", "climate", "openings", "vacuum", "tv", "media", "frontdoor",
                                 "home_status"})


# A verdict usually takes 0.9 s. When it has not come by then, the fallback model is asked
# too and the first answer counts, instead of the room waiting 1.9 s for nothing.
HEDGE_SECONDS = 1.0


async def ask(client: httpx.AsyncClient, backend: Backend, payload: dict,
              seconds: float = CLASSIFIER_SECONDS) -> httpx.Response:
    headers = {"Authorization": f"Bearer {backend.api_key.get_secret_value()}"} if backend.api_key else {}
    response = await client.post(f"{endpoint_url(backend)}/chat/completions", headers=headers,
                                 json={**payload, "model": backend.model}, timeout=seconds)
    response.raise_for_status()
    return response


async def hedged(client: httpx.AsyncClient, active: Backend, payload: dict,
                 fallback: Backend | None) -> httpx.Response:
    """The first good answer: the routing model's, or the fallback's once that one is slow."""
    first = asyncio.create_task(ask(client, active, payload))
    tasks = {first}
    try:
        done, _ = await asyncio.wait(tasks, timeout=HEDGE_SECONDS)
        spare = (fallback is not None and endpoint_url(fallback) != endpoint_url(active)
                 and not rests(fallback) and endpoint_slots(fallback).free())
        if (done and first.exception() is None) or not spare or fallback is None:
            return await first
        tasks.add(asyncio.create_task(ask(client, fallback, payload)))
        pending = set(tasks)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception() is None:
                    return task.result()
        return await first
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def build_classifier(client: httpx.AsyncClient, backend: Backend | Callable[[], Backend],
                     config: RoutingConfig | None = None,
                     fallback: Callable[[], Backend | None] | None = None):
    config = config if config is not None else defaults(None)
    properties = {
        "expert": {"type": "string", "enum": sorted(config.experts)},
        "capabilities": {"type": "array", "maxItems": 4,
                         # Without a limit the model sometimes repeats one until it is cut off.
                         "items": {"type": "string", "enum": sorted(config.capabilities)}},
        "confidence": {"type": "number"},
        "ignore": {"type": "boolean"},
        "addressed_to_assistant": {"type": ["number", "null"]},
        "reason": {"type": ["string", "null"], "enum": [*ROUTE_REASONS, None]},
    }
    if DEVICE_CAPABILITIES & config.capabilities.keys():
        properties["room"] = {"type": ["string", "null"]}
    schema = {"type": "object", "additionalProperties": False, "properties": properties,
              "required": list(properties)}
    descriptions = catalogue(config)
    verdicts = VerdictCache()

    async def meant_for_us(text: str, context: ClassifierContext) -> float | None:
        """How likely the words at an open microphone were said to the assistant."""
        active = backend() if callable(backend) else backend
        spare = fallback() if fallback is not None else None
        if spare is not None and rests(active) and not rests(spare):
            active = spare
        headers = {"Authorization": f"Bearer {active.api_key.get_secret_value()}"} if active.api_key else {}
        slots = endpoint_slots(active)
        try:
            async with asyncio.timeout(CLASSIFIER_SECONDS), slots:
                response = await client.post(
                    f"{str(active.url).rstrip('/')}/chat/completions", headers=headers, timeout=CLASSIFIER_SECONDS,
                    json={"model": active.model, "temperature": 0, "max_tokens": 1, "logprobs": True,
                          "top_logprobs": 5, "chat_template_kwargs": {"enable_thinking": False},
                          "messages": [{"role": "system", "content": OPEN_MICROPHONE}, {"role": "user", "content": (
                              f"Assistant's answer: {context.previous_reply or ''}\nHeard next: {text}")}]})
            response.raise_for_status()
            found = response.json()["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
            return min(1.0, sum(exp(item["logprob"]) for item in found if item["token"].strip() == "A"))
        except (TimeoutError, httpx.HTTPError, KeyError, ValueError, IndexError, TypeError) as error:
            logger.warning("Open microphone check unavailable: %s.", type(error).__name__)
            return None

    async def classify_open(text: str, hints: set[str], context: ClassifierContext) -> ModelRoute | None:
        """The topic from the routing question, and who was spoken to from the other one."""
        if not context.unprompted:
            return await classify(text, hints, context)
        topic = asyncio.create_task(classify(text, hints, context))
        try:
            ours = await meant_for_us(text, context)
            if ours is None:
                return None
            if ours < .5:
                return ModelRoute(expert=next(iter(config.experts)), capabilities=[], confidence=1, ignore=True,
                                  addressed_to_assistant=ours, reason="overheard_people")
            if (verdict := await topic) is None:
                # Meant for us with no topic to go by: whoever answered last carries on.
                expert = next((name for name in (context.previous_expert, "generalist") if name in config.experts), None)
                if expert is None:
                    return None
                return ModelRoute(expert=expert, capabilities=[], confidence=.8,
                                  addressed_to_assistant=ours, reason="followup")
            return verdict.model_copy(update={
                "ignore": False, "addressed_to_assistant": ours, "reason": "followup",
                "confidence": max(verdict.confidence, .8)})
        finally:
            if not topic.done():
                topic.cancel()
                await asyncio.gather(topic, return_exceptions=True)

    async def classify(text: str, hints: set[str], context: ClassifierContext) -> ModelRoute | None:
        if context.cache_key is not None and (cached := verdicts.get(context.cache_key)) is not None:
            # Somebody saying the same words again was not heard the first time: an ignore is
            # asked again rather than replayed (turn 1433, nine seconds after turn 1432).
            if not (cached.ignore and context.repeated):
                return cached
        active = backend() if callable(backend) else backend
        payload = {
            "model": active.model, "temperature": 0, "max_tokens": MAX_VERDICT_TOKENS,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "biflok_route", "schema": schema, "strict": True,
            }},
            "messages": [
                {"role": "system", "content": ROUTING_INSTRUCTIONS + descriptions},
                {"role": "user", "content": json.dumps({
                    "utterance": text, "keyword_hints": sorted(hints),
                    "previous_expert": context.previous_expert, "area": context.area,
                    "media_active": context.media_active, "media_title": context.media_title,
                    "speaker_status": context.speaker_status,
                    "seconds_since_last_reply": context.seconds_since_last_reply,
                    "previous_reply": context.previous_reply, "addressed_to_wake_word": context.addressed,
                    "typed": not context.voice,
                })},
            ],
        }
        # Routing is on the speech path. A reasoning model would spend the whole
        # token budget thinking, stop with finish_reason=length and return no JSON,
        # so the classifier always disables thinking whatever the backend default.
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        finish = None
        if (step_aside := make_way.get()) is not None:
            step_aside()
        slots = endpoint_slots(active)
        try:
            # The wait for a slot has its own short limit, so the verdict keeps its whole time.
            async with asyncio.timeout(CLASSIFIER_SLOT_SECONDS):
                await slots.acquire()
        except TimeoutError:
            logger.warning("Routing classifier unavailable: no model slot free within %.1f s.",
                           CLASSIFIER_SLOT_SECONDS)
            return None
        spare = fallback() if fallback is not None else None
        alone = spare is not None and rests(active) and not rests(spare)
        try:
            try:
                async with asyncio.timeout(SPARE_SECONDS if alone else CLASSIFIER_SECONDS):
                    if alone and spare is not None:
                        response = await ask(client, spare, payload, SPARE_SECONDS)
                    else:
                        response = await hedged(client, active, payload, spare)
            finally:
                slots.release()
            response.raise_for_status()
            choice = response.json()["choices"][0]
            finish = choice.get("finish_reason")
            result = ModelRoute.model_validate_json(choice["message"]["content"])
            if result.expert in config.experts and set(result.capabilities) <= config.capabilities.keys():
                if context.cache_key is not None:
                    verdicts.put(context.cache_key, result)
                return result
            logger.warning("Routing classifier proposed an unknown expert or capability.")
            return None
        except (TimeoutError, httpx.HTTPError, ValidationError, KeyError, ValueError, IndexError, TypeError) as error:
            logger.warning("Routing classifier unavailable: %s (finish_reason=%s).", type(error).__name__, finish)
            return None

    return classify_open
