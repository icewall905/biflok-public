"""The pure half of the image sanitizer: each 06 §6.3 rule has its own case.

MT-07. Every HTML string and URL here is made up — no network, no mailbox and no picture — so
the module can be tested alone. One test per skip reason (``not_http``, ``cid``, ``tracker_host``,
``tracker_path``, ``recipient``, ``encoded_id``, ``uuid``, ``hidden``, ``tiny``, ``too_many``),
plus the cases the ticket names: query, fragment and userinfo are dropped, a hex content hash
in a file name and a readable file name are kept, and the declared areas rank, dedupe and cap
the list.
"""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
from urllib.parse import quote

import httpx
import pytest

from biflok.mailtriage.images import (
    _MAX_SIGNATURE,
    FETCH_MAX_IMAGES,
    FETCH_TIMEOUT_S,
    MAX_BYTES,
    MAX_IMAGES,
    MIN_BYTES,
    MIN_SIDE_PX,
    PX_LIMIT,
    USER_AGENT,
    Candidate,
    Candidates,
    ImagePart,
    SkipReason,
    _Images,
    _picture_prefix,
    _strip_css_comments,
    candidates,
    fetch_images,
    is_beacon,
    pixel_size,
    public_address,
    sanitize,
)

RECIPIENT = "Jane.Doe@example.org"
TRACKING_URL = "https://img.example.com/news/logo.png?open=jane&utm=1"
HIDDEN = (
    '<div style="display: none"><img src="https://img.example.com/a.png" alt="x"></div>'
)
PIXEL = '<img src="https://img.example.com/p.gif" width="1" height="1">'


def _accepted(url: str, recipient: str | None = RECIPIENT) -> tuple[str, str]:
    result = sanitize(url, recipient)
    assert isinstance(result, tuple), result
    return result


def _skipped(url: str, recipient: str | None = RECIPIENT) -> str:
    result = sanitize(url, recipient)
    assert isinstance(result, str), result
    return result


def _only(html: str, recipient: str | None = RECIPIENT) -> Candidates:
    return candidates(html, recipient)


def _declared(url: str, width: int, height: int | None = None, alt: str = "") -> str:
    """An ``<img>`` byte string large enough not to be an icon, with a declared area."""
    size = f'width="{width}"' + (f' height="{height}"' if height is not None else "")
    return f'<img src="{url}" {size} alt="{alt}">'


def test_not_http():
    assert _skipped("ftp://img.example.com/a.png") == "not_http"
    assert _skipped("//img.example.com/a.png") == "not_http"
    assert _skipped("javascript:alert(1)") == "not_http"
    assert _skipped("https:///a.png") == "not_http"
    # An empty source is not a URL at all.
    assert _skipped("   ") == "invalid"
    # A malformed bracket or port from untrusted HTML is refused, never raised.
    assert _skipped("http://[::1/a.png") == "invalid"
    assert _skipped("https://img.example.com:notaport/a.png") == "invalid"


def test_cid():
    assert _skipped("cid:logo@example") == "cid"
    assert _skipped("CID:inline-0001") == "cid"
    # A data: URL is a picture already embedded in the message, never fetched.
    assert _skipped("data:image/png;base64,AAAA") == "cid"


def test_userinfo_is_stripped():
    # 06 §6.3 drops userinfo rather than skipping the picture.
    assert _accepted("https://jane:secret@img.example.com/a.png")[0] == (
        "https://img.example.com/a.png"
    )
    assert _accepted("https://jane@img.example.com/a.png") == (
        "https://img.example.com/a.png",
        "img.example.com",
    )


def test_tracker_host():
    assert _skipped("https://open.list-manage.com/track/open.php") == "tracker_host"
    assert _skipped("https://U1234.ct.sendgrid.net/wf/open") == "tracker_host"
    assert _skipped("https://beacon.email-open.example/a.gif") == "tracker_host"
    assert _skipped("https://email-open.example/a.gif") == "tracker_host"
    # A trailing dot is the same FQDN.
    assert _skipped("https://open.list-manage.com./logo.png") == "tracker_host"
    assert _skipped("https://open.list-manage.com.:443/logo.png") == "tracker_host"


def test_tracker_path():
    # A tracker path is refused even on a made-up host; tracking hosts never reach it.
    assert _skipped("https://img.example.com/track/open.gif") == "tracker_path"
    assert _skipped("https://img.example.com/wf/pixel.png") == "tracker_path"
    assert _skipped("https://img.example.com/beacon.gif") == "tracker_path"


