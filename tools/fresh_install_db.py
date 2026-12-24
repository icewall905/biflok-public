#!/usr/bin/env python3
"""Offer a disposable PostgreSQL server, run the fresh-install migration test, clean up.

The test in `server/tests/test_migrations_fresh_install.py` needs a database nobody cares
about: it creates an empty database on it, migrates that database to head and drops it again.
This runner starts one container of its own for that job, hands its URL to the test through
`BIFLOK_FRESH_INSTALL_URL` and removes the container afterwards — on success, on failure and
on Ctrl-C alike.

```bash
cd server
uv run --with pytest --with pytest-asyncio python ../tools/fresh_install_db.py
```

Anything after `--` is passed to pytest, so `-- -k fresh` or `-- -x -q` work. `--image`
overrides the server image (default: the one deploy/docker-compose.yml uses).

Two deliberate choices:

* The container publishes port 5432 on a spare loopback address (`127.0.0.5` and up) rather
  than a spare port, because the migrations build their URL with
  `biflok.db.database_url()`, which reads a host but no port. The address is probed for
  being unbound first, so other projects' servers on `127.0.0.1`-`127.0.0.4` are left alone.
* The password is random per run and only ever lives in the environment of the `docker` and
  `pytest` children: it is not printed, not written to a file and not passed as an argument
  where `ps` could read it.

Nothing else on the host is touched: the container is this run's own name, and this runner
never connects to, restarts or removes a container it did not create.
"""

import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
SERVER = REPOSITORY / "server"
TEST = "tests/test_migrations_fresh_install.py"
DEFAULT_IMAGE = "pgvector/pgvector:pg17"
URL_VARIABLE = "BIFLOK_FRESH_INSTALL_URL"
PORT = 5432
ADDRESSES = [f"127.0.0.{last}" for last in range(5, 60)]


def free_address() -> str:
    """The first spare loopback address this process can bind on the server port."""
    for address in ADDRESSES:
        with socket.socket() as probe:
            try:
                probe.bind((address, PORT))
            except OSError:
                continue
        return address
    raise SystemExit(f"no free loopback address on port {PORT}; {ADDRESSES[0]} and up are taken")


def free_name(host: str) -> str:
    """A container name of this run's own, checked against every container on the host."""
    for _ in range(20):
        name = f"bf-t13-{secrets.token_hex(4)}"
        listed = docker(host, "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}")
        if listed.returncode:
            raise SystemExit("could not list containers on the local Docker daemon")
        listed = listed.stdout.strip()
        if not listed:
            return name
    raise SystemExit("could not find an unused container name")


def local_docker_host() -> str:
    host = os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else None
    if not host:
        context = subprocess.run(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            capture_output=True, text=True, check=True,
        )
        host = context.stdout.strip()
    if not host.startswith("unix:///") or "\n" in host:
        raise SystemExit("the fresh-install test requires a local Docker Unix socket")
    return host


def docker(host: str, *arguments: str, environment: dict | None = None) -> subprocess.CompletedProcess:
    inherited = {key: value for key, value in os.environ.items() if key not in {"DOCKER_CONTEXT", "DOCKER_HOST"}}
    return subprocess.run(
        ["docker", "--host", host, *arguments], capture_output=True, text=True,
        env={**inherited, **(environment or {})}, check=False,
    )


def start(host: str, name: str, address: str, image: str, password: str) -> None:
    started = docker(
        host, "run", "--rm", "-d", "--name", name, "-p", f"{address}:{PORT}:{PORT}",
        "-e", "POSTGRES_USER=postgres", "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=postgres",
        image, environment={"POSTGRES_PASSWORD": password},
    )
    if started.returncode != 0:
        raise SystemExit(f"docker run failed: {started.stdout}{started.stderr}")


def wait_until_ready(host: str, name: str, attempts: int = 60) -> None:
    for _ in range(attempts):
        if docker(host, "exec", name, "pg_isready", "-U", "postgres", "-d", "postgres").returncode == 0:
            return
        running = docker(host, "inspect", "--format", "{{.State.Running}}", name)
        if running.returncode != 0:
            raise SystemExit(f"{name} is gone before it was ready:{running.stderr}")
        time.sleep(1)
    logs = docker(host, "logs", "--tail", "20", name)
    raise SystemExit(f"{name} was not ready for a fresh install in {attempts}s:\n{logs.stdout}{logs.stderr}")


def remove(host: str, name: str) -> bool:
    """Remove this run's container and report whether any trace of it is left."""
    docker(host, "rm", "-f", name)
    leftover = docker(host, "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}")
    return leftover.returncode == 0 and not leftover.stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--image", default=DEFAULT_IMAGE, help=f"server image (default: {DEFAULT_IMAGE})")
    parser.add_argument("pytest_arguments", nargs="*", default=None,
                        help=f"pytest arguments (default: -q {TEST})")
    arguments = parser.parse_args()

    if shutil.which("docker") is None:
        raise SystemExit("docker is not available, so no disposable database can be offered")
    command = arguments.pytest_arguments or ["-q", TEST]

    host = local_docker_host()
    name, address = free_name(host), free_address()
    password = secrets.token_urlsafe(24)
    print(f"starting {name} from {arguments.image} on {address}:{PORT}", flush=True)
    start(host, name, address, arguments.image, password)
    try:
        wait_until_ready(host, name)
        print(f"{name} is ready; {TEST} runs against an empty database inside it", flush=True)
        offered = f"postgresql+asyncpg://postgres:{password}@{address}:{PORT}/postgres"
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", *command],
            cwd=SERVER,
            env={"PATH": os.environ.get("PATH", ""), URL_VARIABLE: offered,
                 "BIFLOK_FRESH_INSTALL_DOCKER_HOST": host, "BIFLOK_FRESH_INSTALL_CONTAINER": name},
            check=False,
        )
        return completed.returncode
    finally:
        removed = remove(host, name)
        print(f"{name} removed: {'yes' if removed else 'NO — check docker ps -a'}", flush=True)
        if not removed:
            raise SystemExit(f"could not verify removal of container {name}")


if __name__ == "__main__":
    sys.exit(main())
