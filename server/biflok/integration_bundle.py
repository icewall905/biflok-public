"""Build the Home Assistant integration archive the console offers for download."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .env_aliases import resolve_setting

COMPONENT = "custom_components/biflok"
DEFAULT_ROOT = "/app/ha-integration"
DOMAIN = "biflok"
MANIFEST = "manifest.json"
README = "README.md"
STAMP = (2026, 1, 1, 0, 0, 0)
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,31}$")


class BundleUnavailable(Exception):
    """Raised when the integration cannot be packaged from this image."""


def bundle_root() -> Path:
    return Path(resolve_setting(os.environ, "HA_ROOT", DEFAULT_ROOT) or ".")


def read_manifest(root: Path) -> dict:
    path = root / COMPONENT / MANIFEST
    if not path.is_file():
        raise BundleUnavailable("The Home Assistant integration is not available in this image.")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BundleUnavailable("The Home Assistant integration manifest cannot be read.") from None
    if not isinstance(manifest, dict) or manifest.get("domain") != DOMAIN:
        raise BundleUnavailable("The installed Home Assistant integration is not biflok.")
    return manifest


def integration_version(root: Path) -> str:
    version = read_manifest(root).get("version")
    return version if isinstance(version, str) and VERSION.match(version) else "0.0.0"


def bundle_filename(version: str) -> str:
    return f"biflok-home-assistant-{version}.zip"


def wanted(name: str) -> bool:
    return not name.startswith(".") and name != "__pycache__" and not name.endswith(".pyc")


def component_files(root: Path) -> list[tuple[str, Path]]:
    component = root / COMPONENT
    files: list[tuple[str, Path]] = []
    for path in component.rglob("*"):
        relative = path.relative_to(component)
        if not path.is_file() or not all(wanted(part) for part in relative.parts):
            continue
        files.append((f"{COMPONENT}/{relative.as_posix()}", path))
    return files


def build_integration_zip(root: Path) -> tuple[bytes, str]:
    """Return the archive bytes and the version, identical for identical inputs."""
    version = integration_version(root)
    files = component_files(root)
    readme = root / README
    if readme.is_file():
        files.append((README, readme))
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, path in sorted(files):
            entry = ZipInfo(name, date_time=STAMP)
            entry.compress_type = ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, path.read_bytes())
    return buffer.getvalue(), version