def test_recipient_forms():
    plain = "https://img.example.com/img/jane.doe@example.org/logo.png"
    encoded = f"https://img.example.com/img/{quote(RECIPIENT, safe='')}/logo.png"
    standard = base64.b64encode(RECIPIENT.encode()).decode()
    urlsafe = base64.urlsafe_b64encode(RECIPIENT.encode()).decode().rstrip("=")
    assert _skipped(plain) == "recipient"
    assert _skipped(encoded) == "recipient"
    # A base64 address segment is refused as the recipient or as an encoded id, never fetched.
    assert _skipped(f"https://img.example.com/{standard}/x.png") in (
        "recipient",
        "encoded_id",
    )
    assert _skipped(f"https://img.example.com/{urlsafe}/x.png") in (
        "recipient",
        "encoded_id",
    )
    assert _skipped("https://img.example.com/u/jane.doe/banner.png") == "recipient"
    # Base64 is case-sensitive: encode the address as written, even a short mixed-case one.
    short = base64.b64encode(b"Jane@x.io").decode().rstrip("=")
    assert _skipped(f"https://img.example.com/{short}/banner.png", "Jane@x.io") == (
        "recipient"
    )
    # A 4-character local part encodes to six characters and is still an identifier.
    assert _skipped("https://img.example.com/amFuZQ/x.png", "jane@example.org") == (
        "recipient"
    )
    assert _skipped(
        "https://img.example.com/amFuZS5kb2U/x.png", "Jane.Doe@example.org"
    ) == ("recipient")
    # The local part base64 is case-sensitive: the address as written encodes Jane to SmFuZQ
    # and Jane.Doe to SmFuZS5Eb2U — both must be refused, as must the URL-safe alphabet.
    assert _skipped("https://img.example.com/SmFuZS5Eb2U/x.png") == "recipient"
    urlsafe = base64.urlsafe_b64encode(b"Jane.Doe?+").decode().rstrip("=")
    assert _skipped(f"https://img.example.com/{urlsafe}/x.png") == "recipient"
    assert _skipped(
        "https://img.example.com/amFuZS5kb2U/x.png", "jane.doe@example.org"
    ) == ("recipient")
    # No recipient at all: the same URL passes.
    assert _accepted("https://img.example.com/img/janedoe/logo.png", None)[0].endswith(
        "/logo.png"
    )


def test_jwt_and_base64_segments():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJqYW5lIn0.c2lnbmF0dXJl"
    mixed = base64.b64encode(b"order-7f3a9b1c2d4e5f60a1b2c3").decode().rstrip("=")
    assert _skipped(f"https://img.example.com/{jwt}/a.png") == "encoded_id"
    assert _skipped(f"https://img.example.com/{mixed}/a.png") == "encoded_id"


def test_two_uuids():
    one = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
    two = "0f8fad5b-d9cb-469f-a165-70867728950e"
    assert _skipped(f"https://img.example.com/{one}/{two}/logo.png") == "uuid"
    # One UUID may be upstream's own file name; a single UUID with a readable stem is kept.
    assert _accepted(f"https://img.example.com/{one}/logo.png")[0].endswith("/logo.png")
    assert _accepted(f"https://img.example.com/{two}/logo.png")[0].endswith("/logo.png")


def test_sanitize_hidden_argument():
    # The parser tracks hidden state; the direct argument is 06 §6.3's display:none rule too.
    assert sanitize("https://img.example.com/a.png", None, hidden=True) == "hidden"
    assert "userinfo" not in SkipReason.__args__


def test_hidden():
    hidden = candidates(HIDDEN, RECIPIENT)
    assert hidden == []
    assert hidden.skipped.get("hidden") == 1
    # A display:none on the picture itself hides it too.
    on_img = candidates(
        '<img src="https://img.example.com/a.png" style="display: none" width="300">',
        RECIPIENT,
    )
    assert on_img == [] and on_img.skipped.get("hidden") == 1
    # display:none on the element carrying background= hides that picture too.
    on_bg = candidates(
        '<table background="https://img.example.com/bg.jpg" style="display:none"></table>',
        RECIPIENT,
    )
    assert on_bg == [] and on_bg.skipped.get("hidden") == 1
    # A display:none CSS rule hides every url() in it; another rule's picture is kept.
    from_css = candidates(
        "<style>.pixel { display: none; background: url(https://img.example.com/t.png) }"
        ".banner { background: url(https://img.example.com/b.png) }</style>",
        RECIPIENT,
    )
    assert [candidate.url for candidate in from_css] == [
        "https://img.example.com/b.png"
    ]
    assert from_css.skipped.get("hidden") == 1


def test_css_comments():
    # A comment can name a URL it does not use: it is not an image.
    commented = candidates(
        "<style>.a { /* background: url(https://img.example.com/commented.png) */ }"
        "</style>",
        RECIPIENT,
    )
    assert commented == [] and commented.skipped == {}
    # A comment splitting `display:none` still hides the picture: removing it joins the value.
    split = candidates(
        '<table background="https://img.example.com/bg.jpg" '
        'style="display:/**/none"></table>',
        RECIPIENT,
    )
    assert split == [] and split.skipped.get("hidden") == 1
    # A style with no comment at all is read as before.
    plain = candidates(
        '<table background="https://img.example.com/bg.jpg" style="float:left"></table>',
        RECIPIENT,
    )
    assert [candidate.url for candidate in plain] == ["https://img.example.com/bg.jpg"]
    # A comment cannot hide the display:none in a rule either: the url() beside it stays hidden.
    rule = candidates(
        "<style>.p{display:/*no*/none;background:url(https://img.example.com/h.png)}</style>",
        RECIPIENT,
    )
    assert rule == [] and rule.skipped.get("hidden") == 1
    # HTMLParser delivers <style> text in data chunks, and a comment can span them: the comment
    # state has to survive across feed() calls, so the opener, the body and the closer are fed
    # in three pieces here. The commented url() must not appear and must not hide a real one.
    parser = _Images()
    parser.feed("<style>.a{/* url(https://img.example.com/x.png) ")
    parser.feed(
        "still a comment */ background: url(https://img.example.com/real.png) }"
    )
    parser.feed("</style>")
    parser.close()
    assert [url for _size, _order, url, _alt, _hidden in parser.found] == [
        "https://img.example.com/real.png"
    ]
    # A comment spanning chunks cannot hide the display:none either: the rule still hides.
    hiding = _Images()
    hiding.feed("<style>.b{display:/* hidden")
    hiding.feed(" in two pieces */none;")
    hiding.feed("background:url(https://img.example.com/b.png)}</style>")
    hiding.close()
    assert [hidden for _size, _order, _url, _alt, hidden in hiding.found] == [True]
    assert (
        _strip_css_comments("a { /* x */ background: url(y) }")
        == "a {  background: url(y) }"
    )


