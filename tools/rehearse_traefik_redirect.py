#!/usr/bin/env python3
"""Disposable Traefik v3 rehearsal for the Biflok route group.

Runs the checked-in deploy/traefik/biflok.yml through the real Traefik file
provider against a loopback synthetic upstream and fixture certificates.
No live DNS, ingress, TLS, or Traefik instance is touched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import traceback
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from websockets.sync.client import connect as ws_connect

CANONICAL_HOST = "biflok.example"
LEGACY_HOST = "retinue.example"
UPSTREAM_PLACEHOLDER = "http://192.0.2.166:5992"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def make_fixture_certs(cert_dir: Path) -> tuple[Path, Path, Path]:
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Biflok rehearsal CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CANONICAL_HOST)])
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(CANONICAL_HOST), x509.DNSName(LEGACY_HOST)]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = cert_dir / "ca.crt"
    cert_path = cert_dir / "server.crt"
    key_path = cert_dir / "server.key"
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return ca_path, cert_path, key_path


def make_upstream(upstream_port: int) -> tuple[uvicorn.Server, threading.Thread]:
    requests: list[dict[str, object]] = []

    async def healthz(request):
        return JSONResponse({"status": "ok", "service": "synthetic-biflok"})

    async def info(request):
        return JSONResponse({"service": "synthetic-biflok", "version": "1"})

    async def echo(request):
        body = {
            "method": request.method,
            "raw_path": request.scope.get("raw_path", b"").decode("latin1"),
            "path": request.scope.get("path"),
            "query": request.scope.get("query_string", b"").decode("latin1"),
            "host": request.headers.get("host"),
        }
        requests.append(body)
        return JSONResponse(body)

    async def converse(request):
        if "text/event-stream" in request.headers.get("accept", ""):
            async def events():
                yield 'event: delta\ndata: {"text":"hello"}\n\n'
                yield 'event: done\ndata: {"ok":true}\n\n'

            return StreamingResponse(events(), media_type="text/event-stream")
        return JSONResponse({"service": "synthetic-biflok", "streaming": False})

    async def bridge(websocket):
        await websocket.accept()
        message = await websocket.receive_text()
        await websocket.send_text("echo:" + message)
        await websocket.close()

    app = Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/v1/info", info),
            Route("/v1/converse", converse, methods=["POST"]),
            Route("/echo/{rest:path}", echo, methods=["GET", "POST"]),
            WebSocketRoute("/v1/bridge", bridge),
        ]
    )
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=upstream_port,
        log_level="error",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", upstream_port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    else:
        raise RuntimeError("synthetic upstream did not start")
    return server, thread


def read_http_response(f, headers: dict[str, str]) -> bytes:
    if headers.get("transfer-encoding", "").lower() == "chunked":
        chunks: list[bytes] = []
        while True:
            line = f.readline()
            if not line:
                break
            size = int(line.split(b";", 1)[0].strip(), 16)
            if size == 0:
                while f.readline().strip():
                    pass
                break
            chunks.append(f.read(size))
            f.read(2)
        return b"".join(chunks)
    length = headers.get("content-length")
    if length is not None:
        return f.read(int(length))
    return f.read()


def http_request(
    host: str,
    port: int,
    path: str,
    *,
    tls: bool = False,
    ca_file: Path | None = None,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        if tls:
            assert ca_file is not None
            context = ssl.create_default_context(cafile=str(ca_file))
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            sock = context.wrap_socket(sock, server_hostname=host)
        request_headers = {
            "Host": host,
            "Connection": "close",
            "User-Agent": "biflok-traefik-rehearsal/1",
        }
        request_headers.update(headers or {})
        payload = body or b""
        if body is not None:
            request_headers.setdefault("Content-Length", str(len(payload)))
        lines = [f"{method} {path} HTTP/1.1"]
        lines.extend(f"{key}: {value}" for key, value in request_headers.items())
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin1") + payload)
        f = sock.makefile("rb")
        status_line = f.readline().decode("latin1").strip()
        if not status_line:
            raise RuntimeError(f"empty HTTP response for {host}{path}")
        status = int(status_line.split()[1])
        response_headers: dict[str, str] = {}
        while True:
            line = f.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
            key, _, value = line.decode("latin1").partition(":")
            response_headers[key.strip().lower()] = value.strip()
        return status, response_headers, read_http_response(f, response_headers)
    finally:
        try:
            sock.close()
        except OSError:
            pass


def docker(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        text=True,
        capture_output=True,
        check=check,
        timeout=120,
    )


def wait_for(check, *, timeout: float = 20.0, label: str) -> None:
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.2)
    raise RuntimeError(f"timed out waiting for {label}: {last}")


def run(args: argparse.Namespace) -> dict[str, object]:
    repo = Path(__file__).resolve().parents[1]
    candidate_path = repo / "deploy" / "traefik" / "biflok.yml"
    rollback_path = repo / "deploy" / "traefik" / "biflok.rollback.yml"
    candidate_text = candidate_path.read_text()
    rollback_text = rollback_path.read_text()
    if UPSTREAM_PLACEHOLDER not in candidate_text or UPSTREAM_PLACEHOLDER not in rollback_text:
        raise RuntimeError("expected production upstream URL missing from Traefik config")

    artifact_dir = Path(args.artifact_dir) if args.artifact_dir else None
    if artifact_dir:
        artifact_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="biflok-traefik-rehearsal-"))
    container_name = f"biflok-traefik-rehearsal-{uuid.uuid4().hex[:10]}"
    upstream_server: uvicorn.Server | None = None
    upstream_thread: threading.Thread | None = None
    report: dict[str, object] = {
        "status": "failed",
        "traefik_image": args.image,
        "config_sha256": hashlib.sha256(candidate_text.encode()).hexdigest(),
        "rollback_sha256": hashlib.sha256(rollback_text.encode()).hexdigest(),
        "checks": [],
    }

    try:
        cert_dir = work / "certs"
        dynamic_dir = work / "dynamic"
        cert_dir.mkdir()
        dynamic_dir.mkdir()
        ca_path, cert_path, key_path = make_fixture_certs(cert_dir)

        upstream_port = free_port()
        upstream_server, upstream_thread = make_upstream(upstream_port)
        upstream_url = f"http://127.0.0.1:{upstream_port}"
        candidate_live = candidate_text.replace(UPSTREAM_PLACEHOLDER, upstream_url)
        rollback_live = rollback_text.replace(UPSTREAM_PLACEHOLDER, upstream_url)
        (dynamic_dir / "biflok.yml").write_text(candidate_live)
        (dynamic_dir / "tls-fixture.yml").write_text(
            "tls:\n"
            "  certificates:\n"
            "    - certFile: /certs/server.crt\n"
            "      keyFile: /certs/server.key\n"
        )

        web_port = free_port()
        tls_port = free_port()
        api_port = free_port()
        static_config = (
            f"entryPoints:\n"
            f"  web:\n    address: \":{web_port}\"\n"
            f"  websecure:\n    address: \":{tls_port}\"\n"
            f"  api:\n    address: \"127.0.0.1:{api_port}\"\n"
            f"providers:\n"
            f"  file:\n"
            f"    directory: \"/etc/traefik/dynamic\"\n"
            f"    watch: true\n"
            f"api:\n"
            f"  insecure: false\n"
            f"  dashboard: false\n"
            f"log:\n"
            f"  level: WARN\n"
        )
        # Traefik's built-in api@internal router is served on the api entrypoint
        # only when explicitly exposed; route it with a dynamic file instead.
        (work / "traefik.yml").write_text(static_config)
        (dynamic_dir / "api-fixture.yml").write_text(
            "http:\n"
            "  routers:\n"
            "    rehearsal-api:\n"
            "      rule: \"PathPrefix(`/api`)\"\n"
            "      entryPoints: [api]\n"
            "      service: api@internal\n"
        )

        version_run = docker(["run", "--rm", args.image, "version"])
        version_text = version_run.stdout
        version_line = next(
            (line.split(":", 1)[1].strip() for line in version_text.splitlines() if line.startswith("Version:")),
            "unknown",
        )
        report["traefik_version"] = version_line

        docker(
            [
                "run",
                "--rm",
                "-d",
                "--name",
                container_name,
                "--network",
                "host",
                "-v",
                f"{work / 'traefik.yml'}:/etc/traefik/traefik.yml:ro",
                "-v",
                f"{dynamic_dir}:/etc/traefik/dynamic:ro",
                "-v",
                f"{cert_dir}:/certs:ro",
                args.image,
                "--configFile=/etc/traefik/traefik.yml",
            ]
        )

        def api_routers() -> list[dict[str, object]]:
            status, _, body = http_request(
                "127.0.0.1", api_port, "/api/http/routers", timeout=2.0
            )
            if status != 200:
                raise RuntimeError(f"Traefik API returned {status}")
            return json.loads(body.decode())

        def ready() -> bool:
            status, _, _ = http_request("127.0.0.1", api_port, "/api/version", timeout=2.0)
            if status != 200:
                return False
            routers = api_routers()
            names = {r.get("name") for r in routers}
            return {
                "biflok-canonical-web@file",
                "biflok-canonical-secure@file",
                "biflok-legacy-host-redirect-web@file",
                "biflok-legacy-host-redirect-secure@file",
            }.issubset(names)

        wait_for(ready, timeout=30, label="Traefik routers")
        routers = api_routers()
        router_errors = [r.get("name") for r in routers if r.get("error")]
        if router_errors:
            raise RuntimeError(f"Traefik router errors: {router_errors}")
        report["traefik_routers"] = [
            {
                "name": r.get("name"),
                "rule": r.get("rule"),
                "entryPoints": r.get("entryPoints"),
                "middlewares": r.get("middlewares"),
                "service": r.get("service"),
                "tls": r.get("tls"),
            }
            for r in sorted(routers, key=lambda x: str(x.get("name")))
            if r.get("name", "").startswith("biflok-")
        ]

        checks: list[dict[str, object]] = []

        def check(name: str, condition: bool, detail: object) -> None:
            checks.append({"name": name, "passed": bool(condition), "detail": detail})
            if not condition:
                raise AssertionError(f"check failed: {name}: {detail}")

        # Old host HTTP -> canonical HTTPS once, preserving encoded path and query.
        legacy_path = "/missions/42%20trace?tab=plan&q=a%20b%2Fc"
        status, headers, body = http_request(LEGACY_HOST, web_port, legacy_path)
        location = headers.get("location")
        check(
            "legacy_http_redirect_once",
            status in (301, 308) and location == f"https://{CANONICAL_HOST}/missions/42%20trace?tab=plan&q=a%20b%2Fc",
            {"status": status, "location": location},
        )

        # Old host HTTPS -> canonical HTTPS once, same path/query bytes.
        status, headers, body = http_request(
            LEGACY_HOST, tls_port, legacy_path, tls=True, ca_file=ca_path
        )
        location = headers.get("location")
        check(
            "legacy_https_redirect_once",
            status in (301, 308) and location == f"https://{CANONICAL_HOST}/missions/42%20trace?tab=plan&q=a%20b%2Fc",
            {"status": status, "location": location},
        )

        # Canonical HTTP redirects to HTTPS once.
        status, headers, body = http_request(CANONICAL_HOST, web_port, "/healthz?check=1")
        location = headers.get("location")
        check(
            "canonical_http_redirect_once",
            status in (301, 308) and location == f"https://{CANONICAL_HOST}/healthz?check=1",
            {"status": status, "location": location},
        )

        # Canonical HTTPS health and encoded path/query reach synthetic upstream once.
        status, headers, body = http_request(
            CANONICAL_HOST, tls_port, "/healthz", tls=True, ca_file=ca_path
        )
        payload = json.loads(body.decode())
        check(
            "canonical_https_health",
            status == 200 and payload.get("status") == "ok",
            {"status": status, "body": payload, "content_type": headers.get("content-type")},
        )

        status, headers, body = http_request(
            CANONICAL_HOST,
            tls_port,
            "/echo/missions/42%20trace?tab=plan&q=a%20b%2Fc",
            tls=True,
            ca_file=ca_path,
        )
        payload = json.loads(body.decode())
        check(
            "canonical_encoded_path_query_preserved",
            status == 200
            and payload.get("raw_path") == "/echo/missions/42%20trace"
            and payload.get("query") == "tab=plan&q=a%20b%2Fc",
            {"status": status, "echo": payload},
        )

        # Canonical API/SSE and WebSocket behavior through the same router.
        status, headers, body = http_request(
            CANONICAL_HOST, tls_port, "/v1/info", tls=True, ca_file=ca_path
        )
        payload = json.loads(body.decode())
        check(
            "canonical_api",
            status == 200 and payload.get("service") == "synthetic-biflok",
            {"status": status, "body": payload},
        )

        status, headers, body = http_request(
            CANONICAL_HOST,
            tls_port,
            "/v1/converse?stream=1",
            tls=True,
            ca_file=ca_path,
            method="POST",
            headers={"Accept": "text/event-stream", "Content-Type": "application/json"},
            body=b'{"hello":"world"}',
        )
        body_text = body.decode()
        check(
            "canonical_sse_streaming",
            status == 200
            and "text/event-stream" in headers.get("content-type", "")
            and "event: delta" in body_text
            and "event: done" in body_text,
            {
                "status": status,
                "content_type": headers.get("content-type"),
                "body": body_text,
            },
        )

        ssl_context = ssl.create_default_context(cafile=str(ca_path))
        ws_sock = socket.create_connection(("127.0.0.1", tls_port), timeout=10)
        ws_tls = ssl_context.wrap_socket(ws_sock, server_hostname=CANONICAL_HOST)
        with ws_connect(
            f"ws://{CANONICAL_HOST}/v1/bridge",
            sock=ws_tls,
            ssl=None,
            proxy=None,
            open_timeout=10,
        ) as websocket:
            websocket.send("ping-1")
            reply = websocket.recv(timeout=5)
        check(
            "canonical_websocket",
            reply == "echo:ping-1",
            {"reply": reply},
        )

        # Rollback file: swap dynamic config and verify old host reaches upstream directly.
        (dynamic_dir / "biflok.yml").unlink()
        (dynamic_dir / "rollback.yml").write_text(rollback_live)

        def rollback_ready() -> bool:
            routers_now = api_routers()
            names = {r.get("name") for r in routers_now}
            if "biflok-rollback-legacy-host-secure@file" not in names:
                return False
            if any(r.get("error") for r in routers_now):
                raise RuntimeError(
                    f"Traefik rollback router errors: {[r.get('name') for r in routers_now if r.get('error')]}"
                )
            status_now, headers_now, _ = http_request(
                LEGACY_HOST, tls_port, "/healthz", tls=True, ca_file=ca_path
            )
            return status_now == 200 and "location" not in headers_now

        wait_for(rollback_ready, timeout=20, label="rollback router")
        status, headers, body = http_request(
            LEGACY_HOST,
            tls_port,
            "/echo/rollback?x=1",
            tls=True,
            ca_file=ca_path,
        )
        payload = json.loads(body.decode())
        check(
            "rollback_old_host_direct",
            status == 200 and payload.get("raw_path") == "/echo/rollback" and "location" not in headers,
            {"status": status, "echo": payload},
        )

        report["checks"] = checks
        report["status"] = "passed"
        report["container_removed"] = False
        return report
    finally:
        docker(["rm", "-f", container_name], check=False)
        if upstream_server is not None:
            upstream_server.should_exit = True
        if upstream_thread is not None:
            upstream_thread.join(timeout=5)
        if args.keep:
            print(f"kept work dir: {work}", file=sys.stderr)
        else:
            import shutil

            shutil.rmtree(work, ignore_errors=True)
        if artifact_dir:
            report["container_removed"] = True
            (artifact_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="traefik:v3", help="Traefik v3 image")
    parser.add_argument("--artifact-dir", default="", help="write report.json here")
    parser.add_argument("--keep", action="store_true", help="keep temporary work directory")
    args = parser.parse_args()
    try:
        report = run(args)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0 if report.get("status") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
