"""How one transcript row becomes the messages a chat thread shows."""

from datetime import UTC, datetime

from biflok import chat_history

AT = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)


def row(**changes):
    return {"id": 7, "created_at": AT, "channel": "voice", "kind": "exchange",
            "user_text": "Turn on the lamp", "reply_text": "Done.", **changes}


def test_an_exchange_is_the_question_then_the_answer():
    assert chat_history._messages(row()) == [
        {"turn": 7, "at": AT.isoformat(), "channel": "voice", "id": "7:user", "role": "user",
         "content": "Turn on the lamp"},
        {"turn": 7, "at": AT.isoformat(), "channel": "voice", "id": "7:assistant", "role": "assistant",
         "content": "Done."},
    ]


def test_a_message_we_sent_on_our_own_is_the_answer_only():
    messages = chat_history._messages(row(kind="outbound", channel="outbound", user_text=None))
    assert [m["role"] for m in messages] == ["assistant"]


def test_a_silent_turn_keeps_only_what_was_said():
    assert [m["role"] for m in chat_history._messages(row(reply_text=None))] == ["user"]


def test_a_person_key_cannot_widen_the_thread_pattern():
    assert chat_history._like("a_b%c\\") == "a\\_b\\%c\\\\"