def test_hidden_scoped_to_attributes_not_text():
    # data-background=, comments, scripts and a script's style text are not sources.
    html = (
        '<div data-background="https://img.example.com/data-bg.jpg" '
        'data-style="url(https://img.example.com/data-style.png)"></div>'
        "<!-- <img src='https://img.example.com/comment.png'> -->"
        "<script>var s = 'url(https://img.example.com/script.png)';</script>"
        "<style>/* url(https://img.example.com/commented.png) */</style>"
        '<img src="https://img.example.com/real.png" width="300">'
    )
    found = candidates(html, RECIPIENT)
    assert [candidate.url for candidate in found] == [
        "https://img.example.com/real.png"
    ]
    assert found.skipped == {}


def test_tiny():
    # 06 §6.3: skip a declared side of 3 px or less, and a picture whose width and height are
    # both under 80 px.
    for declared in (
        'width="1" height="1"',
        'width="600" height="1"',
        'width="600" height="3"',
        'width="79" height="79"',
        'width="3"',
    ):
        tiny = candidates(
            f'<img src="https://img.example.com/p.gif" {declared}>', RECIPIENT
        )
        assert tiny == [], declared
        assert tiny.skipped.get("tiny") == 1, declared
    # A side of 4 px against a declared 600 px is not a beacon under the literal rule.
    kept = _only('<img src="https://img.example.com/a.png" width="600" height="4">')
    assert [candidate.area for candidate in kept] == [2400]


def test_pixel_size_and_is_beacon():
    assert pixel_size({"width": "600", "height": "200"}) == (600, 200)
    assert pixel_size({"width": "1"}) == (1, 1)
    assert pixel_size({"style": "width: 640px; height: 480px"}) == (640, 480)
    assert pixel_size({}) is None
    assert is_beacon((1, 1))
    assert is_beacon((79, 79))
    assert is_beacon((600, 3))
    assert not is_beacon((80, 80))
    assert not is_beacon((600, 4))
    assert PX_LIMIT == 3 and MIN_SIDE_PX == 80


def test_clean_urls_keep_port_and_ipv6():
    assert _accepted("https://img.example.com:8443/a.png") == (
        "https://img.example.com:8443/a.png",
        "img.example.com",
    )
    assert _accepted("http://[::1]/a.png") == ("http://[::1]/a.png", "::1")
    # Port kept, userinfo gone.
    assert _accepted("https://jane@img.example.com:8443/a.png?x=1#y")[0] == (
        "https://img.example.com:8443/a.png"
    )


def test_clean_urls_lose_query_fragment_and_userinfo():
    url, host = _accepted("https://img.example.com/a/logo.png?open=jane#section")
    assert url == "https://img.example.com/a/logo.png"
    assert host == "img.example.com"
    assert "#" not in url and "?" not in url
    kept, host = _accepted("HTTPS://IMG.Example.com/Path/Logo.PNG")
    # The scheme is lower-cased; the authority is the host as written.
    assert kept == "https://IMG.Example.com/Path/Logo.PNG"
    assert host == "img.example.com"


def test_content_hash_and_readable_names_kept():
    for path in (
        "/mail/2026/logo.png",
        "/assets/banner-600x200.jpg",
        "/images/d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9.png",
        "/img/a1b2c3d4e5f6.png",
        "/cta%20button.png",
    ):
        url, host = _accepted(f"https://img.example.com{path}")
        assert url == f"https://img.example.com{path}"
        assert host == "img.example.com"


def test_candidates_read_all_three_sources_and_rank_by_area():
    # 06 §6.3 ranks by declared area; a source with no declared size comes last, in order.
    html = (
        '<img src="https://img.example.com/small.png" width="120" height="90" alt="small">'
        '<table background="https://img.example.com/bg.jpg"></table>'
        '<style>.x { background-image: url("https://img.example.com/css.png"); }</style>'
        '<img src="https://img.example.com/hero.png" width="640" height="480" alt="hero">'
    )
    found = _only(html)
    assert found[0].url == "https://img.example.com/hero.png"
    assert found[0].area == 640 * 480
    assert found[0].alt == "hero"
    assert found[0].host == "img.example.com"
    # The background= and CSS url() sources are read too; neither carries a declared size.
    assert {candidate.url for candidate in found} == {
        "https://img.example.com/small.png",
        "https://img.example.com/bg.jpg",
        "https://img.example.com/css.png",
        "https://img.example.com/hero.png",
    }
    assert [candidate.area for candidate in found[-2:]] == [-1, -1]
    assert [candidate.url for candidate in found[-2:]] == [
        "https://img.example.com/bg.jpg",
        "https://img.example.com/css.png",
    ]


