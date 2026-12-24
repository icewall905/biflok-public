"""Home Assistant conversation entity with native intent preference and streaming."""

from collections import OrderedDict
from contextlib import aclosing
from time import perf_counter
from typing import Literal
from uuid import uuid4

from homeassistant.components import conversation
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BiflokEntry
from .bridge import entity_area
from .client import BiflokError
from .const import CONF_BRIDGE_ENTITIES, CONF_PREFER_LOCAL
from .sound_effect import clip_url, play_clip


def speaker_context(hass) -> dict[str, str] | None:
    """Get this pipeline run's result, never the last speaker from another run."""
    try:
        from custom_components.speaker_id.api import get_speaker
    except ImportError:
        return None
    speaker = get_speaker(hass)
    if speaker is None:
        return None
    if not speaker.speaker:
        candidate = getattr(speaker, "probable", None)
        if isinstance(candidate, str) and candidate.strip():
            return {"status": "probable", "id": candidate.strip()[:64]}
        return {"status": "probable" if candidate else "unknown"}

    context = {"status": "recognized", "id": speaker.speaker[:64]}
    for key, limit in (("name", 128), ("person", 128), ("user_id", 128)):
        value = getattr(speaker, key, None)
        if isinstance(value, str) and value.strip():
            context[key] = value.strip()[:limit]
    return context


async def async_setup_entry(
    hass: HomeAssistant, entry: BiflokEntry, async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([BiflokConversation(entry)])


def history(chat_log: conversation.ChatLog, agent_id: str, *, start: int = 0) -> list[dict[str, str]]:
    messages = chat_log.content[max(start, len(chat_log.content) - 17):-1]
    pairs = [
        [{"role": "user", "content": previous.content[-2048:]},
         {"role": "assistant", "content": reply.content[:2048]}]
        for previous, reply in zip(messages, messages[1:])
        if previous.role == "user" and previous.content
        and reply.role == "assistant" and reply.agent_id == agent_id and reply.content
    ]
    return [message for pair in pairs[-4:] for message in pair]


class BiflokConversation(conversation.ConversationEntity):
    _attr_supports_streaming = True

    def __init__(self, entry: BiflokEntry) -> None:
        self.entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_name = entry.title
        self._speaker_history: OrderedDict[str, tuple[tuple[str | None, str | None], int]] = OrderedDict()

    @property
    def supported_languages(self) -> Literal["*"]:
        return "*"

    async def _async_handle_message(
        self, user_input: conversation.ConversationInput, chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        language = user_input.language or self.hass.config.language
        if self.entry.options.get(CONF_PREFER_LOCAL, True):
            local = await conversation.async_handle_sentence_triggers(self.hass, user_input, chat_log)
            if local is not None:
                response = intent.IntentResponse(language)
                response.async_set_speech(local)
            else:
                response = await conversation.async_handle_intents(self.hass, user_input, chat_log)
            if response is not None:
                chat_log.async_add_assistant_content_without_tools(conversation.AssistantContent(
                    agent_id=conversation.HOME_ASSISTANT_AGENT,
                    content=response.speech.get("plain", {}).get("speech", ""),
                ))
                return conversation.ConversationResult(response=response, conversation_id=chat_log.conversation_id)

        speaker = speaker_context(self.hass)
        user_id = user_input.context.user_id
        prior = self._speaker_history.pop(chat_log.conversation_id, None)
        speaker_id = speaker.get("id") if speaker else None
        identity = (speaker_id, user_id)
        if speaker is not None and speaker_id is None:
            start = len(chat_log.content) - 1
        elif prior is not None:
            start = prior[1] if prior[0] == identity else len(chat_log.content) - 1
        else:
            start = len(chat_log.content) - 1 if speaker_id or user_input.satellite_id else 0
        self._speaker_history[chat_log.conversation_id] = (identity, start)
        if len(self._speaker_history) > 128:
            self._speaker_history.popitem(last=False)

        payload = {
            "text": user_input.text, "turn_id": str(uuid4()), "conversation_id": chat_log.conversation_id,
            "language": language, "agent_id": self.entity_id, "assistant_id": self.entry.runtime_data.assistant_id,
            "device_id": user_input.device_id, "satellite_id": user_input.satellite_id,
            "area_id": entity_area(self.hass, user_input.satellite_id, user_input.device_id),
            "user_id": user_id, "history": history(chat_log, self.entity_id, start=start),
        }
        # A filtered history pair may hide a newer reply from another agent.
        if len(chat_log.content) - 2 >= start:
            previous = chat_log.content[-2]
            if previous.role == "assistant" and previous.agent_id == self.entity_id and previous.content:
                payload["previous_assistant_reply"] = previous.content[-2048:]
        if user_input.satellite_id and self.hass.services.has_service("assist_satellite", "announce"):
            payload["accepts_sound_effects"] = True
        if speaker is not None:
            payload["speaker"] = speaker
        if self.entry.options.get(CONF_BRIDGE_ENTITIES):
            payload["bridge_id"] = self.entry.entry_id
        parts: list[str] = []
        final: dict = {}

        async def deltas():
            try:
                async with aclosing(self.entry.runtime_data.client.events(payload)) as events:
                    async for kind, data in events:
                        if kind == "error":
                            raise BiflokError("The Biflok model could not finish the reply")
                        if kind == "done":
                            if data.get("turn_id") != payload["turn_id"]:
                                raise BiflokError("Invalid Biflok reply")
                            final.update(data)
                            if data.get("silent") is True and not parts:
                                yield {"role": "assistant", "content": ""}
                            break
                        if kind == "delta" and isinstance(part := data.get("text"), str) and part:
                            if not parts:
                                yield {"role": "assistant"}
                            parts.append(part)
                            yield {"content": part}
                if not final or (not parts and final.get("silent") is not True):
                    raise BiflokError("Biflok returned no reply")
            except BiflokError:
                if not user_input.satellite_id:
                    raise
                final.clear()
                speech = (
                    "Jeg kunne ikke svare færdigt."
                    if language.split("-", 1)[0].lower() == "da"
                    else "I couldn't finish answering."
                )
                if parts:
                    speech = " " + speech
                else:
                    yield {"role": "assistant"}
                parts.append(speech)
                yield {"content": speech}

        started = perf_counter()
        response = intent.IntentResponse(language)
        try:
            async with aclosing(deltas()) as stream:
                async for _ in chat_log.async_add_delta_content_stream(self.entity_id, stream):
                    pass
            response.async_set_speech("" if final.get("silent") is True else "".join(parts))
            satellite = user_input.satellite_id
            if (payload.get("accepts_sound_effects") and satellite and
                    (url := clip_url(self.entry.runtime_data.client.url, final.get("sound_effect"), satellite))):
                intro = final.get("sound_effect_intro")
                self.hass.async_create_task(
                    play_clip(self.hass, satellite, url, intro if isinstance(intro, str) else None),
                    "Biflok animal sound",
                )
        except BiflokError as error:
            response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, str(error))
        finally:
            self.entry.runtime_data.record_turn(self.hass, self.entry.entry_id, started)
        return conversation.ConversationResult(
            response=response, conversation_id=chat_log.conversation_id,
            continue_conversation=response.error_code is None and final.get("continue_conversation") is True,
        )
