"""Pictures in a turn: a photo sent over Matrix or the console, or a camera snapshot.

A message carries its pictures beside its text, under :data:`KEY`, as ``data:`` URLs, so
everything that reads a message's ``content`` as text keeps working. Only the request to
the model turns them into OpenAI content parts (:func:`wire`), and a stored trace keeps a
short note in their place (:func:`stored`), never the bytes.
"""

import base64
import binascii
import re
from contextvars import ContextVar

KEY = "images"
# Enough for a photo and a couple of camera frames, small enough for one model request.
MAX_IMAGES = 4
MAX_BYTES = 5 * 1024 * 1024
TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
DATA_URL = re.compile(r"^data:(image/(?:jpeg|png|webp|gif));base64,([A-Za-z0-9+/=\s]+)$")

# Pictures a tool produced during the current batch of tool calls. A camera snapshot is
# read by a tool, but a model reads pictures only in a user message, so the pipeline moves
# them there once the batch's tool results are in (see ``pipeline.execute``).
captured: ContextVar[list[str] | None] = ContextVar("captured_images", default=None)


def data_url(content: bytes, mime: str) -> str:
    """A ``data:`` URL for one picture, refused when it is not a picture or too large."""
    mime = mime.split(";")[0].strip().casefold()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in TYPES:
        raise ValueError(f"Not a supported picture: {mime or 'unknown type'}")
    if not content or len(content) > MAX_BYTES:
        raise ValueError("The picture is empty or too large")
    return f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"


def checked(url: str) -> str:
    """A ``data:`` URL sent by a caller, decoded once to prove it is a bounded picture."""
    match = DATA_URL.match(url.strip())
    if match is None:
        raise ValueError("A picture must be a base64 data: URL of a JPEG, PNG, WebP or GIF")
    try:
        content = base64.b64decode(re.sub(r"\s", "", match[2]), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The picture is not valid base64") from None
    return data_url(content, match[1])


def attach(url: str) -> bool:
    """Hand a tool's picture to the model; False when no turn is collecting pictures."""
    pending = captured.get()
    if pending is None or len(pending) >= MAX_IMAGES:
        return False
    pending.append(url)
    return True


def wire(messages: list[dict]) -> list[dict]:
    """The messages as the model reads them, with each message's pictures as content parts."""
    if not any(message.get(KEY) for message in messages):
        return messages
    wired = []
    for message in messages:
        pictures = message.get(KEY)
        if not pictures:
            wired.append({key: value for key, value in message.items() if key != KEY})
            continue
        parts: list[dict] = [{"type": "text", "text": str(message.get("content") or "")}]
        parts.extend({"type": "image_url", "image_url": {"url": url}} for url in pictures[:MAX_IMAGES])
        wired.append({**{key: value for key, value in message.items() if key != KEY}, "content": parts})
    return wired


def stored(messages: list[dict] | None) -> list[dict] | None:
    """The messages as a trace keeps them: each picture becomes its type and size."""
    if not messages or not any(isinstance(message, dict) and message.get(KEY) for message in messages):
        return messages
    return [{**message, KEY: [note(url) for url in message[KEY]]} if isinstance(message, dict) and message.get(KEY)
            else message for message in messages]


def note(url: str) -> str:
    match = DATA_URL.match(url)
    if match is None:
        return "[picture]"
    return f"[{match[1]}, {len(match[2]) * 3 // 4 // 1024} kB]"