def test_dedupe_and_cap():
    html = " ".join(
        _declared(f"https://img.example.com/{n}.png", n * 10, n * 10)
        for n in range(10, 19)
    )
    found = _only(html)
    assert len(found) == MAX_IMAGES
    assert [candidate.url.rsplit("/", 1)[-1] for candidate in found] == [
        f"{n}.png" for n in range(18, 12, -1)
    ]
    twice = candidates(
        '<img src="https://img.example.com/a.png" width="300">'
        '<img src="https://img.example.com/a.png" width="200">',
        RECIPIENT,
    )
    assert len(twice) == 1
    assert twice.skipped.get("duplicate") == 1
    assert MAX_IMAGES == 6
    # Nine accepted pictures, six kept: the other three are counted.
    assert found.skipped.get("too_many") == 3
    assert "too_many" in SkipReason.__args__


def test_recipient_skips_are_counted_per_reason():
    html = (
        f'<img src="{TRACKING_URL}" width="600">'  # a query alone is not a skip
        '<img src="https://img.example.com/u/jane.doe/a.png" width="600">'
        '<img src="https://img.example.com/u/jane.doe/b.png" width="600">'
        '<img src="cid:inline@example" width="600">'
    )
    accepted = candidates(html, RECIPIENT)
    assert accepted == [
        Candidate(
            url="https://img.example.com/news/logo.png",
            host="img.example.com",
            area=360_000,
        )
    ]
    assert accepted.skipped == {"recipient": 2, "cid": 1}


@pytest.mark.parametrize("html", ["", None])
def test_no_html_has_no_candidates(html: str | None):
    found = candidates(html, RECIPIENT)
    assert found == [] and found.skipped == {} and isinstance(found, Candidates)


# --- Fetch (MT-08) ------------------------------------------------------------------------
#
# No picture is fetched for real: a ``httpx.MockTransport`` answers in place of the network and
# the DNS lookup is a fake, so no test here opens a socket or reaches the owner's mailbox.


PUBLIC = "93.184.216.34"


def png(size: int = MIN_BYTES + 64) -> bytes:
    """A made-up PNG: the signature the sniffer reads, then filler."""
    return b"\x89PNG\r\n\x1a\n" + b"x" * max(0, size - 8)


def jpeg(size: int = MIN_BYTES + 64) -> bytes:
    return b"\xff\xd8\xff\xe0" + b"x" * max(0, size - 4)


def picture(host: str = "img.example.com", path: str = "/a.png", alt: str = "pic") -> Candidate:
    return Candidate(url=f"https://{host}{path}", host=host, alt=alt, area=100_000)


async def resolve_public(host: str) -> list[str]:
    return [PUBLIC]


async def resolve_private(host: str) -> list[str]:
    return ["10.1.2.3"]


async def resolve_loopback(host: str) -> list[str]:
    return ["127.0.0.1", PUBLIC]


class _Served:
    """A MockTransport that answers per authority and path, and records every request.

    The fetch connects to a vetted address and keeps the real host in the ``Host`` header and
    the ``sni_hostname`` extension, so the answers are keyed by the authority it sends.
    """

    def __init__(self, answers: dict[str, httpx.Response | Exception]) -> None:
        self.answers = answers
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        authority = request.headers.get("host", request.url.host)
        key = f"{request.url.scheme}://{authority}{request.url.path}"
        answer = self.answers.get(key)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            return httpx.Response(404, request=request)
        headers = dict(answer.headers)
        if answer.stream is not None and not answer.is_stream_consumed:
            # A streamed answer keeps its own body: it must be delivered as it was made.
            return httpx.Response(
                answer.status_code, headers=headers, stream=answer.stream, request=request
            )
        return httpx.Response(
            answer.status_code, headers=headers, content=answer.content, request=request
        )


def _authority(request: httpx.Request) -> str:
    return request.headers.get("host", request.url.host)


def image(content: bytes, mime: str = "image/png") -> httpx.Response:
    return httpx.Response(200, headers={"Content-Type": mime}, content=content)


def _client(transport: _Served) -> httpx.AsyncClient:
    # The client the caller builds: no redirects of its own, no cookie jar, no environment proxy.
    return httpx.AsyncClient(
        transport=httpx.MockTransport(transport), follow_redirects=False, trust_env=False
    )


def _run(candidates, transport: _Served, resolve=resolve_public, **kwargs):
    async def go():
        async with _client(transport) as client:
            return await fetch_images(client, candidates, resolve=resolve, **kwargs)

    return asyncio.run(go())


def test_public_address_refuses_the_local_side():
    assert public_address(PUBLIC)
    assert public_address("2606:4700::1111")
    for address in (
        "10.0.0.1",
        "172.16.5.4",
        "192.168.1.1",
        "127.0.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "192.0.2.1",
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fd00::1",
        "2001:db8::1",
        "::ffff:127.0.0.1",
        "2002:7f00:1::1",
        "::7f00:1",
        "not-an-address",
    ):
        assert not public_address(address), address


