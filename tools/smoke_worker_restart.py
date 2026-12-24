#!/usr/bin/env python3
"""Check that the jobs worker delivers a due job exactly once across a restart."""

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import TypeVar
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "deploy" / "docker-compose.yml"
OWNER = "worker-restart-smoke"
MESSAGE = "Synthetic worker restart check"
Result = TypeVar("Result")
# Placeholders render the deployment definition without reading host configuration.
RENDERED = {
    "POSTGRES_PASSWORD": "render-only",
    "BIFLOK_API_KEY": "render-only",
    "BIFLOK_PRIMARY_URL": "http://render.invalid/v1",
    "BIFLOK_PRIMARY_MODEL": "render-only",
}
PASSTHROUGH = ("PATH", "HOME", "DOCKER_CONFIG", "DOCKER_HOST", "DOCKER_CONTEXT")


class CheckFailed(Exception):
    pass


@dataclass(frozen=True)
class InboxRow:
    id: int
    status: str
    attempts: int
    delivered: bool
    released: bool


def deployment_definition() -> dict:
    """Render the Compose file so the check follows the deployed images and commands."""
    environment = {key: os.environ[key] for key in PASSTHROUGH if key in os.environ}
    environment.update(RENDERED)
    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"],
        env=environment, capture_output=True, text=True, timeout=60,
    )
    if result.returncode != 0:
        raise CheckFailed(f"Could not render {COMPOSE_FILE.name}: {result.stderr.strip()}")
    return json.loads(result.stdout)


def isolated_stack(definition: dict, image: str) -> dict:
    """Keep only the database, one migration run and the worker, with no host ports or volumes."""
    services = definition["services"]
    database = services["worker"]["environment"]
    postgres = {"image": services["postgres"]["image"], "environment": database}
    if healthcheck := services["postgres"].get("healthcheck"):
        postgres["healthcheck"] = healthcheck
    return {"services": {
        "postgres": postgres,
        "migrate": {"image": image, "command": services["migrate"]["command"], "environment": database},
        "worker": {"image": image, "command": services["worker"]["command"], "environment": database},
    }}


def schedule_script(due_delay: float, idempotency_key: UUID, kind: str = "reminder") -> str:
    return "\n".join([
        "import asyncio",
        "from datetime import datetime, timedelta, timezone",
        "from uuid import UUID",
        "from sqlalchemy.ext.asyncio import create_async_engine",
        "from biflok.db import database_url",
        "from biflok.jobs import JobQueue, NewJob",
        "",
        "async def main():",
        "    engine = create_async_engine(database_url())",
        f"    due_at = datetime.now(timezone.utc) + timedelta(seconds={due_delay!r})",
        f"    draft = NewJob(kind={kind!r}, message={MESSAGE!r}, due_at=due_at,",
        f"                   idempotency_key=UUID({str(idempotency_key)!r}))",
        f"    job, created = await JobQueue(engine).create({OWNER!r}, draft)",
        "    print(job.id, job.status, job.attempts, created)",
        "    await engine.dispose()",
        "",
        "asyncio.run(main())",
    ])


