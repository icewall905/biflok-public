#!/usr/bin/env python3
"""Run axe-core over the live console in both themes at desktop and phone width (SW-E04).

The accessibility audit in `biflok-redesign/a11y.md` is produced by this runner. It does not
build a second harness: the disposable PostgreSQL container, the migration, the synthetic
fixtures, the served `web/dist`, the signed-in session and the Chrome tab driven over the
DevTools protocol all come from `tools/capture_console_screenshots.py` (SW-B30). This file
adds one thing to that stack — axe-core, injected into the same ten views, in both themes, at
the desktop (1280x900) and phone (390x844) viewport `docs/screenshots/` is captured at.

```bash
# axe-core lives outside the clone, so web/package.json is untouched.
mkdir -p /tmp/biflok-axe && cd /tmp/biflok-axe && npm install axe-core@4.14.1

cd server && uv run --offline python ../tools/a11y_console.py \\
    --axe-core /tmp/biflok-axe/node_modules/axe-core/axe.min.js \\
    --raw-dir /tmp/biflok-a11y-raw
```

What it runs, per view x viewport x theme (40 runs for the ten views):

* `axe.run(document)` with the WCAG 2.0/2.1/2.2 A-AA and best-practice rule tags, returning
  violations, incomplete and pass counts. The tag list is intersected with the tags the loaded
  axe build actually knows, and the tags used are recorded with each run.
* The view is put into the same state SW-B30 photographs before axe sees it: the same fixtures,
  the same `localStorage["biflok.theme"]`, the same fills and clicks, and the same "the
  content is on screen with real data" wait. A view that cannot reach that state is reported as
  skipped instead of being audited as a spinner.

Raw output is one JSON file per run (`<view>__<viewport>__<theme>.json`, the full axe result)
plus `index.json` and `summary.json`/`summary.md`, written to `--raw-dir` — never into the
repository, so a few megabytes of evidence do not end up in git. The tables in
`biflok-redesign/a11y.md` are this run's numbers; re-running with the same axe version
reproduces them.

Nothing on the host is reused beyond the local Docker socket and `google-chrome`: the database
is this run's own container on a spare loopback address, removed again on success and failure
alike, and no provider, Home Assistant or device is contacted (`BIFLOK_PRIMARY_URL` points at
`http://127.0.0.1:9/v1`, where nothing listens).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

# The capture runner is a script, not a package: import it from its own directory so the whole
# stack (container, migration, fixtures, Chrome, waits) is shared rather than copied.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import capture_console_screenshots as capture  # noqa: E402

RESULT_TYPES = ("violations", "incomplete", "passes")
# WCAG 2.0, 2.1 and 2.2 levels A and AA, plus axe's own best-practice rules. Every run records
# which of these the loaded axe build knows.
AXE_TAGS = ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa", "best-practice")
IMPACTS = ("critical", "serious", "moderate", "minor")

RUN = """
(async () => {
  const requested = %s;
  const known = new Set(axe.getRules().flatMap(rule => rule.tags));
  const tags = requested.filter(tag => known.has(tag));
  const slim = items => items.map(item => ({
    id: item.id, impact: item.impact, description: item.description, help: item.help,
    helpUrl: item.helpUrl, tags: item.tags,
    nodes: item.nodes.map(node => ({
      target: node.target, html: node.html, impact: node.impact,
      failureSummary: node.failureSummary,
    })),
  }));
  const result = await axe.run(document, {
    runOnly: { type: 'tag', values: tags },
    resultTypes: %s,
    elementRef: false,
  });
  return JSON.stringify({
    url: location.href, hash: location.hash, title: document.title,
    theme: document.documentElement.dataset.theme || null,
    axeVersion: axe.version,
    asked: requested, tags: tags,
    violations: slim(result.violations),
    incomplete: slim(result.incomplete),
    passes: result.passes.map(item => ({
      id: item.id, impact: item.impact, tags: item.tags, nodes: item.nodes.length,
    })),
    inapplicable: (result.inapplicable || []).length,
    finishedAt: new Date().toISOString(),
  });
})()
"""


def axe_source(path: Path) -> str:
    """The axe build to inject, with the version it declares, read before Chrome starts."""
    if not path.is_file():
        raise SystemExit(
            f"no axe-core build at {path}. Install it outside the clone first:\n"
            "  mkdir -p /tmp/biflok-axe && cd /tmp/biflok-axe && npm install axe-core@4.14.1\n"
            "then pass --axe-core /tmp/biflok-axe/node_modules/axe-core/axe.min.js"
        )
    source = path.read_text()
    if "axe.version" not in source:
        raise SystemExit(f"{path} does not look like axe.min.js")
    metadata = path.parent / "package.json"
    if metadata.is_file():
        declared = json.loads(metadata.read_text()).get("version")
        if declared:
            print(f"axe-core {declared} from {path}", flush=True)
    return source


def counts(result: dict) -> dict:
    """Violation rules and nodes per impact, for the summary tables."""
    total: dict[str, dict] = {impact: {"rules": 0, "nodes": 0} for impact in IMPACTS}
    for item in result["violations"]:
        impact = item.get("impact") or "unknown"
        bucket = total.setdefault(impact, {"rules": 0, "nodes": 0})
        bucket["rules"] += 1
        bucket["nodes"] += len(item["nodes"])
    return total


def summarise(runs: list[dict], skipped: list[str], axe: str) -> dict:
    """One row per page/rule with its per-run node count; the report is written from this."""
    pages: dict[str, dict] = {}
    for result in runs:
        page = pages.setdefault(result["view"], {"route": result["route"], "runs": {},
                                                 "rules": {}})
        run_key = f"{result['viewport']['name']}-{result['askedTheme']}"
        page["runs"][run_key] = counts(result)
        for item in result["violations"]:
            rule = page["rules"].setdefault(item["id"], {
                "id": item["id"], "impact": item.get("impact"), "help": item["help"],
                "description": item["description"], "helpUrl": item["helpUrl"],
                "tags": item["tags"],
                "selector": item["nodes"][0]["target"][0] if item["nodes"] else None,
                "nodes": {}, "examples": [],
            })
            rule["nodes"][run_key] = len(item["nodes"])
            for node in item["nodes"]:
                entry = {"target": node["target"], "run": run_key,
                         "html": " ".join(node["html"].split())[:200],
                         "failure": node.get("failureSummary")}
                if len(rule["examples"]) < 6 and entry not in rule["examples"]:
                    rule["examples"].append(entry)
    by_impact: dict[str, dict] = {impact: {"rules": 0, "nodes": 0} for impact in IMPACTS}
    for page in pages.values():
        for rule in page["rules"].values():
            impact = rule["impact"] or "unknown"
            bucket = by_impact.setdefault(impact, {"rules": 0, "nodes": 0})
            bucket["rules"] += 1
            bucket["nodes"] += sum(rule["nodes"].values())
    return {
        "axe": axe, "tags": list(AXE_TAGS), "resultTypes": list(RESULT_TYPES),
        "views": [view["view"] for view in runs], "runs": len(runs), "skipped": skipped,
        "byImpact": by_impact, "pages": pages,
    }


def write_summary(raw: Path, summary: dict) -> None:
    (raw / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    lines = ["# axe-core summary (generated by tools/a11y_console.py)", "",
             "| Page | Rule | Impact | Nodes per run | Example selector |",
             "|---|---|---|---|---|"]
    for name, page in summary["pages"].items():
        if not page["rules"]:
            lines.append(f"| {name} | — | — | no violations | — |")
            continue
        for rule in page["rules"].values():
            per_run = ", ".join(f"{run} {count}" for run, count in sorted(rule["nodes"].items()))
            lines.append(f"| {name} | {rule['id']} | {rule['impact']} | {per_run} "
                         f"| `{rule['selector']}` |")
    (raw / "summary.md").write_text("\n".join(lines) + "\n")


def print_summary(summary: dict) -> None:
    print("\nviolation rules by impact (page/rule pairs, node observations over every run):",
          flush=True)
    for impact in IMPACTS:
        counted = summary["byImpact"].get(impact, {"rules": 0, "nodes": 0})
        print(f"  {impact}: {counted['rules']} rules, {counted['nodes']} node observations",
              flush=True)
    print(f"{summary['runs']} axe runs over {len(set(summary['views']))} views", flush=True)


async def audit_one(page: capture.Page, view: capture.View, base: str, ids: dict[str, int],
                    viewport: str, size: tuple[int, int], theme: str) -> dict:
    """One view x viewport x theme, with the page in the state the screenshots use."""
    route = view.route.format(result=ids["research"], **ids)
    await capture.prepare(page, f"{base}/#{route}", theme, size)
    for code in capture.scripts(view):
        await page.evaluate(code)
    await capture.wait_for(page, view, fully=size == capture.DESKTOP)
    await asyncio.sleep(0.4)
    expression = RUN % (json.dumps(list(AXE_TAGS)), json.dumps(list(RESULT_TYPES)))
    result = json.loads(await page.evaluate(expression))
    result.update(view=view.name, route=view.route, askedTheme=theme,
                  viewport={"name": viewport, "width": size[0], "height": size[1]})
    print(f"  {view.name} {viewport} {theme}: {len(result['violations'])} violations, "
          f"{len(result['incomplete'])} incomplete, {len(result['passes'])} passing rules",
          flush=True)
    return result


async def drive(chrome: capture.Chrome, source: str, session: str, base: str,
                ids: dict[str, int], views: tuple[capture.View, ...]) -> tuple[list, list]:
    """Every page of the console, both themes, both viewports — skips are reported, not faked."""
    runs: list[dict] = []
    skipped: list[str] = []
    page = await chrome.page()
    await page.call("Network.setCookie", name="biflok_session", value=session,
                    domain="127.0.0.1", path="/admin/api", httpOnly=True, sameSite="Strict")
    # Injected before every navigation, so axe is there again after the reload the theme
    # switch performs.
    await page.call("Page.addScriptToEvaluateOnNewDocument", source=source)
    for view in views:
        for viewport, size in (("desktop", capture.DESKTOP), ("mobile", capture.MOBILE)):
            for theme in ("dark", "light"):
                try:
                    runs.append(await audit_one(page, view, base, ids, viewport, size, theme))
                except capture.CaptureSkipped as problem:
                    skipped.append(f"{view.name} {viewport} {theme}: {problem}")
                    print(f"  skipped {view.name} {viewport} {theme}: {problem}", flush=True)
    return runs, skipped


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--axe-core", required=True, metavar="PATH",
                        help="axe.min.js from the axe-core npm package (outside the clone)")
    parser.add_argument("--raw-dir", default=None, metavar="PATH",
                        help="where the per-run JSON goes (default: a new directory in $TMPDIR)")
    parser.add_argument("--only", action="append", default=None, metavar="VIEW",
                        help="audit only this view (repeatable)")
    parser.add_argument("--skip-build", action="store_true", help="reuse web/dist as it is")
    parser.add_argument("--keep", action="store_true", help="leave the container and the API running")
    arguments = parser.parse_args()

    source = axe_source(Path(arguments.axe_core).expanduser().resolve())
    capture.refuse()
    capture.require_local_docker()
    views = tuple(view for view in capture.VIEWS
                  if arguments.only is None or view.name in arguments.only)
    if not views:
        raise SystemExit("no view matched --only")
    raw = Path(arguments.raw_dir).expanduser().resolve() if arguments.raw_dir else \
        Path(tempfile.mkdtemp(prefix="biflok-a11y-raw-"))
    raw.mkdir(parents=True, exist_ok=True)

    password = secrets.token_urlsafe(24)
    secret_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    username, admin_password = "demo", secrets.token_urlsafe(18)
    name, address, port = capture.free_name(), capture.free_address(), capture.free_port()
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "POSTGRES_USER": "postgres",
        "POSTGRES_PASSWORD": password,
        "POSTGRES_DB": "postgres",
        "BIFLOK_DB_HOST": address,
        "BIFLOK_API_KEY": secrets.token_urlsafe(24),
        "BIFLOK_SECRET_KEY": secret_key,
        "BIFLOK_PRIMARY_URL": "http://127.0.0.1:9/v1",
        "BIFLOK_PRIMARY_MODEL": "synthetic-a11y-model",
        "BIFLOK_WEB_ROOT": str(capture.WEB / "dist"),
        "BIFLOK_SECURE_COOKIE": "false",
        "BIFLOK_ADMIN_USER": username,
        "BIFLOK_ADMIN_PASSWORD": admin_password,
        "BIFLOK_TIMEZONE": "Europe/Copenhagen",
    }

    print(f"starting {name} on {address}:{capture.PG_PORT}", flush=True)
    capture.start_database(name, address, password)
    api_process = None
    runs: list[dict] = []
    skipped: list[str] = []
    try:
        capture.wait_for_database(name)
        print("migrating the disposable database", flush=True)
        capture.migration(environment)
        if not arguments.skip_build:
            print("building the console", flush=True)
            capture.build_console()

        print("serving the console", flush=True)
        api_process = capture.serve(environment, port)
        base = f"http://127.0.0.1:{port}"
        api = capture.ConsoleAPI(base)
        session = api.sign_in(username, admin_password)

        print("seeding synthetic fixtures", flush=True)
        capture.seed_person(api, "ana", "Ana Example", username)
        capture.seed_person(api, "bo", "Bo Example")
        capture.seed_settings(api)
        capture.seed_channels(api)
        capture.seed_reminders(api)
        capture.seed_accounts(api)
        dsn = f"postgresql://postgres:{password}@{address}:{capture.PG_PORT}/postgres"
        ids = asyncio.run(capture.seed_database(dsn))
        ids.update(capture.seed_hive(api, dsn))
        print(f"  fixtures ready: {', '.join(f'{key} {value}' for key, value in ids.items())}",
              flush=True)

        print(f"auditing with axe, raw output to {raw}", flush=True)
        chrome = capture.Chrome()
        try:
            runs, skipped = asyncio.run(drive(chrome, source, session, base, ids, views))
        finally:
            chrome.close()
    finally:
        if api_process is not None and not arguments.keep:
            api_process.terminate()
            try:
                api_process.wait(timeout=20)
            except Exception:  # noqa: BLE001 - the process is on its way out either way
                api_process.kill()
        if arguments.keep:
            print(f"kept {name} and the API on port {port}", flush=True)
        else:
            removed = capture.remove_database(name)
            print(f"{name} removed: {'yes' if removed else 'NO — check docker ps -a'}", flush=True)
            if not removed:
                raise SystemExit(f"could not verify removal of container {name}")

    if not runs:
        raise SystemExit("axe ran on no page, so there is nothing to report")
    for result in runs:
        (raw / f"{result['view']}__{result['viewport']['name']}__{result['askedTheme']}.json") \
            .write_text(json.dumps(result, indent=2) + "\n")
    (raw / "index.json").write_text(json.dumps([
        {"view": result["view"], "viewport": result["viewport"], "theme": result["askedTheme"],
         "url": result["url"], "axe": result["axeVersion"], "finishedAt": result["finishedAt"],
         "violations": len(result["violations"]), "incomplete": len(result["incomplete"])}
        for result in runs], indent=2) + "\n")
    summary = summarise(runs, skipped, runs[0]["axeVersion"])
    write_summary(raw, summary)
    print_summary(summary)
    print(f"raw axe output and summary: {raw}", flush=True)
    if skipped:
        print(f"{len(skipped)} run(s) could not be audited:", flush=True)
        for line in skipped:
            print(f"  {line}", flush=True)
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