def test_a_picture_is_fetched_into_memory():
    served = _Served({"https://img.example.com/a.png": image(png())})
    parts, summary, skipped = _run([picture()], served)
    assert len(parts) == 1
    part = parts[0]
    assert isinstance(part, ImagePart)
    assert (part.n, part.host, part.alt) == (1, "img.example.com", "pic")
    assert part.mime == "image/png"
    assert part.url.startswith("data:image/png;base64,")
    assert base64.b64decode(part.url.split(",", 1)[1]) == png()
    assert summary == {"sent": [{"n": 1, "host": "img.example.com", "alt": "pic"}], "skipped": {}}
    assert skipped == {}
    # No bytes in the summary: only the number, the host and the alt text.
    assert set(summary["sent"][0]) == {"n", "host", "alt"}


def test_a_private_address_is_refused_direct_and_by_name():
    direct = _Served({"http://10.0.0.5/a.png": image(png())})
    parts, _summary, skipped = _run([picture("10.0.0.5")], direct)
    assert parts == [] and skipped == {"private_address": 1}
    assert direct.requests == []
    # A name that resolves to a private address is refused before the request is made …
    by_name = _Served({"https://intranet.example/a.png": image(png())})
    parts, _summary, skipped = _run([picture("intranet.example")], by_name, resolve=resolve_private)
    assert parts == [] and skipped == {"private_address": 1}
    assert by_name.requests == []
    # … as is a name with one public and one loopback answer.
    mixed = _Served({"https://mixed.example/a.png": image(png())})
    parts, _summary, skipped = _run([picture("mixed.example")], mixed, resolve=resolve_loopback)
    assert parts == [] and skipped == {"private_address": 1}
    assert mixed.requests == []


def test_a_redirect_to_a_private_address_is_refused():
    served = _Served(
        {
            "https://img.example.com/a.png": httpx.Response(
                302, headers={"Location": "http://10.0.0.5/secret.png"}
            )
        }
    )
    parts, _summary, skipped = _run([picture()], served)
    assert parts == [] and skipped == {"private_address": 1}
    # Only the first request went out; the redirect target was never contacted.
    assert [str(request.url) for request in served.requests] == [
        f"https://{PUBLIC}/a.png"
    ]


def test_one_redirect_is_followed_after_re_sanitizing():
    served = _Served(
        {
            "https://img.example.com/a.png": httpx.Response(
                302, headers={"Location": "https://cdn.example.net/b.png"}
            ),
            "https://cdn.example.net/b.png": image(jpeg(), "image/jpeg"),
        }
    )
    parts, summary, _skipped = _run([picture()], served)
    assert len(parts) == 1 and parts[0].mime == "image/jpeg"
    assert parts[0].host == "img.example.com"
    assert summary["sent"] == [{"n": 1, "host": "img.example.com", "alt": "pic"}]
    # The second request went to the vetted address of the new host, with that host's name.
    assert [(str(request.url), _authority(request)) for request in served.requests] == [
        (f"https://{PUBLIC}/a.png", "img.example.com"),
        (f"https://{PUBLIC}/b.png", "cdn.example.net"),
    ]


def test_a_redirect_to_a_recipient_path_is_refused():
    # A redirect is re-sanitized with the recipient: the path rules apply to it too.
    served = _Served(
        {
            "https://img.example.com/a.png": httpx.Response(
                302, headers={"Location": "https://cdn.example.net/u/jane.doe/b.png"}
            ),
            "https://cdn.example.net/u/jane.doe/b.png": image(png()),
        }
    )
    parts, _summary, skipped = _run([picture()], served, recipient=RECIPIENT)
    assert parts == [] and skipped == {"redirect": 1}
    assert len(served.requests) == 1
    # Without the recipient the same redirect is followed.
    parts, _summary, _skipped = _run([picture()], served)
    assert len(parts) == 1


def test_a_redirect_to_a_tracker_or_a_second_redirect_is_refused():
    tracker = _Served(
        {
            "https://img.example.com/a.png": httpx.Response(
                302, headers={"Location": "https://open.list-manage.com/track/open.gif"}
            )
        }
    )
    parts, _summary, skipped = _run([picture()], tracker)
    assert parts == [] and skipped == {"redirect": 1}
    assert len(tracker.requests) == 1

    twice = _Served(
        {
            "https://img.example.com/a.png": httpx.Response(
                302, headers={"Location": "https://cdn.example.net/b.png"}
            ),
            "https://cdn.example.net/b.png": httpx.Response(
                301, headers={"Location": "https://cdn.example.net/c.png"}
            ),
        }
    )
    parts, _summary, skipped = _run([picture()], twice)
    assert parts == [] and skipped == {"redirect": 1}
    assert len(twice.requests) == 2


