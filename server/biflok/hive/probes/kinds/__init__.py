"""Register the built-in probe kinds (W2-12, first set)."""

from __future__ import annotations

from .. import register
from .feeds import KIND as RSS_KIND
from .home import KIND as HA_STATE_KIND
from .homelab import KIND as SYNDEX_KIND
from .http import KIND as HTTP_KIND
from .registries import (
    KIND_DOCKER_TAG,
    KIND_GITHUB_RELEASE,
    KIND_NPM,
    KIND_PYPI,
)

BUILTIN_KINDS = (
    HTTP_KIND,
    RSS_KIND,
    KIND_GITHUB_RELEASE,
    KIND_PYPI,
    KIND_NPM,
    KIND_DOCKER_TAG,
    HA_STATE_KIND,
    SYNDEX_KIND,
)


def install() -> None:
    for kind in BUILTIN_KINDS:
        register(kind)


install()

__all__ = ["BUILTIN_KINDS", "install"]