class WorkerRestartCheck:
    def __init__(self, args) -> None:
        self.args = args
        self.project = f"biflok-worker-smoke-{uuid4().hex[:8]}"
        self.directory = Path(tempfile.mkdtemp(prefix="biflok-worker-smoke-"))
        self.stack_file = self.directory / "compose.yml"
        self.timeout = args.timeout
        self.idempotency_key = uuid4()
        self.built_image: str | None = None

    def compose(self, *arguments: str, timeout: float | None = None) -> subprocess.CompletedProcess:
        command = ["docker", "compose", "-p", self.project, "-f", str(self.stack_file), *arguments]
        try:
            return subprocess.run(
                command, capture_output=True, text=True, timeout=timeout or self.timeout + 60,
            )
        except subprocess.TimeoutExpired:
            raise CheckFailed(f"docker compose {' '.join(arguments)} exceeded its wait budget") from None

    def required(self, *arguments: str, timeout: float | None = None) -> str:
        result = self.compose(*arguments, timeout=timeout)
        if result.returncode != 0:
            raise CheckFailed(f"docker compose {' '.join(arguments)} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def worker_running(self) -> bool:
        containers = self.compose("ps", "-aq", "worker").stdout.split()
        if not containers:
            return False
        inspected = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}}", containers[0]],
            capture_output=True, text=True, timeout=30,
        )
        status = inspected.stdout.strip()
        if status in {"", "created", "restarting"}:
            return False
        if status == "running":
            return True
        logs = subprocess.run(
            ["docker", "logs", "--tail", "5", containers[0]], capture_output=True, text=True, timeout=30,
        )
        raise CheckFailed(f"The jobs worker {status}: {(logs.stdout + logs.stderr).strip()[-400:]}")

    def wait_for(self, probe: Callable[[], Result | None], description: str) -> Result:
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if outcome := probe():
                return outcome
            time.sleep(1)
        raise CheckFailed(f"Timed out after {self.timeout:.0f}s waiting for {description}")

    def rows(self) -> list[InboxRow]:
        query = (
            "SELECT id, status, attempts, delivered_at IS NOT NULL, lease_token IS NULL "
            f"FROM jobs WHERE owner = '{OWNER}' ORDER BY id"
        )
        output = self.required("exec", "-T", "postgres", "psql", "-U", self.user, "-d", self.database,
                               "-tA", "-F", "|", "-c", query)
        rows = []
        for line in filter(None, (line.strip() for line in output.splitlines())):
            job_id, status, attempts, delivered, released = line.split("|")
            rows.append(InboxRow(int(job_id), status, int(attempts), delivered == "t", released == "t"))
        return rows

    def only_row(self) -> InboxRow | None:
        rows = self.rows()
        if len(rows) > 1:
            raise CheckFailed(f"Expected one inbox entry, found {len(rows)}")
        return rows[0] if rows else None

    def delivered_row(self) -> InboxRow | None:
        row = self.only_row()
        return row if row is not None and row.status == "delivered" else None

    def build_image(self) -> str:
        tag = f"biflok-worker-smoke:{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
        print(f"Building the API image {tag} from {ROOT} ...", flush=True)
        result = subprocess.run(
            ["docker", "build", "--file", str(ROOT / "deploy" / "Dockerfile"), "--tag", tag, str(ROOT)],
            capture_output=True, text=True, timeout=1800,
        )
        if result.returncode != 0:
            raise CheckFailed(f"Could not build the API image: {result.stderr.strip()[-2000:]}")
        self.built_image = tag
        return tag

    def prepare(self) -> None:
        definition = deployment_definition()
        image = self.args.image or self.build_image()
        services = definition["services"]
        database = services["postgres"]["environment"]
        self.user, self.database = database["POSTGRES_USER"], database["POSTGRES_DB"]
        self.stack_file.write_text(json.dumps(isolated_stack(definition, image), indent=2))
        print(f"Compose project {self.project} uses image {image} and {services['postgres']['image']}.")

    def run(self) -> None:
        self.prepare()
        self.required("up", "-d", "--wait", "--wait-timeout", str(int(self.timeout)), "postgres")
        print("PASS PostgreSQL 17 accepted connections.")
        self.required("run", "--rm", "--no-deps", "migrate")
        print("PASS Alembic reached head on the isolated database.")
        self.required("up", "-d", "worker")
        self.wait_for(self.worker_running, "the jobs worker to start")
        print("PASS The worker started with the API image's jobs entrypoint.")

        started = time.monotonic()
        output = self.required("exec", "-T", "worker", "python", "-c",
                               schedule_script(self.args.due_delay, self.idempotency_key, self.args.kind))
        job_id, status, attempts, created = output.split()
        if (status, attempts, created) != ("queued", "0", "True"):
            raise CheckFailed(f"Unexpected schedule result: {output}")
        print(f"PASS Scheduled synthetic {self.args.kind} job {job_id}, due in {self.args.due_delay:.0f}s.")

        self.required("stop", "worker")
        stopped = time.monotonic() - started
        if stopped >= self.args.due_delay:
            raise CheckFailed(f"The worker took {stopped:.1f}s to stop, past the due time")
        print(f"PASS Stopped the worker after {stopped:.1f}s, before the due time.")

        time.sleep(max(0.0, self.args.due_delay + 2 - (time.monotonic() - started)))
        while_stopped = self.only_row()
        if while_stopped is None or while_stopped.status != "queued" or while_stopped.attempts != 0:
            raise CheckFailed(f"The job changed while the worker was stopped: {while_stopped}")
        print("PASS The job stayed queued across its due time with no attempt.")

        self.required("start", "worker")
        delivered = self.wait_for(self.delivered_row, "one delivered inbox entry")
        if not delivered.delivered or not delivered.released:
            raise CheckFailed(f"The delivered entry kept a lease or lacked a delivery stamp: {delivered}")
        if delivered.attempts != 1:
            raise CheckFailed(f"Expected one attempt, recorded {delivered.attempts}")
        print(f"PASS Restarting the worker delivered job {delivered.id} once, in {delivered.attempts} attempt.")

    def clean_up(self) -> None:
        if self.args.keep:
            print(f"Keeping compose project {self.project}: docker compose -p {self.project} "
                  f"-f {self.stack_file} down -v")
            return
        self.compose("down", "-v", "--remove-orphans", "--timeout", "5")
        if self.built_image is not None:
            subprocess.run(["docker", "image", "rm", self.built_image],
                           capture_output=True, text=True, timeout=60)
        shutil.rmtree(self.directory, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", help="reuse an existing API image instead of building the current source")
    parser.add_argument("--kind", choices=("reminder", "timer"), default="reminder", help="kind of synthetic due job")
    parser.add_argument("--due-delay", type=float, default=12, help="seconds between scheduling and the due time")
    parser.add_argument("--timeout", type=float, default=120, help="bound on each wait")
    parser.add_argument("--keep", action="store_true", help="leave the isolated stack running for inspection")
    args = parser.parse_args()
    if args.due_delay < 5:
        parser.error("Keep at least 5 seconds between scheduling and the due time")
    check = WorkerRestartCheck(args)
    try:
        check.run()
    except CheckFailed as error:
        print(f"FAIL {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("FAIL Interrupted", file=sys.stderr)
        return 1
    finally:
        check.clean_up()
    print("Worker restart check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