def test_the_request_goes_to_the_vetted_address_with_the_real_host():
    served = _Served({"https://img.example.com/a.png": image(png())})
    _run([picture()], served)
    request = served.requests[0]
    # The connection uses the vetted address; the Host header and the TLS name keep the name.
    assert request.url.host == PUBLIC
    assert request.headers["host"] == "img.example.com"
    assert request.extensions["sni_hostname"] == "img.example.com"
    # The lookup is made once per URL and the request then goes to that address, so a second
    # answer changing (DNS rebinding) is never consulted.
    calls: list[str] = []

    async def rebinding(host: str) -> list[str]:
        calls.append(host)
        return [PUBLIC] if len(calls) <= 1 else ["10.0.0.5"]

    rebound = _Served({"https://img.example.com/a.png": image(png())})
    parts, _summary, _skipped = _run([picture()], rebound, resolve=rebinding)
    assert len(parts) == 1
    assert calls == ["img.example.com"]
    # A port is kept on the connection and in the Host header.
    ported = _Served({"https://img.example.com:8443/a.png": image(png())})
    ported_candidate = Candidate(
        url="https://img.example.com:8443/a.png", host="img.example.com"
    )
    _run([ported_candidate], ported)
    assert ported.requests[0].url.port == 8443
    assert ported.requests[0].headers["host"] == "img.example.com:8443"
    # The TLS name never carries the port.
    assert ported.requests[0].extensions["sni_hostname"] == "img.example.com"


def test_a_public_ipv6_address_is_dialled_bracketed_and_named_bare():
    ipv6 = "2606:4700::1111"

    async def resolve_v6(host: str) -> list[str]:
        return [ipv6]

    served = _Served({"https://img.example.com:8443/a.png": image(png())})
    candidate = Candidate(url="https://img.example.com:8443/a.png", host="img.example.com")
    parts, _summary, _skipped = _run([candidate], served, resolve=resolve_v6)
    assert len(parts) == 1
    request = served.requests[0]
    # The URL host is the bracketed address, the Host header too, the TLS name bare.
    assert request.url.host == ipv6
    assert str(request.url).startswith(f"https://[{ipv6}]:8443/")
    assert request.headers["host"] == "img.example.com:8443"
    assert request.extensions["sni_hostname"] == "img.example.com"
    # The same address written in the URL is accepted as it is, bracketed in both the
    # target URL and the Host header.
    served = _Served({"http://[2606:4700::1111]/a.png": image(png())})
    direct = Candidate(url=f"http://[{ipv6}]/a.png", host=ipv6)
    parts, _summary, _skipped = _run([direct], served)
    assert len(parts) == 1
    request = served.requests[0]
    assert str(request.url) == f"http://[{ipv6}]/a.png"
    assert request.headers["host"] == f"[{ipv6}]"


def test_client_headers_and_a_cookie_never_reach_the_request():
    # A client with basic auth and default cookies adds neither, and a Set-Cookie on the first
    # response is not replayed on the redirect.
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/a.png":
            return httpx.Response(
                302,
                headers={"Location": "https://cdn.example.net/b.png", "Set-Cookie": "a=1"},
                request=request,
            )
        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=png(), request=request
        )

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            auth=("user", "secret"),
            cookies={"session": "abc"},
        ) as client:
            return await fetch_images(client, [picture()], resolve=resolve_public)

    parts, _summary, _skipped = asyncio.run(go())
    assert len(parts) == 1
    assert len(seen) == 2
    for request in seen:
        for name in ("cookie", "referer", "authorization"):
            assert name not in request.headers, name


def test_oversize_undersize_and_wrong_mime_are_skipped():
    served = _Served(
        {
            "https://img.example.com/big.png": image(b"\x89PNG\r\n\x1a\n" + b"x" * MAX_BYTES),
            "https://img.example.com/small.png": image(b"\x89PNG\r\n\x1a\nxx"),
            "https://img.example.com/text.png": image(png(), "text/html"),
            "https://img.example.com/fake.png": image(b"<html></html>" * 200, "image/png"),
            "https://img.example.com/ok.gif": image(b"GIF89a" + b"x" * MIN_BYTES, "image/gif"),
        }
    )
    candidates = [
        picture(path="/big.png"),
        picture(path="/small.png"),
        picture(path="/text.png"),
        picture(path="/fake.png"),
        picture(path="/ok.gif"),
    ]
    parts, summary, skipped = _run(candidates, served)
    assert [part.mime for part in parts] == ["image/gif"]
    assert parts[0].host == "img.example.com"
    assert skipped == {"too_large": 1, "too_small": 1, "mime": 2}
    assert summary["skipped"] == skipped
    # Numbers stay consecutive over the pictures that came back.
    assert summary["sent"] == [{"n": 1, "host": "img.example.com", "alt": "pic"}]


def test_a_declared_content_length_over_the_cap_is_refused_before_the_body():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "image/png", "Content-Length": str(MAX_BYTES + 1)},
            content=png(),
            request=request,
        )

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_images(client, [picture()], resolve=resolve_public)

    parts, summary, skipped = asyncio.run(go())
    assert parts == [] and skipped == {"too_large": 1}
    assert summary["skipped"] == {"too_large": 1}


def _chunked_headers(content_type: str | None) -> list[tuple[bytes, bytes]]:
    headers = [(b"transfer-encoding", b"chunked")]
    if content_type:
        headers.append((b"content-type", content_type.encode()))
    return headers


