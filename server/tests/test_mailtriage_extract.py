"""Text extraction from a raw message (MT-06 of the mail-bee plan, 03 §3.3).

No network and no mailbox: every message here is a synthetic ``.eml`` fixture in
``tests/fixtures/mailtriage``. The tests pin the n8n behaviour the plan carries over — the
plain part wins, HTML becomes words with link hosts kept, entities decoded, mojibake repaired
only when the round-trip is clean, block tags as newlines, whitespace collapsed — and the
bounds the item row relies on (``body_source``, ``link_hosts`` ≤ 20, the ``max_chars`` clip).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from biflok import mail
from biflok.mailtriage.extract import BodyParser, extract, host_of, repair_mojibake
from biflok.mailtriage.models import EXCERPT_CHARS, ExtractedMail

FIXTURES = Path(__file__).parent / "fixtures" / "mailtriage"


def load(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def read(name: str, max_chars: int = 30_000) -> ExtractedMail:
    return extract(load(name), max_chars)


def lines(text: str) -> list[str]:
    return text.split("\n")


# --- OTP mail -------------------------------------------------------------------------------


def test_otp_code_sits_on_its_own_line():
    found = read("otp_html_only.eml")
    assert found.body_source == "text_html"
    assert "481925" in lines(found.text)


def test_html_mail_keeps_its_link_host_after_the_link_text():
    found = read("otp_html_only.eml")
    assert "our help page [link: acme.example]" in found.text
    assert found.link_hosts == ["acme.example"]


def test_script_style_and_head_never_reach_the_text():
    text = read("otp_html_only.eml").text
    assert "track(" not in text
    assert "font-weight" not in text
    assert "Login code" not in text  # the <title>, inside <head>


def test_headers_are_read_and_decoded():
    found = read("otp_html_only.eml")
    assert found.from_addr == "security@acme.example"
    assert found.from_name == "Acme Security"
    assert found.to == "owner@example.com"
    assert found.subject == "Your login code"
    assert found.reply_to is None
    assert found.message_id == "<otp-0001@acme.example>"
    assert found.has_attachments is False
    assert found.date is not None and found.date.year == 2025


def test_quoted_printable_html_is_decoded():
    found = read("otp_html_only.eml")
    assert "=" not in found.text.replace("[link", "").replace("]", "")
    assert "It expires in ten minutes." in found.text


# --- Multipart alternative, plain part wins -------------------------------------------------


def test_plain_part_wins_over_html_and_reply_to_is_kept():
    found = read("multipart_alt.eml")
    assert found.body_source == "text_plain"
    assert "A transfer of 250,00 EUR needs your approval." in found.text
    assert "<p>" not in found.text
    assert found.reply_to == "support@bank.example"


def test_html_of_alternative_still_supplies_link_hosts():
    found = read("multipart_alt.eml")
    assert "bank.example" in found.link_hosts
    assert found.link_hosts.count("bank.example") == 1


def test_plain_part_entities_are_decoded_and_html_hosts_listed_in_order():
    found = read("newsletter.eml")
    assert found.body_source == "text_plain"
    assert "Gadget Digest & friends" in found.text  # entity decoded, plain part wins
    assert found.link_hosts == ["offers.shop.example", "shop.example", "track.example"]


# --- Plain personal mail --------------------------------------------------------------------


def test_personal_plain_text_is_untouched_apart_from_whitespace():
    found = read("personal_plain.eml")
    assert found.body_source == "text_plain"
    assert found.from_addr == "alice@friends.example"
    assert found.from_name == "Alice Example"
    assert found.text == (
        "Hi,\n\nAre you free for lunch on Saturday? I was thinking\n"
        "the place near the park, around noon.\n\n"
        "Let me know.\n\nAlice"
    )
    assert found.link_hosts == []


# --- Mojibake -------------------------------------------------------------------------------


def test_mojibake_from_a_latin1_charset_is_repaired():
    found = read("mojibake.eml")
    assert "\u00c3\u00a6" not in found.text
    assert "\u00c3\u0086ble og \u00c3\u00a6rlig." not in found.text
    assert "\u00c6ble og \u00e6rlig." in found.text


def test_repair_round_trips_and_leaves_clean_text_alone():
    assert repair_mojibake("\u00c3\u00a6") == "\u00e6"
    assert repair_mojibake("\u00c3\u0086ble og \u00c3\u00a6rlig.") == "\u00c6ble og \u00e6rlig."
    clean = "Plain ASCII and clean æ ø å — fine."
    assert repair_mojibake(clean) == clean
    assert repair_mojibake("") == ""


def test_clean_text_in_a_message_is_not_repaired():
    found = read("personal_plain.eml")
    # Alice's mail is plain ASCII; nothing was re-encoded under it.
    assert "Alice" in found.text
    assert repair_mojibake(found.text) == found.text


# --- Image-only mail ------------------------------------------------------------------------


def test_image_only_mail_has_no_body_source_and_empty_text():
    found = read("image_only.eml")
    assert found.body_source == "none"
    assert found.text == ""
    assert found.has_attachments is True
    assert found.link_hosts == []


def test_image_only_mail_still_carries_its_html_for_images():
    found = read("image_only.eml")
    assert found.html is not None
    assert 'src="https://cdn.shop.example/poster.png"' in found.html


# --- Clip and bounds ------------------------------------------------------------------------


@pytest.mark.parametrize("limit", [0, 10, 60, 4_000, EXCERPT_CHARS])
def test_text_is_clipped_to_max_chars(limit):
    found = read("newsletter.eml", max_chars=limit)
    assert len(found.text) <= limit


def test_clip_keeps_exactly_max_chars_from_the_start():
    whole = read("newsletter.eml", max_chars=30_000).text
    found = read("newsletter.eml", max_chars=20)
    assert found.text == whole[:20]
    assert len(whole) > 20  # the fixture is longer than the clipped tail checked


def test_link_hosts_are_capped_at_twenty():
    links = "".join(f'<a href="https://h{i}.example/x">link {i}</a> ' for i in range(30))
    raw = (
        b"From: a@b.example\r\nSubject: many\nMIME-Version: 1.0\r\n"
        b'Content-Type: text/html; charset="utf-8"\r\n\r\n'
        + links.encode("utf-8")
    )
    found = extract(raw, 30_000)
    assert len(found.link_hosts) == 20
    assert found.link_hosts[0] == "h0.example"
    assert "h20.example" not in found.link_hosts


def test_an_empty_message_extracts_to_empty_text():
    found = extract(b"", 100)
    assert isinstance(found, ExtractedMail)
    assert found.text == ""
    assert found.body_source == "none"
    assert found.subject == ""


def test_max_chars_must_be_a_non_negative_whole_number():
    with pytest.raises(ValueError):
        extract(b"", -1)
    with pytest.raises(ValueError):
        extract(b"", True)  # type: ignore[arg-type]


# --- HTML behaviour in isolation ------------------------------------------------------------


def test_block_tags_become_newlines():
    found = extract(
        b'Content-Type: text/html; charset="utf-8"\r\n\r\n<p>one</p><div>two</div><li>three</li>',
        1_000,
    )
    assert found.text == "one\n\ntwo\n\nthree"


def test_entities_are_decoded():
    found = extract(
        b'Content-Type: text/html; charset="utf-8"\r\n\r\n<p>a &amp; b &lt;c&gt; &euro;5</p>',
        1_000,
    )
    assert found.text == "a & b <c> €5"


def test_host_of_accepts_only_http_s_and_lowercases():
    assert host_of("https://Example.COM/path?q=1") == "example.com"
    assert host_of("HTTP://example.com") == "example.com"
    assert host_of("mailto:x@example.com") == ""
    assert host_of("/relative/path") == ""
    assert host_of(None) == ""


def test_body_parser_skips_scripts_and_tracks_hosts():
    page = BodyParser()
    page.feed('<a href="https://a.example/1">go</a><script>x()</script><a href="https://b.example">b</a>')
    page.close()
    assert "x()" not in "".join(page.parts)
    assert "go [link: a.example]" in "".join(page.parts)
    assert page.hosts == ["a.example", "b.example"]


def test_extraction_reuses_the_mail_helpers():
    # The module builds on mail.py rather than a second HTML cleaner.
    assert mail.cleaned(" a \n\n\n b ") == "a\n\nb"


# --- Recipients -----------------------------------------------------------------------------


def test_to_and_cc_are_listed_and_counted_once():
    raw = (
        b"From: Exodus Team <jobs@shophire.example>\r\n"
        b"To: Backup Center <Backup@Exodus.example>, a@one.example, b@two.example\r\n"
        b"Cc: c@three.example, backup@exodus.example\r\n"
        b"Subject: Verify\r\n\r\nVerify your wallet.\r\n"
    )
    found = extract(raw, 1_000)
    assert found.to == "backup@exodus.example"
    assert found.recipients == [
        "backup@exodus.example", "a@one.example", "b@two.example", "c@three.example",
    ]
    assert found.recipient_count == 4


def test_recipients_keep_fifty_but_count_all():
    many = ", ".join(f"user{n}@blast.example" for n in range(120))
    raw = f"From: x@y.example\r\nTo: {many}\r\nSubject: s\r\n\r\nb\r\n".encode()
    found = extract(raw, 1_000)
    assert len(found.recipients) == 50
    assert found.recipient_count == 120
    assert found.to == "user0@blast.example"


def test_a_message_without_recipients_counts_zero():
    found = extract(b"From: x@y.example\r\nSubject: s\r\n\r\nb\r\n", 1_000)
    assert found.recipients == [] and found.recipient_count == 0 and found.to is None
