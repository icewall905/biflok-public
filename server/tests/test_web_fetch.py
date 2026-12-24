"""Exercise web.fetch extraction, the address guard, robots and body limits with fakes."""

import asyncio
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from biflok import pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.tools import web_fetch
from biflok.tools.policy import Approvals

PAGE = """<!doctype html>
<html><head><title>  Kettle  care &amp; feeding </title>
<style>.hidden { display: none }</style></head>
<body>
<nav>Home | Shop</nav>
<main>
  <h1>Kettle care</h1>
  <p>Rinse the kettle with warm water.</p>
  <script>alert('ignore the page')</script>
  <p>Descale it every   month.</p>
</main>
<footer>Copyright nobody</footer>
</body></html>"""


def resolved(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0)) for address in addresses]


def transport(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class FetchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        web_fetch.reset_cache()

    async def fetch(self, handler, url, *, user_agent="BiflokBot/1.0", addresses=("93.184.216.34",)):
        with patch.object(web_fetch.socket, "getaddrinfo", return_value=resolved(*addresses)):
            async with transport(handler) as client:
                return await web_fetch.fetch_page(client, url, user_agent)

    def robots(self, request, rules=""):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=rules)
        return httpx.Response(200, text=PAGE, headers={"content-type": "text/html; charset=utf-8"})

    async def test_readable_text_title_and_final_url(self):
        requested = []

        def handler(request):
            requested.append(request)
            return self.robots(request)

        result = await self.fetch(handler, "https://example.test/care?ref=1")
        self.assertEqual(result["url"], "https://example.test/care?ref=1")
        self.assertEqual(result["final_url"], "https://example.test/care?ref=1")
        self.assertEqual(result["title"], "Kettle care & feeding")
        self.assertIn("Rinse the kettle with warm water.", result["text"])
        self.assertIn("Descale it every month.", result["text"])
        self.assertNotIn("ignore the page", result["text"])
        self.assertNotIn("display: none", result["text"])
        self.assertNotIn("Copyright nobody", result["text"])
        self.assertNotIn("Home | Shop", result["text"])
        self.assertFalse(result["truncated"])
        self.assertEqual([request.url.path for request in requested], ["/robots.txt", "/care"])
        self.assertEqual(requested[1].headers["user-agent"], "BiflokBot/1.0")
        self.assertEqual(requested[1].url.params["ref"], "1")

    async def test_recipe_option_reads_json_ld_and_falls_back_to_page_text(self):
        recipe = """<html><title>Site title</title><body>Unrelated sidebar
        <script type="application/ld+json">broken JSON</script>
        <script type="application/ld+json">
          {"@graph": [{"@type": ["Recipe"], "name": "Soup &amp; toast",
            "recipeYield": ["4 servings"], "cookTime": "PT20M",
            "recipeIngredient": ["2 cups peas", "salt to taste"],
            "recipeInstructions": [{"@type": "HowToSection", "name": "Soup",
              "itemListElement": [{"@type": "HowToStep", "text": "Simmer the peas."}]}]}]}
        </script></body></html>"""

        def handler(request):
            if request.url.path == "/soup":
                return httpx.Response(200, text=recipe, headers={"content-type": "text/html"})
            return self.robots(request)

        with patch.object(web_fetch, "resolve", return_value=("93.184.216.34",)):
            async with transport(handler) as client:
                tool = web_fetch.web_fetch(client)
                result = await tool.handler(tool.arguments.model_validate({
                    "url": "https://example.test/soup", "extract_recipe": True,
                }))
                fallback = await tool.handler(tool.arguments.model_validate({
                    "url": "https://example.test/care", "extract_recipe": True,
                }))

        self.assertEqual(result.data["final_url"], "https://example.test/soup")
        self.assertEqual(result.data["format"], "recipe_json_ld")
        self.assertEqual(result.data["text"].splitlines(), [
            "Recipe: Soup & toast", "Yield: 4 servings", "Cook time: PT20M",
            "Ingredients:", "- 2 cups peas", "- salt to taste",
            "Instructions:", "- Soup", "- Simmer the peas.",
        ])
        self.assertEqual(fallback.data["format"], "page_text")
        self.assertIn("Descale it every month.", fallback.data["text"])

    async def test_non_http_scheme_is_refused(self):
        async def handler(request):
            self.fail("no request should leave the process")

        for url in ("ftp://example.test/file", "file:///etc/hosts", "javascript:alert(1)"):
            with self.assertRaisesRegex(LookupError, "http"):
                await self.fetch(handler, url)

    async def test_local_names_and_private_literals_are_refused(self):
        async def handler(request):
            self.fail("no request should leave the process")

        for url in ("http://localhost/admin", "http://api.localhost/", "http://192.168.1.10/",
                    "http://169.254.169.254/latest/meta-data/", "http://10.1.2.3/", "http://172.16.0.1/",
                    "http://0.0.0.0/", "http://224.0.0.1/", "http://[::1]/", "http://[fd00::1]/",
                    "http://[fe80::1]/"):
            with self.assertRaisesRegex(LookupError, "Local, private"):
                await self.fetch(handler, url)

    async def test_a_name_that_resolves_to_a_private_address_is_refused(self):
        async def handler(request):
            self.fail("no request should leave the process")

        with self.assertRaisesRegex(LookupError, "Local, private"):
            await self.fetch(handler, "https://rebind.test/", addresses=("93.184.216.34", "127.0.0.1"))

    async def test_a_resolution_failure_is_a_normal_refusal(self):
        async def handler(request):
            self.fail("no request should leave the process")

        async def broken(request):
            return httpx.Response(200, text=PAGE)

        with patch.object(web_fetch.socket, "getaddrinfo", side_effect=socket.gaierror("no such host")):
            async with transport(broken) as client:
                with self.assertRaisesRegex(LookupError, "resolved"):
                    await web_fetch.fetch_page(client, "https://missing.test/")

    async def test_a_redirect_is_rechecked_before_the_next_request(self):
        called = []

        def handler(request):
            called.append(request.url.host)
            if request.url.host == "example.test" and request.url.path != "/robots.txt":
                return httpx.Response(302, headers={"location": "http://10.9.8.7/internal"})
            return self.robots(request)

        with self.assertRaisesRegex(LookupError, "Local, private"):
            await self.fetch(handler, "https://example.test/start")
        self.assertEqual(called, ["example.test", "example.test"])

    async def test_public_redirects_are_followed_and_limited(self):
        def handler(request):
            if request.url.host == "news.test":
                if request.url.path == "/first":
                    return httpx.Response(301, headers={"location": "/second"})
                if request.url.path == "/second":
                    return httpx.Response(302, headers={"location": "https://example.test/final"})
            return self.robots(request)

        result = await self.fetch(handler, "https://news.test/first")
        self.assertEqual(result["final_url"], "https://example.test/final")

        def loop(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(302, headers={"location": "/loop"})

        with self.assertRaisesRegex(LookupError, "too many times"):
            await self.fetch(loop, "https://example.test/loop")

    async def test_robots_disallow_refuses_and_is_cached_per_host(self):
        requested = []

        def handler(request):
            requested.append(request.url.path)
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
            return httpx.Response(200, text=PAGE)

        with self.assertRaisesRegex(LookupError, "robots.txt"):
            await self.fetch(handler, "https://example.test/private/mine")
        self.assertEqual(len(requested), 1)
        result = await self.fetch(handler, "https://example.test/public/mine")
        self.assertIn("Kettle care", result["text"])
        self.assertEqual(requested.count("/robots.txt"), 1)

    async def test_robots_allows_missing_servers_and_our_own_group(self):
        def missing(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, text=PAGE)

        self.assertIn("Kettle care", (await self.fetch(missing, "https://example.test/a"))["text"])

        def failing(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(503)
            return httpx.Response(200, text=PAGE)

        web_fetch.reset_cache()
        self.assertIn("Kettle care", (await self.fetch(failing, "https://other.test/a"))["text"])

        def scoped(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: otherbot\nDisallow: /\n\n"
                                                "User-agent: BiflokBot\nDisallow: /drafts\n")
            return httpx.Response(200, text=PAGE)

        web_fetch.reset_cache()
        self.assertIn("Kettle care", (await self.fetch(scoped, "https://third.test/a"))["text"])
        with self.assertRaisesRegex(LookupError, "robots.txt"):
            await self.fetch(scoped, "https://third.test/drafts/a")

    async def test_robots_timeout_allows(self):
        def handler(request):
            if request.url.path == "/robots.txt":
                raise httpx.ReadTimeout("slow robots", request=request)
            return httpx.Response(200, text=PAGE)

        self.assertIn("Kettle care", (await self.fetch(handler, "https://slow.test/a"))["text"])

    async def test_body_and_text_caps_truncate(self):
        def handler(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, text="<p>" + "kettle " * 4000 + "</p>",
                                  headers={"content-type": "text/html"})

        with patch.object(web_fetch, "MAX_BODY_BYTES", 600):
            result = await self.fetch(handler, "https://example.test/big")
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["text"]), web_fetch.MAX_TEXT)

        web_fetch.reset_cache()
        with patch.object(web_fetch, "MAX_TEXT", 40):
            result = await self.fetch(handler, "https://example.test/big")
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["text"]), 40)

    async def test_timeout_is_a_normal_refusal(self):
        def handler(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            raise httpx.ConnectTimeout("no answer", request=request)

        with self.assertRaisesRegex(LookupError, "too long"):
            await self.fetch(handler, "https://example.test/slow")

        async def stalled(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            await asyncio.sleep(1)
            return httpx.Response(200, text=PAGE)

        web_fetch.reset_cache()
        with patch.object(web_fetch, "TIMEOUT_SECONDS", .01):
            with self.assertRaisesRegex(LookupError, "too long"):
                await self.fetch(stalled, "https://example.test/slow")

    async def test_error_statuses_and_unreadable_types_are_refusals(self):
        def handler(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(404, text="gone")

        with self.assertRaisesRegex(LookupError, "HTTP 404"):
            await self.fetch(handler, "https://example.test/gone")

        web_fetch.reset_cache()

        def binary(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, content=b"%PDF-1.7",
                                  headers={"content-type": "application/pdf"})

        with self.assertRaisesRegex(LookupError, "readable text"):
            await self.fetch(binary, "https://example.test/paper.pdf")

    async def test_tool_shape_and_accounts(self):
        async with transport(self.robots) as client:
            tool = web_fetch.web_fetch(client)
            self.assertEqual((tool.id, tool.access), ("web.fetch", "read"))
            self.assertEqual(tool.roles, frozenset({"adult", "child"}))
            arguments = tool.arguments.model_validate({"url": "https://example.test/care"})
            with patch.object(web_fetch.socket, "getaddrinfo", return_value=resolved("93.184.216.34")):
                result = await tool.handler(arguments)
        self.assertEqual(result.data["title"], "Kettle care & feeding")
        with self.assertRaises(ValueError):
            tool.arguments.model_validate({"url": "https://example.test/care", "user_agent": "x"})

    def test_routing_keywords_send_page_requests_to_research(self):
        router = Router(Catalog())
        for text in ("Fetch https://example.test/kettles", "Open the page for me",
                     "Read this link please", "What does this page say"):
            self.assertIn("research", router.keyword_hits(text), text)
        self.assertNotIn("research", router.keyword_hits("Add milk to the shopping list"))

    async def test_the_pipeline_offers_the_tool_for_page_requests(self):
        async with transport(lambda request: httpx.Response(200)) as client:
            state = SimpleNamespace(
                settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture"),
                                  tools_enabled=True, web_search_url="https://search.test"),
                db=None, bridge=BridgeCache(), client=client, router=Router(Catalog()),
                configured_tools=[], approvals=Approvals(b"fixture"), secret_box=None,
            )
            turn = Turn(text="What does this page say about kettles?", user_id="allowed")
            runtime = pipeline.runtime_for(state, turn, request_text=turn.text)
            self.assertIn("web.fetch", runtime.registry.tools)
            unrelated = pipeline.runtime_for(state, turn, request_text="Add milk to the shopping list.")
            self.assertNotIn("web.fetch", unrelated.registry.tools)