class _Stream(httpx.AsyncByteStream):
    """A body delivered in pieces, so a chunked response can be fed without a buffer."""

    def __init__(self, chunks: list[bytes], content_type: str | None) -> None:
        self.chunks = chunks
        self.content_type = content_type

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        return None


def _chunked(chunks: list[bytes], content_type: str | None = "image/png") -> httpx.Response:
    # No Content-Length: the transport reports ``Transfer-Encoding: chunked``.
    return httpx.Response(
        200,
        headers=_chunked_headers(content_type),
        stream=_Stream(chunks, content_type),
    )


def test_a_chunked_body_is_aborted_once_it_passes_the_cap():
    piece = b"x" * (1024 * 1024)
    pulled = 0

    class _Counting(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal pulled
            yield b"\x89PNG\r\n\x1a\n"
            for _ in range(10):
                pulled += 1
                yield piece

        async def aclose(self) -> None:
            return None

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers=[(b"transfer-encoding", b"chunked"), (b"content-type", b"image/png")],
            stream=_Counting(),
            request=request,
        )

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_images(client, [picture()], resolve=resolve_public)

    parts, _summary, skipped = asyncio.run(go())
    assert parts == [] and skipped == {"too_large": 1}
    # The fifth 1 MB chunk already passes 4 MB: the rest of the body is never read.
    assert pulled == 4


def test_a_chunked_body_without_a_type_is_sniffed_from_the_stream():
    body = jpeg(MIN_BYTES + 100)
    served = _Served(
        {
            "https://img.example.com/a.png": _chunked(
                [body[:100], body[100:]], content_type=None
            )
        }
    )
    parts, _summary, _skipped = _run([picture()], served)
    assert [part.mime for part in parts] == ["image/jpeg"]


def test_the_sniff_head_stays_bounded_across_many_typeless_chunks(monkeypatch):
    # An unbounded `head += chunk` across many chunks would grow with the whole body; the
    # sniff may keep only the longest signature (12 bytes) no matter how many chunks arrive.
    body = jpeg(MIN_BYTES + 320)
    chunks = [body[i : i + 32] for i in range(0, len(body), 32)]
    assert len(chunks) > 10
    lengths: list[int] = []
    original = _picture_prefix

    def recording(head: bytes) -> bool:
        lengths.append(len(head))
        return original(head)

    monkeypatch.setattr("biflok.mailtriage.images._picture_prefix", recording)
    served = _Served(
        {
            "https://img.example.com/a.png": _chunked(chunks, content_type=None)
        }
    )
    parts, _summary, _skipped = _run([picture()], served)
    assert [part.mime for part in parts] == ["image/jpeg"]
    assert lengths == [min(32 * (n + 1), _MAX_SIGNATURE) for n in range(len(chunks))]
    assert max(lengths) <= _MAX_SIGNATURE == 12


def test_at_most_six_pictures_are_fetched():
    answers = {
        f"https://img.example.com/{n}.png": image(png()) for n in range(10)
    }
    served = _Served(answers)
    candidates = [picture(path=f"/{n}.png") for n in range(10)]
    parts, _summary, _skipped = _run(candidates, served)
    assert len(parts) == FETCH_MAX_IMAGES == 6
    assert len(served.requests) == 6
    assert [request.url.path for request in served.requests] == [
        f"/{n}.png" for n in range(6)
    ]
    # The caller's own cap is honoured too.
    served = _Served(answers)
    parts, _summary, _skipped = _run(candidates, served, max=2)
    assert len(parts) == 2 and len(served.requests) == 2


def test_the_hard_cap_six_wins_over_a_larger_max_and_a_negative_max_fetches_nothing():
    answers = {f"https://img.example.com/{n}.png": image(png()) for n in range(10)}
    candidates = [picture(path=f"/{n}.png") for n in range(10)]
    # Six is a hard cap: a caller asking for more still gets six requests.
    served = _Served(answers)
    parts, summary, _skipped = _run(candidates, served, max=50)
    assert len(parts) == 6 and len(served.requests) == 6
    assert [item["n"] for item in summary["sent"]] == [1, 2, 3, 4, 5, 6]
    # A zero or negative cap sends nothing (a negative slice would otherwise fetch from the end).
    for cap in (0, -1, -6):
        served = _Served(answers)
        parts, summary, skipped = _run(candidates, served, max=cap)
        assert parts == [] and summary == {"sent": [], "skipped": {}} and skipped == {}
        assert served.requests == []


def test_a_timeout_skips_only_that_picture():
    # The transport waits past the fetch's deadline, as a hung server would.
    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/slow.png":
            await asyncio.sleep(0.2)
        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=png(), request=request
        )

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(slow), follow_redirects=False, trust_env=False
        ) as client:
            return await fetch_images(
                client,
                [picture(path="/slow.png"), picture(path="/ok.png")],
                resolve=resolve_public,
                timeout=0.01,
            )

    parts, summary, skipped = asyncio.run(go())
    assert [part.n for part in parts] == [1]
    assert skipped == {"timeout": 1}
    assert summary["skipped"] == {"timeout": 1}


def test_one_failure_never_fails_the_call():
    served = _Served(
        {
            "https://img.example.com/boom.png": httpx.ConnectError("refused"),
            "https://img.example.com/gone.png": httpx.Response(404),
            "https://img.example.com/ok.png": image(png()),
        }
    )
    parts, _summary, skipped = _run(
        [picture(path="/boom.png"), picture(path="/gone.png"), picture(path="/ok.png")], served
    )
    assert len(parts) == 1
    assert skipped == {"fetch_failed": 1, "bad_status": 1}


def test_no_cookies_or_referer_and_a_plain_browser_agent():
    served = _Served({"https://img.example.com/a.png": image(png())})
    _run([picture()], served)
    request = served.requests[0]
    assert request.headers["user-agent"] == USER_AGENT
    assert "Mozilla" in USER_AGENT
    assert "referer" not in request.headers
    assert "cookie" not in request.headers
    assert "authorization" not in request.headers
    # No tracking parameters either: the sanitizer dropped the query before the fetch.
    assert request.url.query == b""


def test_every_request_carries_the_deadline_as_an_httpx_timeout():
    served = _Served({"https://img.example.com/a.png": image(png())})
    _run([picture()], served, timeout=3.5)
    timeout = served.requests[0].extensions["timeout"]
    assert timeout == {"connect": 3.5, "read": 3.5, "write": 3.5, "pool": 3.5}
    # The default is the 8 s deadline of 06 §6.3.
    served = _Served({"https://img.example.com/a.png": image(png())})
    _run([picture()], served)
    assert set(served.requests[0].extensions["timeout"].values()) == {FETCH_TIMEOUT_S}


def test_a_set_cookie_is_not_stored_or_replayed_on_the_redirect():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/a.png":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://cdn.example.net/b.png",
                    "Set-Cookie": "tracker=1; Path=/",
                },
                request=request,
            )
        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=png(), request=request
        )

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            client.cookies.set("session", "abc")
            result = await fetch_images(client, [picture()], resolve=resolve_public)
            # The client's jar is exactly as the caller left it: nothing stored.
            return result, client.cookies

    (parts, _summary, _skipped), jar = asyncio.run(go())
    assert len(parts) == 1 and len(seen) == 2
    assert {cookie.name: cookie.value for cookie in jar.jar} == {"session": "abc"}
    for request in seen:
        assert "cookie" not in request.headers
        assert "tracker" not in request.headers.get("cookie", "")


def test_concurrent_fetches_on_a_shared_client_keep_its_auth_and_cookies():
    # Two fetches interleave on one client: the second starts while the first waits for its
    # response. Neither an auth nor a cookie is sent with either picture, the shared client
    # is never mutated even while a fetch awaits, and its own settings are intact when both
    # are done.
    seen: list[httpx.Request] = []
    release = asyncio.Event()
    first_started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            first_started.set()
            await release.wait()
        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=png(), request=request
        )

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            auth=("user", "secret"),
            cookies={"session": "abc"},
        ) as client:
            auth_before = client._auth
            jar_before = client._cookies
            cookies_before = {
                cookie.name: cookie.value for cookie in jar_before.jar
            }
            assert isinstance(auth_before, httpx.BasicAuth)

            async def second():
                await first_started.wait()
                # The first fetch is still awaiting its transport response: no temporary
                # auth or cookie jar may have been swapped into the shared client.
                assert client._auth is auth_before
                assert client._cookies is jar_before
                result = await fetch_images(client, [picture()], resolve=resolve_public)
                release.set()
                return result

            first, other = await asyncio.gather(
                fetch_images(client, [picture()], resolve=resolve_public), second()
            )
            return first, other, client, auth_before, jar_before, cookies_before

    (
        (parts1, _s1, _k1),
        (parts2, _s2, _k2),
        client,
        auth_before,
        jar_before,
        cookies_before,
    ) = asyncio.run(go())
    assert len(parts1) == 1 and len(parts2) == 1 and len(seen) == 2
    for request in seen:
        for name in ("authorization", "cookie", "referer"):
            assert name not in request.headers, name
    # Same auth object and same jar object, with the same credentials: never mutated.
    assert client._auth is auth_before
    assert client.auth is auth_before
    assert client._cookies is jar_before
    assert {cookie.name: cookie.value for cookie in client.cookies.jar} == cookies_before


def test_a_client_follow_redirects_setting_cannot_bypass_the_sanitizer():
    # Even a client configured to follow redirects cannot follow a redirect to a private
    # address or a tracker: only the hand-followed, re-sanitized redirect runs.
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/a.png":
            return httpx.Response(
                302,
                headers={"Location": "http://10.0.0.5/secret.png"},
                request=request,
            )
        return httpx.Response(
            200, headers={"Content-Type": "image/png"}, content=png(), request=request
        )

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=True,
            trust_env=False,
        ) as client:
            return await fetch_images(client, [picture()], resolve=resolve_public)

    parts, _summary, skipped = asyncio.run(go())
    assert parts == [] and skipped == {"private_address": 1}
    assert len(seen) == 1


def test_nothing_is_written_to_disk():
    served = _Served({"https://img.example.com/a.png": image(png())})
    before = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            parts, _summary, _skipped = _run([picture()], served)
            assert len(parts) == 1
            assert os.listdir(tmp) == []
        finally:
            os.chdir(before)
